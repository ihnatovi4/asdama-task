# -*- coding: utf-8 -*-
"""Тесты decision-логики трёх исходов (D3): пороги, margin, top_k, границы."""
import pytest

from app.decision import decide

CFG = {"t_exact": 0.90, "t_match": 0.75, "margin": 0.02, "top_k": 3}


def item(pid, score):
    return {"product_id": pid, "score": score}


def test_exact_match():
    res = decide([item(1, 0.95), item(2, 0.80), item(3, 0.70)], CFG)
    assert res["verdict"] == "exact"
    assert [i["product_id"] for i in res["items"]] == [1]
    assert res["confidence"] == 0.95


def test_exact_requires_margin():
    # score выше T_exact, но отрыв от второго меньше margin → не exact
    res = decide([item(1, 0.95), item(2, 0.945)], CFG)
    assert res["verdict"] == "ambiguous"
    assert len(res["items"]) == 2


def test_margin_boundary_is_inclusive():
    res = decide([item(1, 0.92), item(2, 0.90)], CFG)  # отрыв ровно margin
    assert res["verdict"] == "exact"


def test_ambiguous_up_to_top_k():
    scored = [item(i, 0.85 - i * 0.01) for i in range(1, 6)]
    res = decide(scored, CFG)
    assert res["verdict"] == "ambiguous"
    assert len(res["items"]) == 3  # top_k


def test_not_found():
    res = decide([item(1, 0.5), item(2, 0.3)], CFG)
    assert res["verdict"] == "not_found"
    assert res["items"] == []
    assert res["best_score"] == 0.5


def test_empty_scores():
    res = decide([], CFG)
    assert res["verdict"] == "not_found"
    assert res["best_score"] is None


def test_boundaries_inclusive():
    # ровно T_match → ambiguous; ровно T_exact с достаточным отрывом → exact
    assert decide([item(1, 0.75), item(2, 0.10)], CFG)["verdict"] == "ambiguous"
    assert decide([item(1, 0.90), item(2, 0.10)], CFG)["verdict"] == "exact"
    # 0.89 ниже T_exact → ambiguous при нормальном отрыве
    assert decide([item(1, 0.89), item(2, 0.10)], CFG)["verdict"] == "ambiguous"


def test_single_item_exact():
    res = decide([item(1, 0.93)], CFG)
    assert res["verdict"] == "exact"


def test_thresholds_from_cfg_not_hardcoded():
    cfg = {"t_exact": 0.50, "t_match": 0.30, "margin": 0.20, "top_k": 3}
    assert decide([item(1, 0.55), item(2, 0.30)], cfg)["verdict"] == "exact"  # отрыв 0.25 ≥ margin
    assert decide([item(1, 0.55), item(2, 0.52)], cfg)["verdict"] == "ambiguous"  # отрыв 0.03 < margin
    assert decide([item(1, 0.29)], cfg)["verdict"] == "not_found"
