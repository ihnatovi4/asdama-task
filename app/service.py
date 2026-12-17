"""SearchService — собирает конвейер целиком для CLI и веба: одинаковая
информация в обоих интерфейсах (D4): стадии, вердикт, уверенность, карточки.
"""
import base64
import io
import os
import time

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
        return self.meta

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
        ranked, n_rows = index_mod.search_index(
            vec, self.matrix, self.meta,
            top_k=max(3, int(self.cfg.get("decision", {}).get("top_k", 3))))
        compare_ms = (time.time() - t1) * 1000
        yield from stage("сравнение",
                         compared={"rows": int(n_rows), "products": self.meta["num_products"],
                                   "ms": round(compare_ms, 1)})

        verdict = self._decide(ranked)
        result = self._build_result(prepared, verdict, ranked, n_rows, compare_ms)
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

    def _build_result(self, prepared, verdict, ranked, n_rows, compare_ms):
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
                "file": it.get("file"),
                "photos": product.get("photos", []),
            })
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
            "prepared_query": image_to_data_uri(prepared),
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
