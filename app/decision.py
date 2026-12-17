"""Логика трёх исходов (D3) — пороги из конфига, не зашиты в код:

exact:     s₁ ≥ T_exact и (s₁ − s₂) ≥ margin → «точное совпадение»
ambiguous: T_match ≤ s₁ < T_exact (или отрыв меньше margin) → до top_k вариантов
not_found: s₁ < T_match
"""
from math import inf

VERDICTS = ("exact", "ambiguous", "not_found")


def decide(scored, cfg):
    """scored — список карточек с score, отсортированный по убыванию
    [{product_id, score, ...}, ...]; cfg — секция decision конфига.

    Возвращает {'verdict': ..., 'items': [...], 'best_score': float|None,
    'confidence': float|None} — items уже обрезаны по правилам исхода.
    """
    t_exact = float(cfg.get("t_exact", 0.90))
    t_match = float(cfg.get("t_match", 0.75))
    margin = float(cfg.get("margin", 0.02))
    top_k = int(cfg.get("top_k", 3))

    if not scored:
        return {"verdict": "not_found", "items": [], "best_score": None, "confidence": None}

    s1 = float(scored[0]["score"])
    s2 = float(scored[1]["score"]) if len(scored) > 1 else -inf

    if s1 >= t_exact and (s1 - s2) >= margin:
        return {"verdict": "exact", "items": [scored[0]], "best_score": s1, "confidence": s1}
    if s1 >= t_match:
        return {
            "verdict": "ambiguous",
            "items": list(scored[:top_k]),
            "best_score": s1,
            "confidence": s1,
        }
    return {"verdict": "not_found", "items": [], "best_score": s1, "confidence": s1}
