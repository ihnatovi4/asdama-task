# -*- coding: utf-8 -*-
"""Тесты этапа 5: SSE-стрим стадий, настройки на лету (+сохранение),
фоновая индексация со статусом и отчётом фильтра мусора."""
import json
import time

from fastapi.testclient import TestClient

from app.config import DEFAULT_CONFIG_PATH
from app.service import SearchService
from app.web import create_app

from test_core_e2e import setup_catalog


def build_client(tmp_path, config_path=None):
    data_dir, cfg_path, photos = setup_catalog(tmp_path)
    cfg = __import__("app.config", fromlist=["load_config"]).load_config(cfg_path)
    svc = SearchService(cfg, stub=True, data_dir=data_dir)
    svc.build_index()
    client = TestClient(create_app(cfg, svc, config_path=config_path or str(tmp_path / "config.saved.yaml")))
    return client, svc, photos, cfg_path


def _parse_sse(body):
    events = []
    for line in body.split("\n\n"):
        if line.startswith("data: "):
            events.append(json.loads(line[6:]))
    return events


def test_search_stream_events(tmp_path):
    client, svc, photos, _ = build_client(tmp_path)
    r = client.post("/api/search-stream", files={"file": ("q.png", photos[222][0], "image/png")})
    assert r.status_code == 200
    assert "text/event-stream" in r.headers["content-type"]
    events = _parse_sse(r.text)
    stages = [e["stage"] for e in events if e["type"] == "stage"]
    assert stages == ["приём", "предобработка", "эмбеддинг", "сравнение", "решение"]
    assert all("ms" in e for e in events if e["type"] == "stage")
    results = [e for e in events if e["type"] == "result"]
    assert len(results) == 1
    res = results[0]["result"]
    assert res["verdict"] == "exact"
    assert res["items"][0]["product_id"] == 222
    assert res["items"][0]["prepared_card_uri"].startswith("data:image/")
    assert events[-1]["type"] == "done"
    # стадии в финальном результате совпадают со стримом (CLI-паритет, D4)
    assert [s["stage"] for s in res["stages"]] == stages


def test_search_stream_503_without_index(tmp_path):
    data_dir, cfg_path, photos = setup_catalog(tmp_path)
    cfg = __import__("app.config", fromlist=["load_config"]).load_config(cfg_path)
    svc = SearchService(cfg, stub=True, data_dir=data_dir)
    client = TestClient(create_app(cfg, svc))
    r = client.post("/api/search-stream", files={"file": ("q.png", photos[111][0], "image/png")})
    assert r.status_code == 503


def test_config_apply_and_save(tmp_path):
    cfg_file = tmp_path / "config.saved.yaml"
    client, svc, photos, cfg_path = build_client(tmp_path, config_path=str(cfg_file))

    # применяем пороги на лету — индекс не трогаем
    r = client.post("/api/config", json={"decision": {"t_exact": 0.5, "top_k": 2}})
    assert r.status_code == 200
    assert r.json()["stale"] is False  # пороги не устаревают индекс
    assert svc.cfg["decision"]["t_exact"] == 0.5
    assert svc.cfg["decision"]["top_k"] == 2

    # сохранили по умолчанию → файл записан, секции на месте, server не тронут
    r2 = client.post("/api/config/save")
    assert r2.json()["ok"]
    import yaml
    data = yaml.safe_load(cfg_file.read_text(encoding="utf-8"))
    assert data["decision"]["t_exact"] == 0.5
    assert data["decision"]["top_k"] == 2
    assert "server" not in data or data["server"] == {}

    # невалидное значение → 400
    assert client.post("/api/config", json={"decision": {"t_exact": "abc"}}).status_code == 400
    assert client.post("/api/config", json={"decision": {"top_k": 10}}).json()["changed"] == ["decision.top_k"]  # обрезано до 3


def test_index_job_status_and_report(tmp_path):
    client, svc, photos, _ = build_client(tmp_path)
    r = client.post("/api/index/start")
    assert r.json()["ok"]
    # ждём завершения фоновой задачи (stub — быстро)
    for _ in range(100):
        st = client.get("/api/index/status").json()
        if not st["running"]:
            break
        time.sleep(0.05)
    assert st["running"] is False
    assert st["error"] is None
    assert st["done"] == st["total"] == 4
    assert st["stats"]["indexed"] and st["stats"]["num_photos"] == 4
    assert st["report"]["excluded"] == [] and st["report"]["suspicious"] == []
    # повторный старт во время работы не возможен; после завершения — возможен
    r2 = client.post("/api/index/start")
    assert r2.json()["ok"]


def test_config_rejects_bad_preprocess_size(tmp_path):
    client, svc, photos, _ = build_client(tmp_path)
    r = client.post("/api/config", json={"preprocess": {"input_size": 8}})
    assert r.status_code == 200
    assert svc.cfg["preprocess"]["input_size"] == 64  # обрезано до минимума
    assert svc.stale()  # предобработка изменилась → индекс устарел
