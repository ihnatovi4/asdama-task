"""CLI по ТЗ — единая точка входа: python -m app index|search|serve|evaluate|build-db.
CLI и веб показывают одну и ту же информацию (D4): стадии, вердикт, уверенность.
"""
import argparse
import sys
import time

from .config import load_config
from .service import SearchService


def _fmt_score(s):
    return "%5.1f%%" % (s * 100)


def cmd_index(args, cfg):
    svc = SearchService(cfg, stub=args.stub, data_dir=args.data_dir)
    t0 = time.time()
    last_line = [None]

    def progress(done, total, label):
        if total == 0:
            return
        elapsed = time.time() - t0
        eta = (elapsed / done) * (total - done) if done else 0
        line = "индексация: %d/%d (ETA %.0f c) — %s" % (done, total, eta, label)
        if last_line[0] != line:
            last_line[0] = line
            print("\r" + line + " " * 8, end="", flush=True)

    meta = svc.build_index(progress=progress)
    print()
    garbage = meta.get("garbage", {})
    print("Готово за %.0f c: товаров %s, фото в индексе %s (dim %s, модель %s)" % (
        time.time() - t0, meta["num_products"], meta["num_photos"], meta["dim"], meta["model"]))
    if garbage.get("excluded"):
        print("Фильтр мусора: исключено %d фото (%s)" % (
            len(garbage["excluded"]),
            ", ".join("%s: %d" % (r, sum(1 for x in garbage["excluded"] if x["reason"] == r))
                      for r in sorted({x["reason"] for x in garbage["excluded"]}))))
    if garbage.get("suspicious"):
        print("Подозрительных (не исключены): %d" % len(garbage["suspicious"]))
    return 0


def cmd_search(args, cfg):
    datas = []
    for path in args.photo:
        with open(path, "rb") as f:
            datas.append(f.read())
    svc = SearchService(cfg, stub=args.stub, data_dir=args.data_dir)
    svc.load_index()
    if svc.stale():
        print("ВНИМАНИЕ: индекс устарел (изменились модель/предобработка) — пересоберите: python -m app index")

    if len(datas) == 1:
        res = svc.search_bytes(datas[0])
    else:
        print("Мульти-запрос: %d фото — скор товара = max по всем парам «запрос × карточка»" % len(datas))
        res = svc.search_multi_bytes(datas)

    print("Стадии: " + " → ".join("%s %sms" % (s["stage"], s["ms"]) for s in res["stages"]))
    print("Сравнено с %d товарами (%d фото) за %sms" % (
        res["compared"]["products"], res["compared"]["rows"], res["compared"]["ms"]))
    print()
    print("ВЕРДИКТ: " + res["verdict_text"])
    if res["verdict"] == "not_found":
        print("Лучшее сходство: %s (ниже порога)" % _fmt_score(res["best_score"]))
    for it in res["items"]:
        print("- %s" % it["name"])
        extra = ""
        if res.get("multi"):
            extra = " | фото запроса №%d," % (it["query_i"] + 1)
        print("  артикул %s | сходство %s | совпало с фото №%s карточки%s" % (
            it["product_id"], _fmt_score(it["score"]), it["matched_photo_i"], extra))
        print("  %s" % it["wb_url"])
    return 0


def cmd_serve(args, cfg):
    from .web import run
    run(cfg, stub=args.stub)
    return 0


def cmd_build_db(args, cfg):
    """Дампы расширения → catalog.json + фото карточек (нормализация и скачивание,
    код в app/build_db.py, только stdlib). Значения без флага берутся из
    config.yaml (секция collect) — те же, что у кнопки «Собрать базу» в вебе."""
    from . import build_db
    coll = cfg.get("collect", {})
    argv = list(args.dumps) + ["--out", args.out, "--photos-dir", args.photos_dir]
    for flag, val in (
        ("--images-per-product", args.images_per_product or coll.get("images_per_product")),
        ("--probe-max", args.probe_max or coll.get("probe_max")),
        ("--workers", args.workers or coll.get("workers")),
    ):
        if val:
            argv += [flag, str(val)]
    return build_db.main(argv)


def cmd_evaluate(args, cfg):
    from . import evaluate
    svc = SearchService(cfg, stub=args.stub, data_dir=args.data_dir)
    svc.load_index()
    if svc.stale():
        print("ВНИМАНИЕ: индекс устарел — результаты eval для текущих параметров модели")
    eval_dir = args.eval_dir
    report = evaluate.run(svc, eval_dir, with_grid=not args.no_grid)
    if report and args.out:
        import json as _json
        with open(args.out, "w", encoding="utf-8") as f:
            _json.dump(report, f, ensure_ascii=False, indent=2)
        print("Отчёт: %s" % args.out)
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(prog="app", description="Поиск игрушки по фото в базе ASDAMA")
    ap.add_argument("--config", default=None, help="путь к config.yaml")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_index = sub.add_parser("index", help="построить индекс по data/catalog.json")
    p_index.add_argument("--data-dir", default=None, help="каталог данных (по умолчанию data/)")
    p_index.add_argument("--stub", action="store_true", help="детерминированная заглушка вместо нейросети (для тестов)")

    p_search = sub.add_parser("search", help="поиск по фото (можно нескольким: объединение улик)")
    p_search.add_argument("photo", nargs="+", help="путь(я) к фото запроса")
    p_search.add_argument("--data-dir", default=None, help="каталог данных (по умолчанию data/)")
    p_search.add_argument("--stub", action="store_true", help="stub-эмбеддер (должен совпадать с тем, чем строился индекс)")

    p_serve = sub.add_parser("serve", help="веб-интерфейс (FastAPI)")
    p_serve.add_argument("--stub", action="store_true", help="stub-эмбеддер")

    p_eval = sub.add_parser("evaluate", help="оценка качества и подбор порогов на живых фото")
    p_eval.add_argument("--eval-dir", default="eval/photos", help="каталог живых фото (<артикул>-<N>.jpg)")
    p_eval.add_argument("--data-dir", default=None, help="каталог данных (по умолчанию data/)")
    p_eval.add_argument("--no-grid", action="store_true", help="без перебора порогов")
    p_eval.add_argument("--out", default=None, help="сохранить JSON-отчёт (напр. eval/report.json)")
    p_eval.add_argument("--stub", action="store_true", help="stub-эмбеддер")

    p_build = sub.add_parser("build-db", help="нормализация дампов и скачивание фото: дампы → catalog.json + фото карточек")
    p_build.add_argument("dumps", nargs="*", help="JSON-дампы (по умолчанию data/raw/*.json)")
    p_build.add_argument("--out", default="data/catalog.json", help="выходной catalog.json")
    p_build.add_argument("--photos-dir", default="data/photos", help="каталог для фото")
    p_build.add_argument("--images-per-product", type=int, default=None, help="потолок фото на карточку (по умолчанию: config.yaml → collect)")
    p_build.add_argument("--probe-max", type=int, default=None, help="до какого i пробовать при отсутствии pics (по умолчанию: config.yaml → collect)")
    p_build.add_argument("--workers", type=int, default=None, help="параллельные скачивания (по умолчанию: config.yaml → collect)")

    args = ap.parse_args(argv)
    cfg = load_config(args.config)
    return {"index": cmd_index, "search": cmd_search, "serve": cmd_serve,
            "evaluate": cmd_evaluate, "build-db": cmd_build_db}[args.cmd](args, cfg)


if __name__ == "__main__":
    sys.exit(main())
