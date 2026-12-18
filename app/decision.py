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

    # скорости сравниваются округлёнными до сотых (D47): показ «80.0%» при
    # реальном 0.7999 не должен уводить спор в LLM — видно 80.0 → решает 80
    s1 = round(float(scored[0]["score"]), 2)
    s2 = round(float(scored[1]["score"]), 2) if len(scored) > 1 else -inf

    if s1 >= t_exact and (s1 - s2) >= margin:
        return {"verdict": "exact", "items": [scored[0]], "best_score": s1, "confidence": s1}
    if s1 >= t_match:
        # кандидаты = только варианты не ниже порога вариантов (логика пользователя
        # 2026-12-18): нижепороговые хвосты — шум, они не попадают ни в выдачу,
        # ни на рассмотрение LLM; округление как у сравнения (D47)
        items = [s for s in scored if round(float(s["score"]), 2) >= t_match][:top_k]
        # D35 (идея пользователя): большой отрыв топ-1 → остальные не показываем —
        # хвост здесь шум, а не конкурирующие варианты. Порог variant_gap
        # (0 или отсутствие ключа = показывать все top_k, как раньше).
        # Замер на живом eval: настоящие близнецы-расцветки имеют отрыв ≤0.023,
        # шумные хвосты — ≥0.122; порог 0.05 разделяет и метрики не меняет.
        variant_gap = float(cfg.get("variant_gap", 0) or 0)
        if variant_gap > 0 and (s1 - s2) >= variant_gap:
            items = [scored[0]]
            return {"verdict": "ambiguous", "items": items,
                    "best_score": s1, "confidence": s1, "single": True}
        return {"verdict": "ambiguous", "items": items,
                "best_score": s1, "confidence": s1}
    return {"verdict": "not_found", "items": [], "best_score": s1, "confidence": s1}
