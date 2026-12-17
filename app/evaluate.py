"""Оценка качества поиска и подбор порогов на живых фото (eval).

Фото из отзывов лежат в eval/photos/ и именуются по артикулу товара
(«<nmID>-<N>.webp») — артикул из имени = ground truth:
  товар в базе     → ожидаем «точное совпадение» с этим товаром;
  товара нет в базе → ожидаем «не найдено».

Эмбеддинг считается один раз на фото, пороги перебираются сеткой поверх
сохранённых ранжированных списков (decision чистая функция — D3).
"""
import json
import os
import re
import time

from . import decision, index as index_mod, preprocess

PHOTO_EXTS = {".jpg", ".jpeg", ".png", ".webp"}
TOPK_RAW = 5  # сколько позиций храним для сетки порогов


def parse_expected_id(filename):
    """Артикул из начала имени файла («1241395435-2.webp» → 1241395435)."""
    m = re.match(r"(\d{6,})", os.path.basename(filename))
    return int(m.group(1)) if m else None


def collect_photos(eval_dir):
    if not os.path.isdir(eval_dir):
        return []
    return sorted(
        f for f in os.listdir(eval_dir)
        if os.path.splitext(f)[1].lower() in PHOTO_EXTS and parse_expected_id(f)
    )


def collect_rows(svc, eval_dir, log=print):
    """Прогон всех eval-фото через конвейер один раз. Возвращает строки:
    {file, expected, in_base, ranked (top TOPK_RAW), preprocess_ms, embed_ms}.
    Ранжирование через svc._rank — учитывает режим агрегации (max/prototype)."""
    rows = []
    files = collect_photos(eval_dir)
    log("фото: %d" % len(files))
    catalog_ids = {p["id"] for p in svc.catalog["products"]}
    for k, fname in enumerate(files, 1):
        path = os.path.join(eval_dir, fname)
        with open(path, "rb") as f:
            data = f.read()
        t0 = time.time()
        prepared = preprocess.preprocess(data, svc.cfg.get("preprocess", {}))
        t1 = time.time()
        vec = svc.embedder.embed_batch([prepared])[0]
        t2 = time.time()
        ranked, _ = svc._rank(vec, TOPK_RAW)
        expected = parse_expected_id(fname)
        rows.append({
            "file": fname,
            "expected": expected,
            "in_base": expected in catalog_ids,
            "ranked": ranked,
            "preprocess_ms": round((t1 - t0) * 1000, 1),
            "embed_ms": round((t2 - t1) * 1000, 1),
        })
        top = ranked[0] if ranked else None
        log("  [%d/%d] %s → топ: %s (%.1f%%)" % (
            k, len(files), fname,
            top["product_id"] if top else "—",
            top["score"] * 100 if top else 0))
    return rows


def classify(row, verdict, cfg_decision):
    """Классификация результата против ground truth.
    exact_hit / in_top / correct_nf / false_positive / miss."""
    expected = row["expected"]
    top_ids = [it["product_id"] for it in verdict["items"]]
    if not row["in_base"]:
        return "correct_nf" if verdict["verdict"] == "not_found" else "false_positive"
    if verdict["verdict"] == "exact" and top_ids and top_ids[0] == expected:
        return "exact_hit"
    if expected in top_ids:
        return "in_top"
    return "miss"


def metrics(rows, svc, dcfg):
    """Метрики при заданных порогах (и guard'e) поверх сохранённых ranked."""
    saved = dict(svc.cfg.get("decision", {}))
    svc.cfg["decision"] = {**saved, **dcfg}
    counts = {"exact_hit": 0, "in_top": 0, "correct_nf": 0, "false_positive": 0, "miss": 0}
    for row in rows:
        verdict = svc._decide(row["ranked"])
        counts[classify(row, verdict, svc.cfg["decision"])] += 1
    svc.cfg["decision"] = saved
    total = len(rows)
    strict = counts["exact_hit"] + counts["correct_nf"]
    top = strict + counts["in_top"]
    return {
        "counts": counts,
        "total": total,
        "strict_acc": round(strict / total, 3) if total else 0,
        "top3_acc": round(top / total, 3) if total else 0,
    }


def grid_search(rows, svc, log=print):
    """Сетка порогов: t_exact × t_match × margin. Возвращает топ-5 конфигов."""
    results = []
    for t_exact in [0.80, 0.82, 0.85, 0.88, 0.90, 0.92, 0.94, 0.96, 0.98]:
        for t_match in [0.55, 0.60, 0.65, 0.70, 0.75, 0.80, 0.85]:
            for margin in [0.0, 0.01, 0.02, 0.03, 0.05]:
                m = metrics(rows, svc, {"t_exact": t_exact, "t_match": t_match, "margin": margin})
                results.append({"t_exact": t_exact, "t_match": t_match, "margin": margin, **m})
    results.sort(key=lambda r: (-r["strict_acc"], -r["top3_acc"], r["t_match"]))
    for r in results[:5]:
        log("  t_exact=%.2f t_match=%.2f margin=%.2f → strict %.0f%%, top3 %.0f%% | %s" % (
            r["t_exact"], r["t_match"], r["margin"], r["strict_acc"] * 100,
            r["top3_acc"] * 100, r["counts"]))
    return results


def run(svc, eval_dir, log=print, with_grid=True):
    rows = collect_rows(svc, eval_dir, log=log)
    if not rows:
        log("Нет фото в %s (нужно именовать <артикул>-<N>.jpg)" % eval_dir)
        return None

    current = metrics(rows, svc, {})
    log("Текущие пороги: %s" % svc.cfg.get("decision"))
    log("  strict accuracy: %.0f%% | в топ-3: %.0f%%" % (
        current["strict_acc"] * 100, current["top3_acc"] * 100))
    log("  %s" % current["counts"])

    best = None
    if with_grid:
        log("Сетка порогов (топ-5):")
        grid = grid_search(rows, svc, log=log)
        best = grid[0] if grid else None

    # детализация промахов при текущих порогах
    problems = []
    for row in rows:
        verdict = svc._decide(row["ranked"])
        cls = classify(row, verdict, svc.cfg["decision"])
        if cls not in ("exact_hit", "correct_nf"):
            top = ", ".join("%s %.0f%%" % (it["product_id"], it["score"] * 100) for it in verdict["items"]) or "—"
            problems.append("%s: %s (ожидал %s) | вердикт %s | топ: %s" % (
                row["file"], cls, row["expected"], verdict["verdict"], top))
    if problems:
        log("Проблемные кейсы:")
        for p in problems:
            log("  " + p)

    report = {
        "generatedAt": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "model": svc.meta["model"],
        "num_photos": len(rows),
        "current": current,
        "best": best,
        "rows": [{k: r[k] for k in ("file", "expected", "in_base")} for r in rows],
        "problems": problems,
    }
    return report
