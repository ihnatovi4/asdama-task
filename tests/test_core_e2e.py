# -*- coding: utf-8 -*-
"""End-to-end тесты ядра со stub-эмбеддером (детерминированный, без нейросети):
построение индекса, инкрементальный кэш, поиск, три исхода, устаревание индекса.
"""
import io
import json
import os

import numpy as np
from PIL import Image

from app.config import load_config
from app.service import SearchService


def make_photo(color, w=60, h=80):
    buf = io.BytesIO()
    Image.new("RGB", (w, h), color).save(buf, format="PNG")
    return buf.getvalue()


def write_config(tmp_path, **decision):
    cfg = {
        "server": {"port": 8765},
        "decision": {"t_exact": 0.90, "t_match": 0.75, "margin": 0.02, "top_k": 3, **decision},
        "preprocess": {"input_size": 224, "rembg": False},
        "model": {"name": "stub"},
        "collect": {},
    }
    p = tmp_path / "config.yaml"
    import yaml
    p.write_text(yaml.safe_dump(cfg, allow_unicode=True), encoding="utf-8")
    return str(p)


def setup_catalog(tmp_path):
    """Мини-база: 2 товара по 2 фото (разные цвета). Возвращает data_dir и фото-байты."""
    import hashlib
    data = tmp_path / "data"
    photos = {}
    catalog_products = []
    for pid, color1, color2 in [(111, (200, 30, 30), (30, 30, 200)), (222, (30, 160, 60), (160, 160, 30))]:
        photos[pid] = []
        photo_entries = []
        for i, color in enumerate([color1, color2], start=1):
            b = make_photo(color)
            photos[pid].append(b)
            d = data / "photos" / str(pid)
            d.mkdir(parents=True, exist_ok=True)
            f = d / ("big_%d.png" % i)
            f.write_bytes(b)
            photo_entries.append({"i": i, "file": "photos/%d/big_%d.png" % (pid, i),
                                  "url": "cdn", "bytes": len(b), "sha256": hashlib.sha256(b).hexdigest()})
        catalog_products.append({
            "id": pid, "name": "Игрушка %d" % pid, "brand": "ASDAMA 3D",
            "wb_url": "https://www.wildberries.ru/catalog/%d/detail.aspx" % pid,
            "photos": photo_entries,
        })
    catalog = {"schema": "asdama-catalog", "version": 1, "builtAt": "2026-12-17T00:00:00",
               "sourceDumps": ["test"], "products": catalog_products}
    (data / "catalog.json").write_text(json.dumps(catalog, ensure_ascii=False), encoding="utf-8")
    cfg_path = write_config(tmp_path)
    return str(data), cfg_path, photos


def test_full_pipeline_exact_not_found_and_index(tmp_path):
    data_dir, cfg_path, photos = setup_catalog(tmp_path)
    cfg = load_config(cfg_path)
    svc = SearchService(cfg, stub=True, data_dir=data_dir)

    svc.build_index()
    assert svc.ready()
    assert svc.meta["num_products"] == 2
    assert svc.meta["num_photos"] == 4
    assert svc.meta["model"] == "stub"
    assert os.path.exists(os.path.join(data_dir, "index", "embeddings.npy"))

    # 1) запрос тем же байтом, что фото товара 222 → точное совпадение
    res = svc.search_bytes(photos[222][0])
    assert res["verdict"] == "exact"
    assert res["items"][0]["product_id"] == 222
    assert res["items"][0]["name"] == "Игрушка 222"  # название из каталога
    assert res["items"][0]["matched_photo_i"] == 1
    assert res["items"][0]["wb_url"].endswith("222/detail.aspx")
    assert res["prepared_query"].startswith("data:image/")
    assert any(s["stage"] == "сравнение" for s in res["stages"])

    # 2) постороннее фото → не найдено
    alien = make_photo((5, 5, 5))
    res2 = svc.search_bytes(alien)
    assert res2["verdict"] == "not_found"
    assert res2["items"] == []

    # 3) prepared-фото карточки выдаётся по запросу
    uri = svc.product_prepared_uri(222, 2)
    assert uri.startswith("data:image/")


def test_incremental_cache(tmp_path):
    data_dir, cfg_path, photos = setup_catalog(tmp_path)
    cfg = load_config(cfg_path)
    svc = SearchService(cfg, stub=True, data_dir=data_dir)
    svc.build_index()

    cache_dir = os.path.join(data_dir, "cache", "embeddings")
    cached = os.listdir(cache_dir)
    assert len(cached) == 4  # все фото закэшированы

    # добавляем третье фото товару 111
    b = make_photo((120, 60, 200))
    (tmp_path / "data" / "photos" / "111" / "big_3.png").write_bytes(b)
    cat = json.loads((tmp_path / "data" / "catalog.json").read_text(encoding="utf-8"))
    for p in cat["products"]:
        if p["id"] == 111:
            p["photos"].append({"i": 3, "file": "photos/111/big_3.png", "url": "cdn",
                                "bytes": len(b), "sha256": __import__("hashlib").sha256(b).hexdigest()})
    (tmp_path / "data" / "catalog.json").write_text(json.dumps(cat, ensure_ascii=False), encoding="utf-8")

    calls = []
    svc2 = SearchService(cfg, stub=True, data_dir=data_dir)
    svc2.build_index(progress=lambda d, t, l: calls.append((d, t)))
    assert len(os.listdir(cache_dir)) == 5  # +1 новый файл
    assert calls[-1] == (5, 5)
    assert svc2.meta["num_photos"] == 5

    # новое фото ищется сразу после инкрементальной сборки
    res = svc2.search_bytes(b)
    assert res["verdict"] == "exact" and res["items"][0]["product_id"] == 111


def test_stale_on_preprocess_change(tmp_path):
    data_dir, cfg_path, photos = setup_catalog(tmp_path)
    cfg = load_config(cfg_path)
    svc = SearchService(cfg, stub=True, data_dir=data_dir)
    svc.build_index()
    assert not svc.stale()

    # параметр предобработки изменился → индекс устарел
    svc.cfg = load_config(cfg_path)
    svc.cfg["preprocess"]["rembg"] = True
    assert svc.stale()

    # пороги decision на индекс не влияют
    svc.cfg = load_config(cfg_path)
    svc.cfg["decision"]["t_match"] = 0.5
    assert not svc.stale()


def test_template_excluded_from_index(tmp_path):
    """Одно и то же фото у ≥3 товаров (шаблон продавца) — не попадает в индекс."""
    data_dir, cfg_path, photos = setup_catalog(tmp_path)
    # шаблон: одинаковые байты у 3 товаров
    tpl = make_photo((250, 250, 0))
    cat = json.loads((tmp_path / "data" / "catalog.json").read_text(encoding="utf-8"))
    for pid in (111, 222):
        pass
    tpl_path = tmp_path / "data" / "photos" / "tpl.png"
    tpl_path.write_bytes(tpl)
    sha = __import__("hashlib").sha256(tpl).hexdigest()
    for p in cat["products"]:
        p["photos"].append({"i": 9, "file": "photos/tpl.png", "url": "cdn", "bytes": len(tpl), "sha256": sha})
    third = {"id": 333, "name": "Игрушка 333", "brand": "ASDAMA 3D", "wb_url": "x",
             "photos": [{"i": 1, "file": "photos/tpl.png", "url": "cdn", "bytes": len(tpl), "sha256": sha}]}
    cat["products"].append(third)
    (tmp_path / "data" / "catalog.json").write_text(json.dumps(cat, ensure_ascii=False), encoding="utf-8")

    cfg = load_config(cfg_path)
    svc = SearchService(cfg, stub=True, data_dir=data_dir)
    svc.build_index()
    # шаблонные фото исключены: у товаров 111/222 осталось по 2, у 333 — 0
    assert svc.meta["num_photos"] == 4
    assert len(svc.meta["garbage"]["excluded"]) == 3
    reasons = {x["reason"] for x in svc.meta["garbage"]["excluded"]}
    assert "template" in reasons
    # шаблон не даёт ложной находки (D16): запрос шаблона → не найдено
    res = svc.search_bytes(tpl)
    assert res["verdict"] == "not_found"


def test_suspicious_guard_demotes_exact(tmp_path):
    """«Подозрительное» фото (D16) не даёт exact ниже suspicious_floor → ambiguous."""
    data_dir, cfg_path, photos = setup_catalog(tmp_path)
    cfg = load_config(cfg_path)
    svc = SearchService(cfg, stub=True, data_dir=data_dir)
    svc.build_index()
    svc.load_index()

    # без пометки — точное совпадение
    res = svc.search_bytes(photos[111][0])
    assert res["verdict"] == "exact"

    # помечаем совпавшее фото «подозрительным» → exact понижается до ambiguous
    # (stub даёт ровно 1.0, поэтому floor поднимаем выше 1 — в реальности
    # защита срабатывает на скорах 0.85–0.96, см. шаблонный кейс на живой базе)
    svc.suspicious_keys = {(111, 1)}
    svc.cfg["decision"]["suspicious_floor"] = 1.01
    res2 = svc.search_bytes(photos[111][0])
    assert res2["verdict"] == "ambiguous"
    assert res2["items"], "карточки сохраняются в выдаче"

    # но при score ≥ suspicious_floor точное совпадение остаётся
    svc.cfg["decision"]["suspicious_floor"] = 0.96
    res3 = svc.search_bytes(photos[111][0])
    assert res3["verdict"] == "exact"


def test_search_multi_merges_evidence(tmp_path):
    """Несколько фото запроса: скор товара = max по всем парам «запрос × карточка»;
    вердикт решается один раз на объединённых скорах."""
    data_dir, cfg_path, photos = setup_catalog(tmp_path)
    cfg = load_config(cfg_path)
    svc = SearchService(cfg, stub=True, data_dir=data_dir)
    svc.build_index()
    svc.load_index()

    alien = make_photo((9, 9, 120))
    # набор: одно фото не совпадает ни с чем, второе — точное фото товара 222
    res = svc.search_multi_bytes([alien, photos[222][1]])
    assert res["verdict"] == "exact"
    assert res["items"][0]["product_id"] == 222
    assert res["items"][0]["query_i"] == 1  # совпало со вторым фото запроса
    assert len(res["prepared_query_all"]) == 2
    assert res["multi"]["num_queries"] == 2

    # все фото посторонние → честное not_found
    res2 = svc.search_multi_bytes([make_photo((1, 2, 3)), make_photo((4, 5, 6))])
    assert res2["verdict"] == "not_found"

    # пороги могут «спасти» только один слабый матч — объединение не должно
    # превращать не-совпадение в совпадение (max не суммирует)
    res3 = svc.search_multi_bytes([make_photo((7, 8, 9)), make_photo((10, 11, 12))])
    assert res3["verdict"] == "not_found"


def test_prototype_aggregation_mode(tmp_path):
    """Режим агрегации «prototype» (D31): вектор товара = среднее фото;
    переключается конфигом без переиндексации, поиск и вердикты работают."""
    data_dir, cfg_path, photos = setup_catalog(tmp_path)
    cfg = load_config(cfg_path)
    svc = SearchService(cfg, stub=True, data_dir=data_dir)
    svc.build_index()
    assert not svc.prototype_mode

    res = svc.search_bytes(photos[222][0])
    assert res["verdict"] == "exact" and res["aggregation"] == "max"

    # переключение на прототипы — только конфиг, переиндексация не нужна.
    # Стаб-фото одного товара ортогональны → косинус к их среднему ~0.71,
    # поэтому для проверки матча понижаем t_match (в реальности фото коррелируют)
    cfg["index"] = {"aggregation": "prototype"}
    cfg["decision"]["t_match"] = 0.60
    svc._build_prototypes()
    res2 = svc.search_bytes(photos[222][0])
    assert res2["aggregation"] == "prototype"
    assert res2["items"][0]["product_id"] == 222
    assert res2["items"][0]["matched_photo_i"] is None  # прототип: конкретное фото не выделяется
    # постороннее фото → не найдено (max-поведение улик не искажается)
    res3 = svc.search_bytes(make_photo((2, 3, 4)))
    assert res3["verdict"] == "not_found"


def test_llm_overlay_promotes_ambiguous_to_exact(tmp_path):
    """D37: LLM-арбитр переводит «несколько вариантов» в exact по выбранному
    кандидату; результат несёт llm-пометку. D44: невыбранные кандидаты остаются
    в llm_others (веб/CLI показывают их рядом с вердиктом)."""
    data_dir, cfg_path, photos = setup_catalog(tmp_path)
    cfg = load_config(cfg_path)
    cfg["llm"] = {"enabled": True, "stub": True, "stub_answer": "1", "stub_confidence": 100}
    # t_match: -2 — порог не режет кандидатов: проверяем D44, а не фильтр порога
    cfg["decision"] = {**cfg["decision"], "t_exact": 0.99, "t_match": -2}
    svc = SearchService(cfg, stub=True, data_dir=data_dir)
    svc.build_index()
    res = svc.search_bytes(make_photo((5, 6, 7)))  # чужой цвет → скоры низкие → ambiguous
    assert res["verdict"] == "exact"
    assert res["llm"]["applied"] == "candidate"
    assert len(res["items"]) == 1
    assert len(res["llm_others"]) == 1  # остальные кандидаты сохранены (в фикстуре 2 товара)
    assert all(o["product_id"] != res["items"][0]["product_id"] for o in res["llm_others"])


def test_llm_overlay_none_gives_not_found(tmp_path):
    data_dir, cfg_path, photos = setup_catalog(tmp_path)
    cfg = load_config(cfg_path)
    cfg["llm"] = {"enabled": True, "stub": True, "stub_answer": "none", "stub_confidence": 100}
    # t_match: -2 — порог не режет кандидатов: проверяем D44, а не фильтр порога
    cfg["decision"] = {**cfg["decision"], "t_exact": 0.99, "t_match": -2}
    svc = SearchService(cfg, stub=True, data_dir=data_dir)
    svc.build_index()
    res = svc.search_bytes(make_photo((5, 6, 7)))  # тот же ambiguous-кейс, что в promote-тесте
    assert res["verdict"] == "not_found"
    assert res["llm"]["applied"] == "none"
    assert res["items"] == []
    assert len(res["llm_others"]) == 2  # D44: отвергнутые кандидаты видны (2 товара)


def test_llm_overlay_low_confidence_falls_back(tmp_path):
    data_dir, cfg_path, photos = setup_catalog(tmp_path)
    cfg = load_config(cfg_path)
    cfg["llm"] = {"enabled": True, "stub": True, "stub_answer": "1",
                  "stub_confidence": 50, "min_confidence": 60}
    cfg["decision"] = {**cfg["decision"], "t_exact": 0.99, "t_match": 0.05}
    svc = SearchService(cfg, stub=True, data_dir=data_dir)
    svc.build_index()
    res = svc.search_bytes(make_photo((5, 6, 7)))
    assert res["verdict"] == "ambiguous"
    assert res["llm"]["applied"] == "low_confidence"


def test_llm_overlay_respects_guard(tmp_path):
    """D42: guard-понижение по фото вида «template» (похоже на исключённый
    шаблон) блокирует LLM — шаблон не должен дать exact даже с арбитром."""
    data_dir, cfg_path, photos = setup_catalog(tmp_path)
    cfg = load_config(cfg_path)
    cfg["llm"] = {"enabled": True, "stub": True, "stub_answer": "1", "stub_confidence": 100}
    cfg["decision"] = {**cfg["decision"], "suspicious_floor": 1.5}  # floor выше 1.0: любой exact понижается
    svc = SearchService(cfg, stub=True, data_dir=data_dir)
    svc.build_index()
    svc.suspicious_keys = {(222, 1)}  # фото №1 товара 222 — «подозрительное»
    svc.template_suspicious_keys = {(222, 1)}  # вид «template» → LLM запрещён
    res = svc.search_bytes(photos[222][0])  # exact 100% → guard понижает → LLM не вызывается
    assert res["verdict"] == "ambiguous"
    assert res["llm"] is None  # LLM не вызывался: guard (template) приоритетнее


def test_llm_overlay_allowed_for_twin_guard(tmp_path):
    """D42: guard-понижение по фото вида «twin» (похоже на фото ДРУГОГО товара)
    LLM-арбитра не блокирует — различение двойников его работа (замер 2026-12-18:
    все 6 guard-кейсов живого eval — twin, LLM верен 2/2, остальные — сбои провайдера)."""
    data_dir, cfg_path, photos = setup_catalog(tmp_path)
    cfg = load_config(cfg_path)
    cfg["llm"] = {"enabled": True, "stub": True, "stub_answer": "1", "stub_confidence": 100}
    cfg["decision"] = {**cfg["decision"], "suspicious_floor": 1.5}
    svc = SearchService(cfg, stub=True, data_dir=data_dir)
    svc.build_index()
    svc.suspicious_keys = {(222, 1)}        # guard понизит exact
    svc.template_suspicious_keys = set()    # но вид «twin» → арбитру можно
    res = svc.search_bytes(photos[222][0])
    assert res["verdict"] == "exact"        # LLM подтвердил кандидата 1
    assert res["llm"]["applied"] == "candidate"
    assert res["items"][0]["product_id"] == 222


def test_llm_disabled_leaves_verdicts_alone(tmp_path):
    data_dir, cfg_path, photos = setup_catalog(tmp_path)
    cfg = load_config(cfg_path)  # llm-секции нет
    svc = SearchService(cfg, stub=True, data_dir=data_dir)
    svc.build_index()
    res = svc.search_bytes(photos[222][0])
    assert res["verdict"] == "exact"
    assert res["llm"] is None
