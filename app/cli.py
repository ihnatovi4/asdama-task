"""CLI по ТЗ — единая точка входа: python -m app index|search|serve|stop|evaluate|build-db.
CLI и веб показывают одно и то же решение (D4): вердикт, уверенность, карточки;
тайминги стадий — только в вебе (D50: из CLI убраны по просьбе пользователя).
"""
import argparse
import os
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
    others = res.get("llm_others") or []
    if others and res.get("llm"):
        print("Остальные кандидаты, отклонённые проверкой LLM:")
        for it in others:
            print("- %s" % it["name"])
            print("  артикул %s | сходство %s" % (it["product_id"], _fmt_score(it["score"])))
            print("  %s" % it["wb_url"])
    return 0


def cmd_serve(args, cfg):
    from . import web
    running = web.find_instances(exclude_pid=os.getpid())
    if running:
        # второй экземпляр не запускаем — показываем адрес уже работающего (D52)
        print("Веб-интерфейс уже запущен — новый экземпляр не стартует:")
        for pid, port in running:
            print("  http://127.0.0.1:%s/  (PID %d)" % (port if port else "?", pid))
        print("Остановить: python -m app stop")
        return 0
    from .web import run
    run(cfg, stub=args.stub)
    return 0


def cmd_stop(args, cfg):
    from .web import stop_instances
    stopped = stop_instances()
    if not stopped:
        print("Запущенных экземпляров веб-интерфейса нет")
        return 0
    parts = ["PID %d%s" % (pid, ", порт %d" % port if port else "")
             for pid, port in stopped]
    print("Остановлено: %d (%s)" % (len(stopped), "; ".join(parts)))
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


def cmd_ingest_eval(args, cfg):
    """Манифест eval-набора (файл из расширения, D40) → скачивание фото в
    eval/photos/<артикул>-<N>. Фото «не из базы»: в базу и индекс не попадают."""
    import json as _json

    from . import eval_ingest
    try:
        with open(args.manifest, "r", encoding="utf-8") as f:
            payload = _json.load(f)
    except Exception as e:
        print("Не удалось прочитать манифест: %s" % e)
        return 1
    try:
        summary = eval_ingest.ingest_manifest(payload, eval_dir=args.eval_dir)
    except ValueError as e:
        print("Манифест отклонён: %s" % e)
        return 1
    print("Сохранено: %d · дублей: %d · ошибок: %d" % (
        summary["saved"], summary["duplicates"], len(summary["errors"])))
    for e in summary["errors"]:
        print("  ошибка: %s — %s" % (e["url"], e["error"]))
    print("Фото в eval/photos — проверьте и при необходимости переименуйте "
          "(формат <артикул>-<N>, артикул = ground truth).")
    return 0


def cmd_llm(args, cfg):
    """Настройка LLM-арбитра (D38) из CLI: статус / параметры / ключ."""
    from .config import DEFAULT_CONFIG_PATH
    from .llm import LlmArbiter, mask_key, save_managed_key
    import yaml as _yaml

    llm_cfg = cfg.get("llm") or {}

    if args.llm_cmd == "status":
        arb = LlmArbiter(llm_cfg)
        print("LLM-арбитр: %s" % ("включён" if llm_cfg.get("enabled") else "выключен"))
        print("  модель: %s" % (llm_cfg.get("model") or "—"))
        print("  api_url: %s" % (llm_cfg.get("api_url") or "—"))
        print("  min_confidence: %s | timeout_s: %s" % (
            llm_cfg.get("min_confidence", 60), llm_cfg.get("timeout_s", 60)))
        print("  ключ: %s" % (mask_key(arb.api_key) or "не задан (env %s, файл llm.key или llm.api_key_file)" %
                               (llm_cfg.get("api_key_env") or "ASDAMA_LLM_API_KEY")))
        print("  готов к работе: %s" % ("да" if arb.available() else "нет"))
        return 0

    if args.llm_cmd == "set":
        path = args.config or DEFAULT_CONFIG_PATH
        with open(path, "r", encoding="utf-8") as f:
            raw = _yaml.safe_load(f) or {}
        sec = raw.setdefault("llm", {})
        updates = []
        for flag, key in (("model", "model"), ("api_url", "api_url"),
                          ("key_file", "api_key_file"), ("thinking", "thinking")):
            val = getattr(args, flag)
            if val is not None:
                sec[key] = val
                updates.append("%s=%s" % (key, val))
        if args.min_confidence is not None:
            sec["min_confidence"] = args.min_confidence
            updates.append("min_confidence=%d" % args.min_confidence)
        if args.timeout is not None:
            sec["timeout_s"] = args.timeout
            updates.append("timeout_s=%d" % args.timeout)
        if args.enable is not None:
            sec["enabled"] = args.enable
            updates.append("enabled=%s" % args.enable)
        if not updates:
            print("ничего не передано — см. python -m app llm set --help")
            return 1
        with open(path, "w", encoding="utf-8") as f:
            _yaml.safe_dump(raw, f, allow_unicode=True, sort_keys=False)
        print("сохранено в %s: %s" % (path, ", ".join(updates)))
        return 0

    # set-key: из аргумента или скрытого ввода (не светить в истории шелла)
    import getpass
    key = args.key or getpass.getpass("ключ API (ввод скрыт): ")
    key = key.strip()
    if not key:
        print("пустой ключ — не сохранён")
        return 1
    save_managed_key(key)
    from .llm import managed_key_path
    print("ключ сохранён: %s (%s, в git не попадает)" % (
        managed_key_path(), mask_key(key)))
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

    p_serve = sub.add_parser("serve", help="веб-интерфейс (FastAPI); если уже запущен — покажет его адрес")
    p_serve.add_argument("--stub", action="store_true", help="stub-эмбеддер")

    sub.add_parser("stop", help="остановить все запущенные экземпляры веб-интерфейса")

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

    p_llm = sub.add_parser("llm", help="настройка LLM-арбитра: статус, параметры, ключ")
    llm_sub = p_llm.add_subparsers(dest="llm_cmd", required=True)
    llm_sub.add_parser("status", help="показать настройки и маску ключа")
    p_llm_set = llm_sub.add_parser("set", help="изменить параметры (config.yaml)")
    p_llm_set.add_argument("--model", default=None, help="модель провайдера (напр. nvidia/nemotron-3.5-super-vl:free)")
    p_llm_set.add_argument("--api-url", default=None, help="URL чата OpenAI-совместимого API")
    p_llm_set.add_argument("--min-confidence", type=int, default=None, help="порог уверенности для принятия ответа")
    p_llm_set.add_argument("--timeout", type=int, default=None, help="таймаут запроса, с")
    p_llm_set.add_argument("--key-file", default=None, help="путь к файлу ключа относительно корня (llm.api_key_file)")
    p_llm_set.add_argument("--thinking", default=None, choices=["default", "low", "off"],
                           help="уровень рассуждений thinking-модели (Anthropic-адреса, D45)")
    p_llm_set.add_argument("--enable", dest="enable", action="store_true", default=None, help="включить арбитр")
    p_llm_set.add_argument("--disable", dest="enable", action="store_false", help="выключить арбитр")
    p_llm_key = llm_sub.add_parser("set-key", help="сохранить ключ API в llm.key (вне git)")
    p_llm_key.add_argument("--key", default=None, help="ключ (иначе скрытый ввод)")

    p_ingest_eval = sub.add_parser(
        "ingest-eval",
        help="манифест eval-набора из расширения → скачать фото в eval/photos (D40)")
    p_ingest_eval.add_argument("manifest", help="JSON-манифест (файл из popup: «Экспорт в файл»)")
    p_ingest_eval.add_argument("--eval-dir", default="eval/photos",
                               help="каталог живых фото (<артикул>-<N>.jpg)")

    args = ap.parse_args(argv)
    cfg = load_config(args.config)
    return {"index": cmd_index, "search": cmd_search, "serve": cmd_serve,
            "stop": cmd_stop, "evaluate": cmd_evaluate, "build-db": cmd_build_db,
            "llm": cmd_llm, "ingest-eval": cmd_ingest_eval}[args.cmd](args, cfg)


if __name__ == "__main__":
    sys.exit(main())
