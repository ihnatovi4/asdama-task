"""SearchService — собирает конвейер целиком для CLI и веба: одинаковая
информация в обоих интерфейсах (D4): стадии, вердикт, уверенность, карточки.
"""
import base64
import io
import os
import time

import numpy as np

from . import decision, index as index_mod, preprocess
from .config import load_config
from .embedder import get_embedder

DATA_DIR_DEFAULT = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data")


def image_to_data_uri(img, fmt="PNG"):
    buf = io.BytesIO()
    img.save(buf, format=fmt)
    return "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode("ascii")


class SearchService:
    def __init__(self, cfg=None, stub=False, data_dir=None):
        self.cfg = cfg or load_config()
        self.stub = stub
        self.data_dir = os.path.abspath(data_dir or DATA_DIR_DEFAULT)
        self.embedder = None
        self.matrix = None
        self.meta = None
        self.catalog = None
        self.suspicious_keys = set()
        self.prototype_mode = False
        self.prototype_matrix = None
        self.prototype_pids = None

    # ---------- индексация ----------

    def load_catalog(self):
        self.catalog = index_mod.load_catalog(os.path.join(self.data_dir, "catalog.json"))
        return self.catalog

    def build_index(self, progress=None):
        if self.embedder is None:
            self.embedder = get_embedder(self.cfg, stub=self.stub)
        self.load_catalog()
        self.matrix, self.meta = index_mod.build_index(
            self.cfg, os.path.join(self.data_dir, "catalog.json"),
            self.embedder, data_dir=self.data_dir, progress=progress)
        self._build_prototypes()
        return self.meta

    def load_index(self):
        self.matrix, self.meta = index_mod.load_index(self.data_dir)
        self.load_catalog()
        if self.embedder is None:
            self.embedder = get_embedder(self.cfg, stub=self.stub)
        # ключи «подозрительных» фото (D16 п.5): они не должны давать «exact»
        self.suspicious_keys = {
            (s["product_id"], s["photo_i"]) for s in self.meta.get("garbage", {}).get("suspicious", [])
        }
        self._build_prototypes()
        return self.meta

    def _build_prototypes(self):
        """Режим агрегации «prototype» (эксперимент D31): вектор товара =
        среднее его фото-векторов (L2-нормализованное). Считается на лету при
        загрузке индекса, переиндексация не требуется."""
        self.prototype_mode = self.cfg.get("index", {}).get("aggregation") == "prototype"
        if not self.prototype_mode:
            self.prototype_matrix = None
            self.prototype_pids = None
            return
        by_pid = {}
        for row, it in enumerate(self.meta["items"]):
            by_pid.setdefault(it["product_id"], []).append(self.matrix[row])
        self.prototype_pids = sorted(by_pid)
        mat = np.stack([
            (lambda v: v / (np.linalg.norm(v) + 1e-9))(np.mean(by_pid[pid], axis=0))
            for pid in self.prototype_pids
        ])
        self.prototype_matrix = mat.astype(np.float32)

    def _rank_full(self, vec):
        """Скор КАЖДОГО товара по одному вектору: {product_id: (score, photo_i, file)}.
        Режим агрегации (D31): max по фото | прототип товара (matched_photo_i=None)."""
        import numpy as _np
        vec = _np.asarray(vec, dtype=_np.float32)
        if self.prototype_mode:
            sims = self.prototype_matrix @ vec
            return {pid: (float(sims[i]), None, None)
                    for i, pid in enumerate(self.prototype_pids)}
        sims = self.matrix @ vec
        best = {}
        for row, it in enumerate(self.meta["items"]):
            pid = it["product_id"]
            s = float(sims[row])
            if pid not in best or s > best[pid][0]:
                best[pid] = (s, it["photo_i"], it["file"])
        return best

    def _rank(self, vec, top_k, query_i=0):
        """Ранжирование товаров по вектору запроса с учётом режима агрегации.
        Возвращает (ranked, n_rows): ranked = [{product_id, score,
        matched_photo_i, file, query_i}] для top_k."""
        best = self._rank_full(vec)
        ranked = [
            {"product_id": pid, "score": s, "matched_photo_i": pi, "file": f,
             "query_i": query_i}
            for pid, (s, pi, f) in best.items()
        ]
        ranked.sort(key=lambda r: -r["score"])
        return ranked[:top_k], len(self.meta["items"])

    def _rank_multi(self, vec_lists, top_k):
        """Несколько векторов запроса (несколько фото и/или TTA-вью, D32):
        скор товара = max по всем парам «вью × фото». Возвращает
        (ranked, n_rows, best_src), best_src = (query_i, view_i) вью-победителя
        топ-1 — для показа подготовленной картинки."""
        merged = {}  # product_id → (score, photo_i, file, query_i, view_i)
        for qi, vecs in enumerate(vec_lists):
            for vi, vec in enumerate(vecs):
                best = self._rank_full(vec)
                for pid, (s, pi, f) in best.items():
                    if pid not in merged or s > merged[pid][0]:
                        merged[pid] = (s, pi, f, qi, vi)
        ranked = [
            {"product_id": pid, "score": s, "matched_photo_i": pi, "file": f,
             "query_i": qi}
            for pid, (s, pi, f, qi, vi) in merged.items()
        ]
        ranked.sort(key=lambda r: -r["score"])
        top = ranked[:top_k]
        best_src = (top[0]["query_i"], merged[top[0]["product_id"]][4]) if top else (0, 0)
        return top, len(self.meta["items"]), best_src

    def ready(self):
        return self.matrix is not None

    def stale(self):
        return self.meta is not None and index_mod.is_stale(self.meta, self.cfg)

    def stats(self):
        """Для /api/stats и шапки веба (context/web-ui.md п.1)."""
        if self.meta is None:
            return {"indexed": False}
        return {
            "indexed": True,
            "stale": self.stale(),
            "model": self.meta.get("model"),
            "builtAt": self.meta.get("builtAt"),
            "num_products": self.meta.get("num_products"),
            "num_photos": self.meta.get("num_photos"),
            "dim": self.meta.get("dim"),
            "catalog_products": len(self.catalog["products"]) if self.catalog else None,
            "decision": self.cfg.get("decision"),
            "pipeline": self.cfg.get("preprocess"),
        }

    # ---------- поиск ----------

    def search_stream(self, data):
        """Байты фото → генератор событий поиска (для SSE-стрима веба, web-ui п.4):
        {type:'stage', stage, ms} по мере прохождения конвейера, затем
        {type:'result', result}. Стадии честные: сравнение — один проход по N.
        TTA (D32): запрос размножается на вью (оригинал + флип/повороты),
        скор товара = max по вью × фото."""
        if not self.ready():
            raise RuntimeError("индекс не загружен")
        t0 = time.time()
        stages = []

        def stage(name, **extra):
            ev = {"type": "stage", "stage": name, "ms": round((time.time() - t0) * 1000, 1)}
            ev.update(extra)
            stages.append({k: ev[k] for k in ("stage", "ms")})
            yield ev

        yield from stage("приём")

        ppcfg = self.cfg.get("preprocess", {})
        view_datas = [data] + (preprocess.query_views(data, ppcfg) or [])
        prepared = [preprocess.preprocess(d, ppcfg) for d in view_datas]
        yield from stage("предобработка", views=len(view_datas))

        vecs = list(self.embedder.embed_batch(prepared))
        yield from stage("эмбеддинг")

        t1 = time.time()
        top_k = max(3, int(self.cfg.get("decision", {}).get("top_k", 3)))
        ranked, n_rows, (best_qi, best_vi) = self._rank_multi([vecs], top_k)
        compare_ms = (time.time() - t1) * 1000
        yield from stage("сравнение",
                         compared={"rows": int(n_rows), "products": self.meta["num_products"],
                                   "ms": round(compare_ms, 1)})

        verdict = self._decide(ranked)
        result = self._build_result(
            [image_to_data_uri(p) for p in prepared], verdict, ranked, n_rows,
            compare_ms, best_flat=best_vi if len(view_datas) > 1 else None)
        result["tta"] = {"views": len(view_datas)} if len(view_datas) > 1 else None
        yield from stage("решение")
        result["stages"] = stages
        yield {"type": "result", "result": result}

    def search_bytes(self, data):
        """Байты фото → итоговый результат (CLI и обычный API). Стадии и
        тайминги те же, что в стрим-версии (D4: CLI и веб показывают одно)."""
        stages = []
        result = None
        for ev in self.search_stream(data):
            if ev["type"] == "stage":
                stages.append({k: ev[k] for k in ("stage", "ms") if k in ev})
            else:
                result = ev["result"]
        result["stages"] = stages
        return result

    def search_multi_bytes(self, datas):
        """Несколько фото одного объекта (живые отзывы часто многоракурсные)
        → объединение улик: скор товара = max по всем парам
        «фото запроса (и его TTA-вью, D32) × фото карточки». Вердикт решается
        один раз на объединённых скорах. Возвращает обычный результат +
        prepared_query_all (все вью всех фото)."""
        if not self.ready():
            raise RuntimeError("индекс не загружен")
        if not datas:
            raise ValueError("пустой список фото")
        t0 = time.time()
        stages = []
        ppcfg = self.cfg.get("preprocess", {})
        vec_lists = []
        prepared_uris = []
        n_rows = 0
        n_views = 1

        for qi, data in enumerate(datas):
            view_datas = [data] + (preprocess.query_views(data, ppcfg) or [])
            n_views = max(n_views, len(view_datas))
            prepared = [preprocess.preprocess(d, ppcfg) for d in view_datas]
            vec_lists.append(list(self.embedder.embed_batch(prepared)))
            prepared_uris += [image_to_data_uri(p) for p in prepared]
            label = "фото %d" % (qi + 1)
            if len(view_datas) > 1:
                label += " (%d вью)" % len(view_datas)
            stages.append({"stage": label, "ms": round((time.time() - t0) * 1000, 1)})

        ranked_merged, n_rows, (best_qi, best_vi) = self._rank_multi(
            vec_lists, max(3, int(self.cfg.get("decision", {}).get("top_k", 3))))
        compare_ms = (time.time() - t0) * 1000
        stages.append({"stage": "решение", "ms": round(compare_ms, 1)})

        verdict = self._decide(ranked_merged)
        best_flat = best_qi * n_views + best_vi if n_views > 1 else None
        result = self._build_result(prepared_uris, verdict, ranked_merged, n_rows,
                                    compare_ms, best_flat=best_flat)
        result["stages"] = stages
        result["multi"] = {"num_queries": len(datas), "num_photos": n_rows}
        result["tta"] = {"views": n_views} if n_views > 1 else None
        result["compared"] = {
            "rows": int(n_rows),
            "products": self.meta["num_products"],
            "ms": round(compare_ms, 1),
            "queries": len(datas),
        }
        return result

    def _decide(self, ranked):
        verdict = decision.decide(ranked, self.cfg.get("decision", {}))
        # Защита от «подозрительных» фото (D16 п.5): инфографика/шаблонные близнецы
        # не дают «точного совпадения» ниже завышенного порога — исход понижается
        # до «несколько вариантов» с сохранением карточек в выдаче.
        dcfg = self.cfg.get("decision", {})
        if verdict["verdict"] == "exact" and dcfg.get("suspicious_guard", True) and ranked:
            key = (ranked[0]["product_id"], ranked[0]["matched_photo_i"])
            floor = float(dcfg.get("suspicious_floor", 0.96))
            if key in self.suspicious_keys and verdict["best_score"] < floor:
                top_k = int(dcfg.get("top_k", 3))
                verdict = {
                    "verdict": "ambiguous",
                    "items": ranked[:top_k],
                    "best_score": verdict["best_score"],
                    "confidence": verdict["best_score"],
                }
        return verdict

    def _build_result(self, prepared_uris, verdict, ranked, n_rows, compare_ms,
                      best_flat=None):
        items = []
        for it in verdict["items"]:
            product = self._product(it["product_id"])
            items.append({
                "product_id": it["product_id"],
                "name": product["name"],
                "brand": product.get("brand"),
                "wb_url": product.get("wb_url"),
                "score": round(it["score"], 4),
                "confidence_pct": round(it["score"] * 100, 1),
                "matched_photo_i": it["matched_photo_i"],
                "query_i": it.get("query_i", 0),
                "file": it.get("file"),
                "photos": product.get("photos", []),
            })
        best_q = ranked[0].get("query_i", 0) if ranked else 0
        if best_flat is None:
            best_flat = best_q
        return {
            "verdict": verdict["verdict"],
            "verdict_text": {
                "exact": "Точное совпадение",
                "ambiguous": "Точный товар не определён — возможно несколько вариантов",
                "not_found": "Товар не найден в тестовой базе",
            }[verdict["verdict"]],
            "items": items,
            "best_score": round(verdict["best_score"], 4) if verdict["best_score"] is not None else None,
            "stages": [],
            "compared": {
                "rows": int(n_rows),
                "products": self.meta["num_products"],
                "ms": round(compare_ms, 1),
            },
            "aggregation": "prototype" if self.prototype_mode else "max",
            "prepared_query": prepared_uris[best_flat] if prepared_uris else None,
            "prepared_query_all": prepared_uris,
            "model": self.meta["model"],
            "index_stale": self.stale(),
        }

    def _product(self, pid):
        for p in self.catalog["products"]:
            if p["id"] == pid:
                return p
        raise KeyError("товар %s отсутствует в каталоге" % pid)

    # ---------- «подготовленная картинка» карточки (D7) ----------

    def product_prepared_uri(self, pid, photo_i):
        """data-URI подготовленного фото карточки — вычисляется на лету для
        элементов результата (1–3 шт.), кэш не нужен."""
        product = self._product(pid)
        for ph in product.get("photos", []):
            if ph["i"] == photo_i:
                with open(os.path.join(self.data_dir, ph["file"]), "rb") as f:
                    return image_to_data_uri(preprocess.preprocess(f.read(), self.cfg.get("preprocess", {})))
        return None
