# -*- coding: utf-8 -*-
"""Тесты фильтра мусора (D16) на синтетических эмбеддингах:
шаблон у K товаров → исключён; дубль внутри товара → один представитель;
точный дедуп; «подозрительные» — помечаются, но не исключаются."""
import numpy as np

from app.garbage import cluster_near_dups, exact_dedup, filter_garbage


def basis(i, dim=8):
    v = np.zeros(dim, dtype=np.float32)
    v[i] = 1.0
    return v


def mix(v1, v2, a):
    """Вектор с косинусом a к v1 в плоскости (v1, v2)."""
    w = a * v1 + np.sqrt(1 - a * a) * v2
    return (w / np.linalg.norm(w)).astype(np.float32)


def entry(pid, i, sha=""):
    return {"product_id": pid, "photo_i": i, "file": "photos/%d/big_%d.png" % (pid, i), "sha256": sha}


def test_cluster_near_dups():
    vecs = [basis(0), mix(basis(0), basis(1), 0.99), basis(2)]
    clusters = cluster_near_dups(vecs, 0.97)
    sizes = sorted(len(c) for c in clusters)
    assert sizes == [1, 2]
    merged = [c for c in clusters if len(c) == 2][0]
    assert {0, 1} == set(merged)


def test_exact_dedup_within_product():
    # повтор файла внутри одного товара → остаётся первый; у других товаров свои
    entries = [entry(1, 1, sha="x"), entry(1, 2, sha="x"), entry(2, 1, sha="y")]
    keep, excluded = exact_dedup(entries)
    assert [(e["product_id"], e["photo_i"]) for e in keep] == [(1, 1), (2, 1)]
    assert len(excluded) == 1 and excluded[0]["reason"] == "exact_dup"


def test_exact_same_file_few_products_kept():
    # одинаковый файл у 2 товаров (< K) — ещё не шаблон: оба остаются
    entries = [entry(1, 1, sha="x"), entry(2, 1, sha="x"), entry(3, 1, sha="y")]
    keep, excluded = exact_dedup(entries)
    assert len(keep) == 3 and excluded == []


def test_template_across_k_products_excluded():
    # одинаковый вектор (near-dup) у 3 разных товаров → шаблон, исключить целиком
    entries = [
        entry(1, 1), entry(2, 1), entry(3, 1),
        entry(1, 2), entry(2, 2), entry(3, 2),
    ]
    vecs = [basis(0), basis(0), basis(0), basis(1), basis(2), basis(3)]
    res = filter_garbage(entries, vecs, k_products=3)
    kept_pids = {(e["product_id"], e["photo_i"]) for e in res["keep"]}
    assert kept_pids == {(1, 2), (2, 2), (3, 2)}
    assert all(x["reason"] == "template" for x in res["excluded"])
    assert len(res["excluded"]) == 3


def test_template_by_sha256_across_k_products():
    # одинаковый файл (тот же sha256) у 3 товаров → шаблон ещё до эмбеддингов
    entries = [
        entry(1, 1, sha="tpl"), entry(2, 1, sha="tpl"), entry(3, 1, sha="tpl"),
        entry(1, 2, sha="a"), entry(2, 2, sha="b"),
    ]
    vecs = [basis(0), basis(0), basis(0), basis(1), basis(2)]
    res = filter_garbage(entries, vecs, k_products=3)
    kept = {(e["product_id"], e["photo_i"]) for e in res["keep"]}
    assert kept == {(1, 2), (2, 2)}
    assert len(res["excluded"]) == 3 and all(x["reason"] == "template" for x in res["excluded"])


def test_intra_product_dup_keeps_one():
    entries = [entry(1, 1), entry(1, 2), entry(2, 1)]
    vecs = [basis(0), mix(basis(0), basis(1), 0.99), basis(2)]
    res = filter_garbage(entries, vecs, k_products=3)
    assert len(res["keep"]) == 2
    kept = {(e["product_id"], e["photo_i"]) for e in res["keep"]}
    assert (1, 1) in kept and (1, 2) not in kept  # представитель — первый
    assert any(x["reason"] == "intra_dup" for x in res["excluded"])


def test_two_products_same_image_is_not_template():
    # одинаковая картинка только у 2 товаров (< K) → не шаблон:
    # у КАЖДОГО товара остаётся свой экземпляр (иначе фото одного товара
    # «утаскивает» совпадения у другого — баг с реальной базы)
    entries = [entry(1, 1), entry(2, 1), entry(3, 1)]
    vecs = [basis(0), basis(0), basis(1)]
    res = filter_garbage(entries, vecs, k_products=3)
    kept = {(e["product_id"], e["photo_i"]) for e in res["keep"]}
    assert kept == {(1, 1), (2, 1), (3, 1)}


def test_two_products_dup_within_each_keeps_one_per_product():
    # дубль-кластер внутри каждого из 2 товаров → по одному на товар
    entries = [entry(1, 1), entry(1, 2), entry(2, 1), entry(2, 2), entry(3, 1)]
    vecs = [basis(0), basis(0), basis(0), basis(0), basis(5)]
    res = filter_garbage(entries, vecs, k_products=3)
    kept = {(e["product_id"], e["photo_i"]) for e in res["keep"]}
    assert kept == {(1, 1), (2, 1), (3, 1)}


def test_suspicious_flagged_not_excluded():
    # перекрёстная похожесть ~0.9 → пометка, все остаются в индексе
    e1, e2 = entry(1, 1), entry(2, 1)
    vecs = [basis(0), mix(basis(0), basis(1), 0.9)]
    res = filter_garbage([e1, e2], vecs)
    assert len(res["keep"]) == 2
    assert len(res["suspicious"]) == 2
    assert all(0.85 <= s["max_sim"] < 0.95 for s in res["suspicious"])


def test_all_distinct_kept():
    entries = [entry(1, 1), entry(2, 1), entry(3, 1)]
    vecs = [basis(0), basis(1), basis(2)]
    res = filter_garbage(entries, vecs)
    assert len(res["keep"]) == 3 and res["excluded"] == [] and res["suspicious"] == []


def test_suspicious_kind_template_vs_twin():
    """D42: вид подозрительности — с КЕМ совпадение. Похожесть на исключённый
    шаблон → kind='template'; на фото другого товара (оба в индексе) → 'twin'."""
    entries = [
        entry(1, 1), entry(2, 1), entry(3, 1),          # общий шаблон → исключится
        entry(4, 1),                                    # похож на шаблон
        entry(5, 1), entry(6, 1),                       # двойники, оба остаются
    ]
    t = basis(0)
    vecs = [
        t, t, t,
        mix(t, basis(7), 0.9),                          # ~0.9 к шаблону
        basis(2), mix(basis(2), basis(7), 0.9),         # ~0.9 друг к другу
    ]
    res = filter_garbage(entries, vecs, k_products=3)
    kept = {(e["product_id"], e["photo_i"]) for e in res["keep"]}
    assert kept == {(4, 1), (5, 1), (6, 1)}  # шаблон исключается целиком (D16)
    kinds = {(s["entry"]["product_id"], s["entry"]["photo_i"]): s["kind"]
             for s in res["suspicious"]}
    assert kinds[(4, 1)] == "template"   # контрагент — исключённый шаблон
    assert kinds[(5, 1)] == "twin"       # контрагент — живое фото товара 6
    assert kinds[(6, 1)] == "twin"
