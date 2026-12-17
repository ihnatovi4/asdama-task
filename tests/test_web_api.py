# -*- coding: utf-8 -*-
"""Тесты API через TestClient со stub-эмбеддером (AGENTS.md «Качество»):
/stats, поиск (все три исхода), /ingest для расширения, ошибки, страница.
"""
import io
import json
import time

from fastapi.testclient import TestClient

from app.config import load_config
from app.service import SearchService
from app.web import create_app

from test_core_e2e import setup_catalog


def build_client(tmp_path):
    data_dir, cfg_path, photos = setup_catalog(tmp_path)
    cfg = load_config(cfg_path)
    svc = SearchService(cfg, stub=True, data_dir=data_dir)
    svc.build_index()
    return TestClient(create_app(cfg, svc)), svc, photos, data_dir


def test_stats_and_page(tmp_path):
    client, svc, photos, data_dir = build_client(tmp_path)
    s = client.get("/api/stats").json()
    assert s["indexed"] and s["num_products"] == 2 and s["num_photos"] == 4
    assert s["model"] == "stub"
    assert not s["stale"]
    page = client.get("/")
    assert page.status_code == 200
    assert "поиск" in page.text


def test_search_exact_and_not_found(tmp_path):
    client, svc, photos, data_dir = build_client(tmp_path)
    # точное совпадение: тот же байт, что у фото товара 222
    r = client.post("/api/search", files={"file": ("q.png", photos[222][0], "image/png")})
    assert r.status_code == 200
    res = r.json()
    assert res["verdict"] == "exact"
    item = res["items"][0]
    assert item["product_id"] == 222
    assert item["name"] == "Игрушка 222"  # название из каталога
    assert item["prepared_card_uri"].startswith("data:image/")
    assert item["photo_url"].startswith("/photos/222/")
    # оригинальное фото отдаётся статикой
    assert client.get(item["photo_url"]).status_code == 200

    # не найдено: постороннее фото
    alien = io.BytesIO()
    from PIL import Image
    Image.new("RGB", (64, 64), (9, 9, 9)).save(alien, "PNG")
    r2 = client.post("/api/search", files={"file": ("alien.png", alien.getvalue(), "image/png")})
    assert r2.json()["verdict"] == "not_found"


def test_search_ambiguous_via_thresholds(tmp_path):
    # поднимем t_exact так, чтобы совпадение стало «несколькими вариантами»
    data_dir, cfg_path, photos = setup_catalog(tmp_path)
    cfg = load_config(cfg_path)
    cfg["decision"]["t_exact"] = 1.001  # недостижимо (косинус ≤ 1) → всё с score ≥ t_match будет ambiguous
    svc = SearchService(cfg, stub=True, data_dir=data_dir)
    svc.build_index()
    client = TestClient(create_app(cfg, svc))
    res = client.post("/api/search", files={"file": ("q.png", photos[111][0], "image/png")}).json()
    assert res["verdict"] == "ambiguous"
    assert 1 <= len(res["items"]) <= 3


def test_search_without_index_503(tmp_path):
    data_dir, cfg_path, photos = setup_catalog(tmp_path)
    cfg = load_config(cfg_path)
    svc = SearchService(cfg, stub=True, data_dir=data_dir)  # индекс не строили
    client = TestClient(create_app(cfg, svc))
    r = client.post("/api/search", files={"file": ("q.png", photos[111][0], "image/png")})
    assert r.status_code == 503
    assert "Индекс" in r.json()["detail"]


def test_ingest_from_extension(tmp_path):
    client, svc, photos, data_dir = build_client(tmp_path)
    dump = {
        "schema": "asdama-wb-dump", "version": 1, "exportedAt": "2026-12-17T20:00:00Z",
        "source": "extension", "pageUrl": "https://www.wildberries.ru/catalog/.../asdama",
        "filterMode": "asdama", "count": 2,
        "products": [
            {"id": 1215798991, "name": "Doors дорс", "brand": "ASDAMA 3D", "pics": 5,
             "raw": {"id": 1215798991, "name": "Doors дорс"}},
            {"id": 2273134916, "name": "Сиреноголовый", "brand": "ASDAMA 3D",
             "raw": {"id": 2273134916, "name": "Сиреноголовый"}},
        ],
    }
    r = client.post("/ingest", json=dump)
    assert r.status_code == 200
    body = r.json()
    assert body["ok"] and body["saved"] == 2
    raw_file = data_dir + "/raw/" + body["file"]
    saved = json.loads(open(raw_file, encoding="utf-8").read())
    assert saved["schema"] == "asdama-wb-dump"
    assert {p["id"] for p in saved["products"]} == {1215798991, 2273134916}


def test_ingest_rejects_bad_payload(tmp_path):
    client, svc, photos, data_dir = build_client(tmp_path)
    assert client.post("/ingest", json={"schema": "unknown"}).status_code == 400
    assert client.post("/ingest", json={"schema": "asdama-wb-dump", "products": []}).status_code == 400
    assert client.post("/ingest", content=b"not json", headers={"Content-Type": "application/json"}).status_code == 400
