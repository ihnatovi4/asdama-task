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


def test_scores_compare_rounded_to_hundredths():
    """D47: 0.7999 показывается как «80.0%» — и должен решать как 0.80,
    а не уводить спор в LLM из-за скрытого хвоста float."""
    res = decide([item(1, 0.7999), item(2, 0.60)],
                 {"t_exact": 0.80, "t_match": 0.65, "margin": 0.02, "top_k": 3})
    assert res["verdict"] == "exact"
    assert res["best_score"] == 0.8


def test_thresholds_from_cfg_not_hardcoded():
    cfg = {"t_exact": 0.50, "t_match": 0.30, "margin": 0.20, "top_k": 3}
    assert decide([item(1, 0.55), item(2, 0.30)], cfg)["verdict"] == "exact"  # отрыв 0.25 ≥ margin
    assert decide([item(1, 0.55), item(2, 0.52)], cfg)["verdict"] == "ambiguous"  # отрыв 0.03 < margin
    assert decide([item(1, 0.29)], cfg)["verdict"] == "not_found"


def test_variant_gap_hides_tail_when_lead_is_big():
    """D35 (идея пользователя): большой отрыв топ-1 в «несколько вариантов» —
    хвост не показываем, остаётся только лидер (single=True)."""
    scored = [
        {"product_id": 1, "score": 0.729},
        {"product_id": 2, "score": 0.607},
        {"product_id": 3, "score": 0.58},
    ]
    res = decide(scored, {"t_exact": 0.80, "t_match": 0.70, "margin": 0.02,
                                   "top_k": 3, "variant_gap": 0.05})
    assert res["verdict"] == "ambiguous"
    assert [it["product_id"] for it in res["items"]] == [1]
    assert res["single"] is True


def test_variant_gap_keeps_variants_when_scores_are_close():
    """Настоящие конкурирующие варианты (близнецы-расцветки, отрыв ≤0.023 на
    живом eval) — показываем все top_k, single не выставляется."""
    scored = [
        {"product_id": 1, "score": 0.782},
        {"product_id": 2, "score": 0.762},
        {"product_id": 3, "score": 0.75},
    ]
    res = decide(scored, {"t_exact": 0.80, "t_match": 0.70, "margin": 0.02,
                                   "top_k": 3, "variant_gap": 0.05})
    assert res["verdict"] == "ambiguous"
    assert len(res["items"]) == 3
    assert "single" not in res


def test_variant_gap_off_by_default():
    """Без ключа (или 0) — все кандидаты, но только не ниже t_match
    (нижепороговые исключаются ещё на этапе кандидатов)."""
    scored = [{"product_id": 1, "score": 0.729}, {"product_id": 2, "score": 0.5}]
    assert len(decide(scored, {"t_match": 0.70, "top_k": 3})["items"]) == 1
    res = decide(scored, {"t_match": 0.70, "top_k": 3, "variant_gap": 0})
    assert len(res["items"]) == 1


def test_ambiguous_items_are_above_t_match():
    """Кандидаты «нескольких вариантов» — только не ниже t_match (логика
    пользователя 2026-12-18): нижепороговые не попадают ни в выдачу, ни к LLM."""
    scored = [item(1, 0.78), item(2, 0.60), item(3, 0.55)]
    res = decide(scored, {"t_exact": 0.80, "t_match": 0.65, "margin": 0.02,
                                   "top_k": 3, "variant_gap": 0})
    assert res["verdict"] == "ambiguous"
    assert [it["product_id"] for it in res["items"]] == [1]
