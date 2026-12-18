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
        self.template_suspicious_keys = set()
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
        # ключи «подозрительных» фото (D16 п.5): они не должны давать «exact»;
        # подмножество вида «template» (D42) дополнительно блокирует LLM-арбитра
        susp = self.meta.get("garbage", {}).get("suspicious", [])
        self.suspicious_keys = {
            (s["product_id"], s["photo_i"]) for s in susp
        }
        self.template_suspicious_keys = {
            (s["product_id"], s["photo_i"]) for s in susp
            if s.get("kind", "template") == "template"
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

    def _rank(self, vec, top_k):
        """Ранжирование товаров по вектору запроса с учётом режима агрегации.
        Возвращает (ranked, n_rows): ranked = [{product_id, score,
        matched_photo_i, file, query_i}] для top_k."""
        import numpy as _np
        if self.prototype_mode:
            sims = self.prototype_matrix @ _np.asarray(vec, dtype=_np.float32)
            order = _np.argsort(-sims)[:top_k]
            ranked = []
            for i in order:
                pid = self.prototype_pids[i]
                ranked.append({"product_id": pid, "score": float(sims[i]),
                               "matched_photo_i": None, "file": None, "query_i": 0})
            return ranked, len(self.prototype_pids)
        ranked, n_rows = index_mod.search_index(vec, self.matrix, self.meta, top_k=top_k)
        return ranked, n_rows

    def reset(self):
        """Сброс загруженной базы/индекса из памяти (после «очистить базу данных»):
        следующий поиск/статус честно скажет, что индекс не построен."""
        self.matrix = None
        self.meta = None
        self.catalog = None
        self.suspicious_keys = set()
        self.template_suspicious_keys = set()
        self.prototype_matrix = None
        self.prototype_pids = None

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
            "base_built": self.catalog.get("builtAt") if self.catalog else None,
            "decision": self.cfg.get("decision"),
            "pipeline": self.cfg.get("preprocess"),
        }

    # ---------- поиск ----------

    def search_stream(self, data):
        """Байты фото → генератор событий поиска (для SSE-стрима веба, web-ui п.4):
        {type:'stage', stage, ms} по мере прохождения конвейера, затем
        {type:'result', result}. Стадии честные: сравнение — один проход по N."""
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

        prepared = preprocess.preprocess(data, self.cfg.get("preprocess", {}))
        yield from stage("предобработка")

        vec = self.embedder.embed_batch([prepared])[0]
        yield from stage("эмбеддинг")

        t1 = time.time()
        ranked, n_rows = self._rank(vec, max(3, int(self.cfg.get("decision", {}).get("top_k", 3))))
        compare_ms = (time.time() - t1) * 1000
        yield from stage("сравнение",
                         compared={"rows": int(n_rows), "products": self.meta["num_products"],
                                   "ms": round(compare_ms, 1)})

        verdict = self._decide(ranked, query_bytes=[data])
        if verdict.get("llm"):
            yield from stage("проверка LLM",
                             llm={"model": verdict["llm"]["model"],
                                  "confidence": verdict["llm"]["confidence"],
                                  "applied": verdict["llm"]["applied"]})
        result = self._build_result([image_to_data_uri(prepared)], verdict, ranked, n_rows, compare_ms)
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
        «фото запроса × фото карточки». Вердикт решается один раз на объединённых
        скорах. Возвращает обычный результат + prepared_query_all."""
        if not self.ready():
            raise RuntimeError("индекс не загружен")
        if not datas:
            raise ValueError("пустой список фото")
        t0 = time.time()
        stages = []
        merged = {}  # product_id → ranked-запись с лучшим скором
        prepared_uris = []
        n_rows = 0

        for qi, data in enumerate(datas):
            prepared = preprocess.preprocess(data, self.cfg.get("preprocess", {}))
            vec = self.embedder.embed_batch([prepared])[0]
            prepared_uris.append(image_to_data_uri(prepared))
            ranked, n_rows = self._rank(
                vec, max(3, int(self.cfg.get("decision", {}).get("top_k", 3))))
            for r in ranked:
                cur = merged.get(r["product_id"])
                if cur is None or r["score"] > cur["score"]:
                    merged[r["product_id"]] = {**r, "query_i": qi}
            stages.append({"stage": "фото %d" % (qi + 1),
                           "ms": round((time.time() - t0) * 1000, 1)})

        ranked_merged = sorted(merged.values(), key=lambda r: -r["score"])
        ranked_merged = ranked_merged[:max(3, int(self.cfg.get("decision", {}).get("top_k", 3)))]
        compare_ms = (time.time() - t0) * 1000
        stages.append({"stage": "решение", "ms": round(compare_ms, 1)})

        verdict = self._decide(ranked_merged, query_bytes=datas)
        if verdict.get("llm"):
            stages.append({"stage": "проверка LLM",
                           "ms": round((time.time() - t0) * 1000, 1)})
        result = self._build_result(prepared_uris, verdict, ranked_merged, n_rows, compare_ms)
        result["stages"] = stages
        result["multi"] = {"num_queries": len(datas), "num_photos": n_rows}
        result["compared"] = {
            "rows": int(n_rows),
            "products": self.meta["num_products"],
            "ms": round(compare_ms, 1),
            "queries": len(datas),
        }
        return result

    def _decide(self, ranked, query_bytes=None):
        verdict = decision.decide(ranked, self.cfg.get("decision", {}))
        # Защита от «подозрительных» фото (D16 п.5): инфографика/шаблонные близнецы
        # не дают «точного совпадения» ниже завышенного порога — исход понижается
        # до «несколько вариантов» с сохранением карточек в выдаче.
        dcfg = self.cfg.get("decision", {})
        if verdict["verdict"] == "exact" and dcfg.get("suspicious_guard", True) and ranked:
            key = (ranked[0]["product_id"], ranked[0]["matched_photo_i"])
            floor = float(dcfg.get("suspicious_floor", 0.96))
            if key in self.suspicious_keys and verdict["best_score"] < floor:
                verdict = {
                    "verdict": "ambiguous",
                    "items": self._llm_candidates(ranked),
                    "best_score": verdict["best_score"],
                    "confidence": verdict["best_score"],
                    "guard_demoted": True,
                }
        # D37 (идея пользователя): LLM-арбитр для «несколько вариантов» — замер на
        # живом eval strict 13% → 40%. Guard переигрываем выборочно (D42):
        # понижение по фото, похожим на ИСКЛЮЧЁННЫЙ шаблон, LLM блокирует
        # (шаблон не должен дать exact даже с арбитром); понижение по фото,
        # похожим на фото ДРУГОГО товара (двойник расцветки/размера, замер
        # 2026-12-18: 33 из 35 подозрительных), арбитру разрешено — различение
        # близнецов и есть его работа (замер twin: LLM верен 2/2).
        if verdict["verdict"] == "ambiguous" and query_bytes \
                and not self._guard_blocks_llm(verdict, ranked):
            verdict = self._llm_overlay(verdict, ranked, query_bytes)
        return verdict

    def _llm_candidates(self, ranked):
        """Кандидаты на рассмотрение (guard-понижение, LLM, «Отклонены проверкой
        LLM»): только не ниже порога вариантов t_match, до top_k — нижепороговые
        в рассмотрение не попадают (логика пользователя 2026-12-18)."""
        dcfg = self.cfg.get("decision", {})
        floor = float(dcfg.get("t_match", 0.65))
        top_k = max(1, int(dcfg.get("top_k", 3)))
        # округление до сотых — как в решении (D47): 0.6499 отображается «65.0%»
        return [r for r in ranked if round(float(r["score"]), 2) >= floor][:top_k]

    def _guard_blocks_llm(self, verdict, ranked):
        """True — guard понизил exact из-за фото-«шаблона» (LLM запрещён).
        False — нет guard-понижения или подозрительность вида «двойник».
        Старые индексы без kind считаются шаблонными (безопасный дефолт)."""
        if not verdict.get("guard_demoted"):
            return False
        if not ranked:
            return True
        key = (ranked[0]["product_id"], ranked[0]["matched_photo_i"])
        return key in self.template_suspicious_keys

    def _llm_overlay(self, verdict, ranked, query_bytes):
        """Внешний LLM выбирает из кандидатов (или «none») — исход пересчитывается.
        Любой сбой (нет ключа, таймаут, битый ответ, низкая уверенность) →
        эмбеддинг-вердикт без изменений."""
        from .llm import get_arbiter
        arb = get_arbiter(self.cfg, stub=self.stub)
        if not arb.available():
            return verdict
        cand = self._llm_candidates(ranked)
        payload = [{"product_id": r["product_id"], "path": os.path.join(self.data_dir, r["file"])}
                   for r in cand if r.get("file")]
        if not payload:
            return verdict
        res = arb.arbitrate(query_bytes, payload)
        if not res:
            return verdict
        out = dict(verdict)
        out["llm"] = {"model": arb.name, "confidence": res["confidence"],
                      "reason": res["reason"], "applied": res["applied"]}
        if res["applied"] == "candidate":
            chosen = cand[res["answer"] - 1]
            out["verdict"] = "exact"
            out["items"] = [dict(chosen)]
            out["best_score"] = chosen["score"]
            out["confidence"] = chosen["score"]
        elif res["applied"] == "none":
            out["verdict"] = "not_found"
            out["items"] = []
        # D44 (просьба пользователя): невыбранные кандидаты остаются видны
        # рядом с вердиктом LLM — и при «exact», и при «none»
        chosen_pid = out["items"][0]["product_id"] if out["items"] else None
        out["llm"]["others"] = [c for c in cand if c["product_id"] != chosen_pid]
        return out

    def _card(self, it):
        """Карточка результата (общая для основных кандидатов и «llm_others»)."""
        product = self._product(it["product_id"])
        return {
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
        }

    def _build_result(self, prepared_uris, verdict, ranked, n_rows, compare_ms):
        items = [self._card(it) for it in verdict["items"]]
        llm_others = [self._card(it)
                      for it in (verdict.get("llm") or {}).get("others", [])]
        best_q = ranked[0].get("query_i", 0) if ranked else 0
        return {
            "verdict": verdict["verdict"],
            # текст «одного варианта» (D35) — только для ambiguous: если LLM потом
            # отклонила всех (verdict=not_found), заголовок «наиболее вероятный
            # товар» противоречил бы вердикту «не найден»
            "verdict_text": (
                "Наиболее вероятный товар — отрыв от остальных велик, "
                "но до «точного совпадения» не хватило уверенности"
                if verdict.get("single") and verdict["verdict"] == "ambiguous" else {
                    "exact": "Точное совпадение",
                    "ambiguous": "Точный товар не определён — возможно несколько вариантов",
                    "not_found": "Товар не найден в тестовой базе",
                }[verdict["verdict"]]),
            "items": items,
            "llm_others": llm_others,
            "best_score": round(verdict["best_score"], 4) if verdict["best_score"] is not None else None,
            "stages": [],
            "compared": {
                "rows": int(n_rows),
                "products": self.meta["num_products"],
                "ms": round(compare_ms, 1),
            },
            "aggregation": "prototype" if self.prototype_mode else "max",
            "llm": verdict.get("llm"),
            "prepared_query": prepared_uris[best_q] if prepared_uris else None,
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
