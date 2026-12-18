# -*- coding: utf-8 -*-
"""Тесты этапа 5: SSE-стрим стадий, настройки на лету (+сохранение),
фоновая индексация со статусом и отчётом фильтра мусора."""
import io
import json
import time

from fastapi.testclient import TestClient

from app.config import DEFAULT_CONFIG_PATH, load_config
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


def test_llm_thinking_applied_and_saved(tmp_path):
    """D45: «Рассуждения» применяются сразу и попадают в config.yaml
    (регрессия: поле из блока LLM молча отбрасывалось и не сохранялось)."""
    cfg_file = tmp_path / "config.saved.yaml"
    client, svc, photos, cfg_path = build_client(tmp_path, config_path=str(cfg_file))

    r = client.post("/api/config", json={"llm": {"thinking": "off"}})
    assert r.status_code == 200
    assert "llm.thinking" in r.json()["changed"]
    assert svc.cfg["llm"]["thinking"] == "off"

    client.post("/api/config/save")
    import yaml
    data = yaml.safe_load(cfg_file.read_text(encoding="utf-8"))
    assert data["llm"]["thinking"] == "off"

    # недопустимый уровень → 400
    assert client.post("/api/config", json={"llm": {"thinking": "max"}}).status_code == 400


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


def test_base_job_and_auto_reindex(tmp_path):
    """Сбор базы из веба: subprocess build_db (стаб) → каталог обновлён →
    автозапуск переиндексации → статус и лог."""
    import sys
    data_dir, cfg_path, photos = setup_catalog(tmp_path)
    cfg = load_config(cfg_path)
    svc = SearchService(cfg, stub=True, data_dir=data_dir)
    svc.build_index()
    client = TestClient(create_app(cfg, svc, base_cmd=[sys.executable, str(tmp_path / "stub.py")]))

    # стаб: «собирает базу» — пишет новый catalog.json (те же фото, новое имя товара)
    # и печатает прогресс-строки, которые парсит веб-джоба
    (tmp_path / "stub.py").write_text(
        "import json, sys\n"
        "cat = json.load(open(r'" + str(tmp_path / "data" / "catalog.json") + "'))\n"
        "cat['products'][0]['name'] = 'Обновлённое название из нового дампа'\n"
        "json.dump(cat, open(r'" + str(tmp_path / "data" / "catalog.json") + "', 'w'), ensure_ascii=False)\n"
        "print('фото: 2/2 товаров')\n"
        "print('Готово: 2 товаров')\n",
        encoding="utf-8")

    r = client.post("/api/base/start")
    assert r.json()["ok"]
    for _ in range(100):
        b = client.get("/api/base/status").json()
        if not b["running"]:
            break
        time.sleep(0.05)
    assert b["error"] is None
    assert b["index_started"] is True
    assert any("Готово" in line for line in b["log"])

    # автопереиндексация подхватила обновлённый каталог
    for _ in range(100):
        st = client.get("/api/index/status").json()
        if not st["running"]:
            break
        time.sleep(0.05)
    assert st["running"] is False and st["error"] is None
    assert st["stats"]["indexed"]

    # поиск отдаёт обновлённое название из «нового дампа»
    res = client.post("/api/search", files={"file": ("q.png", photos[111][0], "image/png")}).json()
    assert res["items"][0]["name"] == "Обновлённое название из нового дампа"

    # повторный запуск во время простоя возможен
    assert client.post("/api/base/start").json()["ok"]


def test_base_job_reports_failure(tmp_path):
    import sys
    data_dir, cfg_path, photos = setup_catalog(tmp_path)
    cfg = load_config(cfg_path)
    svc = SearchService(cfg, stub=True, data_dir=data_dir)
    client = TestClient(create_app(cfg, svc, base_cmd=[sys.executable, "-c", "print('boom'); raise SystemExit(2)"]))
    client.post("/api/base/start")
    for _ in range(100):
        b = client.get("/api/base/status").json()
        if not b["running"]:
            break
        time.sleep(0.05)
    assert b["error"] and "2" in b["error"]
    assert b["index_started"] is False  # упавшая сборка не запускает переиндексацию


def test_products_endpoint_filter(tmp_path):
    """Вкладка «Товары»: список + фильтр по названию И артикулу одним инпутом."""
    client, svc, photos, _ = build_client(tmp_path)
    # все товары
    r = client.get("/api/products").json()
    assert r["total_all"] == 2 and r["total"] == 2
    names = {p["name"] for p in r["products"]}
    assert names == {"Игрушка 111", "Игрушка 222"}
    assert r["products"][0]["thumb"].startswith("/photos/")
    assert r["products"][0]["wb_url"].endswith("/detail.aspx")
    # фильтр по названию
    r2 = client.get("/api/products?q=222").json()
    assert r2["total"] == 1 and r2["products"][0]["id"] == 222
    # фильтр по артикулу (число в строке)
    r3 = client.get("/api/products?q=Игрушка 1").json()
    assert {p["id"] for p in r3["products"]} == {111}
    # без результатов
    assert client.get("/api/products?q=абракадабра").json()["total"] == 0


def test_search_multi_endpoint(tmp_path):
    client, svc, photos, _ = build_client(tmp_path)
    alien = io.BytesIO()
    from PIL import Image
    Image.new("RGB", (48, 48), (3, 3, 3)).save(alien, "PNG")
    r = client.post("/api/search-multi", files=[
        ("files", ("a.png", alien.getvalue(), "image/png")),
        ("files", ("b.png", photos[111][0], "image/png")),
    ])
    assert r.status_code == 200
    res = r.json()
    assert res["verdict"] == "exact" and res["items"][0]["product_id"] == 111
    assert res["items"][0]["prepared_card_uri"].startswith("data:image/")
    assert res["multi"]["num_queries"] == 2


def test_base_clear_wipes_data_and_resets_service(tmp_path):
    """«Очистить базу данных» (D36): catalog.json + photos/ + index/ + cache/
    удаляются, дампы data/raw/ остаются, сервис сбрасывается → indexed=false."""
    import os
    data_dir, cfg_path, photos = setup_catalog(tmp_path)
    cfg = load_config(cfg_path)
    svc = SearchService(cfg, stub=True, data_dir=data_dir)
    svc.build_index()
    os.makedirs(os.path.join(data_dir, "raw"), exist_ok=True)
    with open(os.path.join(data_dir, "raw", "dump.json"), "w", encoding="utf-8") as f:
        f.write("{}")
    client = TestClient(create_app(cfg, svc))

    r = client.post("/api/base/clear")
    assert r.status_code == 200 and r.json()["ok"]
    assert "catalog.json" in r.json()["removed"]
    assert not os.path.exists(os.path.join(data_dir, "catalog.json"))
    assert not os.path.exists(os.path.join(data_dir, "photos"))
    assert not os.path.exists(os.path.join(data_dir, "index"))
    assert os.path.exists(os.path.join(data_dir, "raw", "dump.json"))  # дампы живы
    assert not svc.ready()
    assert client.get("/api/stats").json()["indexed"] is False


def test_base_clear_rejected_while_base_running(tmp_path):
    """Очистка запрещена, пока идёт сборка базы (409)."""
    import sys
    import time
    data_dir, cfg_path, photos = setup_catalog(tmp_path)
    cfg = load_config(cfg_path)
    svc = SearchService(cfg, stub=True, data_dir=data_dir)
    svc.build_index()
    stub = tmp_path / "slow_stub.py"
    stub.write_text("import time; time.sleep(1.5); print('Готово: 2 товаров')", encoding="utf-8")
    client = TestClient(create_app(cfg, svc, base_cmd=[sys.executable, str(stub)]))

    assert client.post("/api/base/start").json()["ok"]
    r = client.post("/api/base/clear")
    assert r.status_code == 409
    for _ in range(100):
        if not client.get("/api/base/status").json()["running"]:
            break
        time.sleep(0.05)


def test_llm_key_masked_and_saved_via_api(tmp_path, monkeypatch):
    """D38: ключ не возвращается никогда (только маска), сохранение из веба
    идёт в управляемый файл llm.key (вне git), замаскированное значение
    обратно не сохраняется."""
    from app import llm as llm_mod
    monkeypatch.setattr(llm_mod, "managed_key_path", lambda: str(tmp_path / "llm.key"))
    client, svc, photos, _ = build_client(tmp_path)

    client.post("/api/config", json={"llm": {"enabled": True, "model": "test-model"}})
    r = client.post("/api/config", json={"llm": {"api_key": "sk-or-v1-abcdef123456"}})
    assert "llm.api_key" in r.json()["changed"]
    keyfile = tmp_path / "llm.key"
    assert keyfile.exists() and keyfile.read_text(encoding="utf-8").strip() == "sk-or-v1-abcdef123456"

    cfg = client.get("/api/config").json()["llm"]
    assert cfg["api_key_masked"].startswith("••")
    assert cfg["api_key_masked"].endswith("3456")
    assert "abcdef123456" not in json.dumps(client.get("/api/config").json())
    assert cfg["api_key_set"] and cfg["available"]

    # замаскированное значение присылать обратно бессмысленно — не перезаписывает
    r2 = client.post("/api/config", json={"llm": {"api_key": cfg["api_key_masked"]}})
    assert r2.json()["changed"] == []
    assert keyfile.read_text(encoding="utf-8").strip() == "sk-or-v1-abcdef123456"


def test_llm_check_endpoint(tmp_path, monkeypatch):
    """«Проверить»: эндпоинт дергает ping текущей конфигурации."""
    from app.llm import LlmArbiter
    client, svc, photos, _ = build_client(tmp_path)
    monkeypatch.setattr(LlmArbiter, "ping", lambda self: {"ok": True, "model": "m", "latency_ms": 42})
    r = client.post("/api/llm/check")
    assert r.json()["ok"] and r.json()["latency_ms"] == 42


def test_fetch_image_url(tmp_path, monkeypatch):
    """Поиск по ссылке (D39): сервер скачивает изображение (CDN без CORS),
    приватные адреса и не-изображения отклоняются."""
    client, svc, photos, _ = build_client(tmp_path)
    import httpx

    webp = b"RIFF" + b"\x00\x00\x00\x00" + b"WEBP" + b"0" * 100

    class R:
        content = webp
        headers = {"content-type": ""}  # CDN без content-type — по сигнатуре

        def raise_for_status(self):
            return None

        def json(self):
            return {}

    monkeypatch.setattr(httpx, "get", lambda *a, **k: R())
    r = client.post("/api/fetch-image", json={"url": "https://x.wbbasket.ru/vol1/part1/1/images/big/1.webp"})
    j = r.json()
    assert j["ok"] and j["filename"].startswith("url-") and j["filename"].endswith(".webp")  # сигнатура определила webp
    assert j["data_uri"].startswith("data:image/webp;base64,")

    for bad in ("http://127.0.0.1:8000/secret", "http://192.168.1.1/x", "ftp://x/y", "notaurl"):
        assert client.post("/api/fetch-image", json={"url": bad}).status_code == 400, bad

    class RHtml(R):
        headers = {"content-type": "text/html"}

    monkeypatch.setattr(httpx, "get", lambda *a, **k: RHtml())
    assert client.post("/api/fetch-image", json={"url": "https://x.example/page"}).status_code == 400
