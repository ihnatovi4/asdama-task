"""Фильтр мусорных изображений (D16): шаблоны продавца («оставьте отзыв»,
инфографика, таблицы размеров) не должны попадать в индекс.

Шаги (нужны эмбеддинги, поэтому на этапе индексации, не в build_db):
1. По sha256: файл в ≥K разных товарах → «шаблон» → исключить целиком;
   повтор файла внутри одного товара → оставить один экземпляр.
2. Near-dup кластеризация по эмбеддингам (косинус > near_threshold) среди оставшихся:
   кластер с представителями от ≥K разных товаров → шаблон → исключить целиком;
   кластер внутри одного товара (< K) → оставить одного представителя.
3. Перекрёстная похожесть 0.85–0.95 → «подозрительное»: не исключаем, помечаем в отчёте.

Векторы передаются выровненными по списку entries; все шаги детерминированы
(перебор в отсортированном порядке).
"""
from collections import defaultdict

import numpy as np

NEAR_DUP_THRESHOLD = 0.97
SUSPICIOUS_LO = 0.85
SUSPICIOUS_HI = 0.95
TEMPLATE_K_PRODUCTS = 3


def _sorted_entries(entries):
    return sorted(entries, key=lambda e: (e["product_id"], e["photo_i"], e.get("sha256", "")))


def exact_dedup(entries, k_products=TEMPLATE_K_PRODUCTS):
    """Дедуп по sha256. Возвращает (keep, excluded).

    Одинаковый файл у ≥K разных товаров — шаблон продавца (исключается весь).
    Повтор файла внутри одного товара — остаётся первый экземпляр.
    """
    groups = defaultdict(list)
    for e in _sorted_entries(entries):
        if e.get("sha256"):
            groups[e["sha256"]].append(e)
    template_shas = {
        sha for sha, g in groups.items()
        if len({x["product_id"] for x in g}) >= k_products
    }
    keep, excluded = [], []
    seen_product_sha = set()
    for e in _sorted_entries(entries):
        sha = e.get("sha256")
        if sha and sha in template_shas:
            excluded.append({"entry": e, "reason": "template"})
        elif sha:
            key = (sha, e["product_id"])
            if key in seen_product_sha:
                excluded.append({"entry": e, "reason": "exact_dup"})
            else:
                seen_product_sha.add(key)
                keep.append(e)
        else:
            keep.append(e)
    return keep, excluded


def cluster_near_dups(vectors, threshold=NEAR_DUP_THRESHOLD):
    """Жадная кластеризация нормированных векторов: кластер = точка + все
    неприсвоенные с косинусом > threshold. Возвращает список кластеров (индексы)."""
    n = len(vectors)
    if n == 0:
        return []
    mat = np.asarray(vectors, dtype=np.float32)
    sims = mat @ mat.T
    assigned = np.zeros(n, dtype=bool)
    clusters = []
    for i in range(n):
        if assigned[i]:
            continue
        members = [j for j in range(i, n) if not assigned[j] and sims[i, j] > threshold]
        for j in members:
            assigned[j] = True
        clusters.append(members)
    return clusters


def filter_garbage(entries, vectors, k_products=TEMPLATE_K_PRODUCTS,
                   near_threshold=NEAR_DUP_THRESHOLD,
                   suspicious_lo=SUSPICIOUS_LO, suspicious_hi=SUSPICIOUS_HI):
    """entries — [{product_id, photo_i, file, sha256}, ...]; vectors — выровненные
    по entries нормированные векторы.

    Возвращает {'keep': [...entries], 'excluded': [{entry, reason, ...}],
    'suspicious': [{entry, max_sim}]}.
    """
    orig_idx = {id(e): i for i, e in enumerate(entries)}  # векторы выровнены по исходному порядку

    keep, excluded = exact_dedup(entries, k_products)
    kept_vecs = [vectors[orig_idx[id(e)]] for e in keep]
    clusters = cluster_near_dups(kept_vecs, near_threshold)

    final_keep = []
    for cluster in clusters:
        members = [keep[j] for j in cluster]
        products = {m["product_id"] for m in members}
        if len(products) >= k_products:
            # near-dup шаблон у ≥K разных товаров → исключить целиком
            for m in members:
                excluded.append({"entry": m, "reason": "template", "cluster_products": len(products)})
        else:
            # похожесть внутри одного товара (< K товаров) → один представитель
            final_keep.append(members[0])
            for m in members[1:]:
                excluded.append({"entry": m, "reason": "intra_dup"})

    # «подозрительные»: перекрёстная похожесть в диапазоне [lo, hi) — только пометка
    suspicious = []
    if final_keep:
        mat = np.stack([vectors[orig_idx[id(e)]] for e in final_keep])
        sims = mat @ mat.T
        for i, e in enumerate(final_keep):
            other = [sims[i, j] for j in range(len(final_keep))
                     if final_keep[j]["product_id"] != e["product_id"]]
            if other:
                mx = float(max(other))
                if suspicious_lo <= mx < suspicious_hi:
                    suspicious.append({"entry": e, "max_sim": mx})

    return {"keep": final_keep, "excluded": excluded, "suspicious": suspicious}
