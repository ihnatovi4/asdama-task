"""Индекс: embeddings.npy + index.json (D15) — без векторных БД.

Построение инкрементальное (D8): кэш эмбеддингов по ключу
sha256(файл фото) + модель + хэш конвейера — пересборка считает только новое.
При изменении параметров предобработки хэш конвейера меняется → кэш не
переиспользуется, index.json помечает несоответствие (предупреждение в UI).
"""
import hashlib
import json
import os
import time

import numpy as np

from . import preprocess
from .garbage import filter_garbage

INDEX_SCHEMA = "asdama-index"
VERSION = 1


def load_catalog(catalog_path):
    with open(catalog_path, "r", encoding="utf-8") as f:
        cat = json.load(f)
    if cat.get("schema") != "asdama-catalog":
        raise ValueError("%s: не похоже на catalog.json (schema=%s)" % (catalog_path, cat.get("schema")))
    return cat


def collect_entries(catalog):
    """catalog.json → плоский список фото-записей для индексации."""
    entries = []
    for p in catalog["products"]:
        for ph in p.get("photos", []):
            entries.append({
                "product_id": p["id"],
                "photo_i": ph["i"],
                "file": ph["file"],  # относительный путь от data/
                "sha256": ph.get("sha256", ""),
            })
    return entries


def _cache_path(cache_dir, sha, model_name, phash):
    return os.path.join(cache_dir, "emb_%s_%s_%s.npy" % (sha[:16], model_name.replace("/", "_"), phash))


def build_index(cfg, catalog_path, embedder, data_dir=None, progress=None, batch_size=16):
    """Строит (инкрементально) и сохраняет индекс.

    data_dir — каталог data/ (по умолчанию рядом с catalog.json).
    progress(done, total, label) — колбэк прогресса.
    Возвращает (matrix, meta) сохранённого индекса.
    """
    catalog_path = os.path.abspath(catalog_path)
    data_dir = data_dir or os.path.dirname(catalog_path)
    cache_dir = os.path.join(data_dir, "cache", "embeddings")
    os.makedirs(cache_dir, exist_ok=True)

    phash = None
    from .config import pipeline_hash
    phash = pipeline_hash(cfg)
    model_name = embedder.name

    catalog = load_catalog(catalog_path)
    entries = collect_entries(catalog)
    if not entries:
        raise RuntimeError("в каталоге нет фото — сначала запустите python -m app build-db")

    vectors = np.empty((len(entries), embedder.dim if embedder.dim else 512), dtype=np.float32)
    pending = []  # (idx, img_path)
    for i, e in enumerate(entries):
        cpath = _cache_path(cache_dir, e["sha256"] or e["file"], model_name, phash)
        if os.path.exists(cpath):
            vectors[i] = np.load(cpath)
        else:
            pending.append(i)

    def label(i):
        e = entries[i]
        return "%s / фото %s" % (e["product_id"], e["photo_i"])

    done0 = len(entries) - len(pending)
    if progress:
        progress(done0, len(entries), label(pending[0]) if pending else "")
    for start in range(0, len(pending), batch_size):
        chunk = pending[start:start + batch_size]
        imgs = []
        for i in chunk:
            path = os.path.join(data_dir, entries[i]["file"])
            with open(path, "rb") as f:
                imgs.append(preprocess.preprocess(f.read(), cfg.get("preprocess", {})))
        vecs = embedder.embed_batch(imgs)
        for i, v in zip(chunk, vecs):
            vectors[i] = v
            cpath = _cache_path(cache_dir, entries[i]["sha256"] or entries[i]["file"], model_name, phash)
            np.save(cpath, v.astype(np.float32))
        if progress:
            progress(done0 + start + len(chunk), len(entries), label(chunk[-1]))

    # фильтр мусора (D16) — исключения не попадают в индекс, но остаются в отчёте
    report = filter_garbage(entries, vectors)
    keep_rows = sorted(entries.index(e) for e in report["keep"])

    matrix = vectors[keep_rows].astype(np.float32)
    items = []
    for row, idx in enumerate(keep_rows):
        e = entries[idx]
        items.append({
            "product_id": e["product_id"],
            "photo_i": e["photo_i"],
            "file": e["file"],
            "sha256": e["sha256"],
        })

    meta = {
        "schema": INDEX_SCHEMA,
        "version": VERSION,
        "builtAt": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "model": model_name,
        "pipeline_hash": phash,
        "dim": int(matrix.shape[1]),
        "num_products": len({it["product_id"] for it in items}),
        "num_photos": len(items),
        "catalog_builtAt": catalog.get("builtAt"),
        "items": items,
        "garbage": {
            "excluded": [
                {"product_id": x["entry"]["product_id"], "photo_i": x["entry"]["photo_i"],
                 "file": x["entry"]["file"], "reason": x["reason"]}
                for x in report["excluded"]
            ],
            "suspicious": [
                {"product_id": s["entry"]["product_id"], "photo_i": s["entry"]["photo_i"],
                 "file": s["entry"]["file"], "max_sim": round(s["max_sim"], 4),
                 "kind": s.get("kind", "template")}
                for s in report["suspicious"]
            ],
        },
    }

    index_dir = os.path.join(data_dir, "index")
    os.makedirs(index_dir, exist_ok=True)
    np.save(os.path.join(index_dir, "embeddings.npy"), matrix)
    with open(os.path.join(index_dir, "index.json"), "w", encoding="utf-8") as f:
        json.dump(meta, f, ensure_ascii=False, indent=2)
    return matrix, meta


def load_index(data_dir):
    """Загружает индекс: (matrix, meta)."""
    index_dir = os.path.join(data_dir, "index")
    matrix = np.load(os.path.join(index_dir, "embeddings.npy"))
    with open(os.path.join(index_dir, "index.json"), "r", encoding="utf-8") as f:
        meta = json.load(f)
    return matrix, meta


def is_stale(meta, cfg):
    """Индекс устарел, если модель/параметры предобработки изменились (D3)."""
    from .config import pipeline_hash
    return meta.get("pipeline_hash") != pipeline_hash(cfg)


def search_index(query_vec, matrix, meta, top_k=3):
    """Поиск: скалярное произведение с матрицей (мс на ~600 векторов),
    агрегация score товара = max по его фото (D12) + какое фото сработало."""
    sims = matrix @ np.asarray(query_vec, dtype=np.float32)
    best = {}
    for row, item in enumerate(meta["items"]):
        pid = item["product_id"]
        s = float(sims[row])
        if pid not in best or s > best[pid][0]:
            best[pid] = (s, item)
    ranked = [
        {"product_id": pid, "score": s, "matched_photo_i": it["photo_i"], "file": it["file"]}
        for pid, (s, it) in best.items()
    ]
    ranked.sort(key=lambda r: -r["score"])
    return ranked[:top_k], sims.shape[0]
