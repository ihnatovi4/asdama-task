# -*- coding: utf-8 -*-
"""Тесты build_db.py: распаковка дампов, нормализация, адреса фото, скачивание.

Сетевые функции проверяются на monkeypatch-заглушке — реальных запросов нет.
"""
import json
import os
import sys
import unittest.mock as mock

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts"))
import build_db  # noqa: E402


# ---------------------------------------------------------------- дампы

def test_extract_full_dump():
    dump = {
        "schema": "asdama-wb-dump", "version": 1,
        "pageUrl": "https://www.wildberries.ru/catalog/.../asdama",
        "products": [
            {"id": 1215798991, "name": "Doors дорс", "brand": "ASDAMA 3D", "pics": 5,
             "raw": {"id": 1215798991, "name": "Doors дорс", "brand": "ASDAMA 3D", "pics": 5}},
            {"id": "bad", "name": "x", "raw": {}},
        ],
    }
    items = build_db.extract_products_from_dump(dump)
    assert len(items) == 1
    assert items[0]["id"] == 1215798991
    assert items[0]["raw"]["pics"] == 5
    assert items[0]["src"].endswith("asdama")


def test_extract_bare_list_and_catalog_shape():
    arr = [{"id": 5, "name": "a"}, {"nmID": 7, "name": "b"}, {"name": "no id"}]
    items = build_db.extract_products_from_dump(arr)
    assert {it["id"] for it in items} == {5, 7}
    cat = {"products": [{"id": 9, "name": "c"}]}
    items = build_db.extract_products_from_dump(cat)
    assert [it["id"] for it in items] == [9]
    assert build_db.extract_products_from_dump("garbage") == []


def test_extract_search_api_shape():
    """Реальный формат WB-поиска: товары в корне products или в data.products."""
    root = {"products": [{"id": 1215798991, "name": "x", "brand": "ASDAMA 3D", "pics": 5}]}
    assert [it["id"] for it in build_db.extract_products_from_dump(root)] == [1215798991]
    nested = {"data": {"products": [{"id": 2273134916, "name": "y"}], "filters": []}}
    assert [it["id"] for it in build_db.extract_products_from_dump(nested)] == [2273134916]


def test_load_dumps_har(tmp_path):
    """HAR-дамп (Save all as HAR из DevTools) — полноценный канал сбора."""
    product = {"id": 333, "name": "Товар из har", "brand": "ASDAMA 3D", "pics": 2}
    har = {"log": {"entries": [
        {"request": {"url": "https://www.wildberries.ru/page"}, "response": {"content": {"mimeType": "text/html", "text": "<html>"}}},
        {"request": {"url": "https://www.wildberries.ru/__internal/u-search/v18/search?query=асдама"},
         "response": {"content": {"mimeType": "text/plain", "text": json.dumps({"products": [product]})}}},
        {"request": {"url": "https://www.wildberries.ru/__internal/u-search/v18/search?page=2"},
         "response": {"content": {"mimeType": "application/json", "text": json.dumps({"data": {"products": [{"id": 444, "name": "Второй"}]}})}}},
        {"request": {"url": "https://static-basket-01.wbbasket.ru/x.js"}, "response": {"content": {"text": "not json {"}}},
    ]}}
    har_path = tmp_path / "dump.har"
    har_path.write_text(json.dumps(har), encoding="utf-8")
    products, files = build_db.load_dumps([str(har_path)])
    assert files == ["dump.har"]
    assert set(products) == {333, 444}
    assert products[333]["raw"]["brand"] == "ASDAMA 3D"
    assert "__internal" in products[333]["src"]  # источник — URL запроса


def test_normalize_drops_nameless():
    products = {
        1: {"id": 1, "raw": {"id": 1, "name": "Игрушка Doors", "brand": "ASDAMA 3D", "pics": 3}},
        2: {"id": 2, "raw": {"id": 2, "name": ""}},
        3: {"id": 3, "raw": {"id": 3}},
    }
    out, skipped = build_db.normalize_products(products)
    assert len(out) == 1 and skipped == 2
    p = out[0]
    assert p["name"] == "Игрушка Doors"
    assert p["brand"] == "ASDAMA 3D"
    assert p["wb_url"] == "https://www.wildberries.ru/catalog/1/detail.aspx"
    assert p["pics"] == 3
    # название не изменилось — требование ТЗ (только из каталога)
    assert p["name"] == p["name"].strip()


def test_normalize_strips_and_sorts():
    products = {
        30: {"id": 30, "raw": {"id": 30, "name": "  Пробелы  ", "brand": "ASDAMA 3D"}},
        10: {"id": 10, "raw": {"id": 10, "name": "X", "pics": 3}},
    }
    out, _ = build_db.normalize_products(products)
    assert [p["id"] for p in out] == [10, 30]
    assert out[1]["name"] == "Пробелы"  # пробелы сняты, название из каталога как есть
    assert out[0]["name"] == "X"


# ---------------------------------------------------------------- адреса фото

def test_photo_urls_formula():
    urls = build_db.photo_urls(1215798991, 2)
    assert len(urls) == 2
    # проверенная живая ссылка (см. context/environment.md)
    assert urls[0] == ("https://mns-basket-cdn-02.geobasket.net/vol12157/part1215798/"
                       "1215798991/images/big/1.webp?picsUpdate=0")
    urls2 = build_db.photo_urls(2273134916, 1)
    assert "/vol22731/part2273134/" in urls2[0]


# ---------------------------------------------------------------- заглушка CDN

def _vp8_bytes(w, h):
    """Минимальный заголовок WebP/VP8, который читает webp_dimensions."""
    d = bytearray(32)
    d[0:4] = b"RIFF"
    d[8:12] = b"WEBP"
    d[12:16] = b"VP8 "
    d[23:26] = b"\x9d\x01\x2a"
    d[26] = w & 0xFF
    d[27] = (w >> 8) & 0x3F
    d[28] = h & 0xFF
    d[29] = (h >> 8) & 0x3F
    return bytes(d)


def test_webp_dimensions_and_placeholder():
    assert build_db.webp_dimensions(_vp8_bytes(900, 1200)) == (900, 1200)
    assert build_db.webp_dimensions(b"garbage") is None
    # реальные фото big — крупные, заглушки CDN — мелкие (замечены 600x510 и 360x480)
    assert not build_db.is_placeholder(_vp8_bytes(900, 1200))
    assert build_db.is_placeholder(_vp8_bytes(600, 510))
    assert build_db.is_placeholder(_vp8_bytes(360, 480))
    assert not build_db.is_placeholder(b"garbage")  # нераспознанное не бракуем


def test_download_photos_placeholder_is_missing(tmp_path, monkeypatch):
    """CDN-заглушка (HTTP 200, мелкая картинка) = «фото нет»: пробинг останавливается.

    Мокаем fetch_bytes (слой ниже download_one), чтобы проверка заглушки работала.
    """
    monkeypatch.setattr(build_db, "fetch_bytes", lambda url, timeout=20: _vp8_bytes(600, 510))
    p = {"id": 444, "pics": None}
    photos = build_db.download_product_photos(p, str(tmp_path), images_per_product=6, probe_max=8)
    assert photos == []


# ---------------------------------------------------------------- скачивание

def _fake_download_one(pid, i):
    """Товары: 111 — 3 фото; 222 — фото нет вовсе; 333 — 1 фото."""
    if pid == 111 and i <= 3:
        return f"url_{pid}_{i}", (f"photo-{pid}-{i}").encode()
    if pid == 222:
        return None
    if pid == 333 and i == 1:
        return f"url_{pid}_1", b"photo-333-1"
    return None


def _patch_download(monkeypatch):
    monkeypatch.setattr(build_db, "download_one", _fake_download_one)


def test_download_photos_counts_from_pics(tmp_path, monkeypatch):
    _patch_download(monkeypatch)
    p = {"id": 111, "pics": 2}
    photos = build_db.download_product_photos(p, str(tmp_path), images_per_product=6, probe_max=8)
    assert [ph["i"] for ph in photos] == [1, 2]  # pics ограничивает раньше потолка
    assert photos[0]["file"].endswith("111/big_1.webp")
    assert photos[0]["bytes"] == len(b"photo-111-1")
    assert len(photos[0]["sha256"]) == 64
    assert os.path.exists(tmp_path / "111" / "big_2.webp")


def test_download_photos_probe_when_no_pics(tmp_path, monkeypatch):
    _patch_download(monkeypatch)
    p = {"id": 111, "pics": None}
    photos = build_db.download_product_photos(p, str(tmp_path), images_per_product=6, probe_max=8)
    assert [ph["i"] for ph in photos] == [1, 2, 3]  # пробинг до первого отсутствия
    # потолок images_per_product: у товара 3 фото, лимит 2 → берём 2 (своя папка — не пересекаться с кэшем выше)
    p2 = {"id": 111, "pics": 10}
    photos2 = build_db.download_product_photos(p2, str(tmp_path / "b"), images_per_product=2, probe_max=8)
    assert [ph["i"] for ph in photos2] == [1, 2]


def test_download_photos_no_photos(tmp_path, monkeypatch):
    _patch_download(monkeypatch)
    p = {"id": 222, "pics": None}
    photos = build_db.download_product_photos(p, str(tmp_path), images_per_product=6, probe_max=8)
    assert photos == []


def test_download_photos_incremental(tmp_path, monkeypatch):
    _patch_download(monkeypatch)
    p = {"id": 111, "pics": 2}
    build_db.download_product_photos(p, str(tmp_path), 6, 8)
    # второй проход: существующие файлы не перекачиваются (fetch не вызывается на них)
    with mock.patch.object(build_db, "download_one", side_effect=AssertionError("network call")):
        photos = build_db.download_product_photos(p, str(tmp_path), 6, 8)
    assert [ph["i"] for ph in photos] == [1, 2]


def test_catalog_write_end_to_end(tmp_path, monkeypatch):
    """Полный main() без сети: два товара, проверка catalog.json."""
    monkeypatch.setattr(build_db, "download_one", _fake_download_one)
    dumps_dir = tmp_path / "raw"
    dumps_dir.mkdir()
    (dumps_dir / "dump.json").write_text(json.dumps({
        "schema": "asdama-wb-dump", "version": 1, "pageUrl": "x", "count": 2,
        "products": [
            {"id": 111, "name": "Товар один", "brand": "ASDAMA 3D", "pics": 3, "raw": {"id": 111, "name": "Товар один", "brand": "ASDAMA 3D", "pics": 3}},
            {"id": 222, "name": "Товар два", "brand": "ASDAMA 3D", "raw": {"id": 222, "name": "Товар два", "brand": "ASDAMA 3D"}},
        ],
    }), encoding="utf-8")
    out = tmp_path / "catalog.json"
    rc = build_db.main([str(dumps_dir / "dump.json"), "--out", str(out), "--photos-dir", str(tmp_path / "photos")])
    assert rc == 0
    cat = json.loads(out.read_text(encoding="utf-8"))
    assert cat["schema"] == "asdama-catalog"
    assert [p["id"] for p in cat["products"]] == [111, 222]
    p111 = cat["products"][0]
    assert len(p111["photos"]) == 3
    assert p111["photos"][0]["file"] == os.path.join("photos", "111", "big_1.webp")
    p222 = cat["products"][1]
    assert p222["photos"] == []  # фото нет, но товар в базе (проверим отчёт)


def test_normalize_drops_menu_nodes():
    """Узлы меню каталога (числовой id + name, но не товар) бракуются."""
    products = {
        481: {"id": 481, "raw": {"id": 481, "name": "Игрушки", "url": "x", "childrenOnly": False, "nodes": []}},
        1215798991: {"id": 1215798991, "raw": {"id": 1215798991, "name": "Игрушка", "brand": "ASDAMA 3D", "pics": 5}},
        999: {"id": 999, "raw": {"id": 999, "name": "Без признаков товара"}},
    }
    out, skipped = build_db.normalize_products(products)
    assert [p["id"] for p in out] == [1215798991]
    assert skipped == 2
