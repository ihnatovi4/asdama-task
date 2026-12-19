# -*- coding: utf-8 -*-
"""CLI-поиск через запущенный веб-сервер (D53): обнаружение (find_instances +
порт из config.yaml, проверка /api/stats), поиск по HTTP (multipart), фолбэк
на локальную загрузку. Живой путь — реальный uvicorn со stub-эмбеддером."""
import json
import threading
import time
import urllib.error

import uvicorn

from app import cli, web
from app.config import load_config
from app.service import SearchService
from app.web import create_app

from test_core_e2e import setup_catalog


# ---------- _probe_server / _find_running_server ----------

class FakeResp:
    def __init__(self, body, status=200):
        self.body = body.encode("utf-8") if isinstance(body, str) else body
        self.status = status

    def read(self):
        return self.body

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def test_probe_accepts_our_stats(monkeypatch):
    monkeypatch.setattr(cli.urllib.request, "urlopen",
                        lambda url, timeout: FakeResp(json.dumps({"indexed": True})))
    assert cli._probe_server("http://127.0.0.1:1") == {"indexed": True}


def test_probe_rejects_foreign_and_errors(monkeypatch):
    # чужой сервис: не JSON или JSON без «indexed»
    monkeypatch.setattr(cli.urllib.request, "urlopen",
                        lambda url, timeout: FakeResp("<html>hello</html>"))
    assert cli._probe_server("http://127.0.0.1:1") is None
    monkeypatch.setattr(cli.urllib.request, "urlopen",
                        lambda url, timeout: FakeResp('{"ok": true}'))
    assert cli._probe_server("http://127.0.0.1:1") is None
    # порт не слушается
    def refuse(url, timeout):
        raise urllib.error.URLError("connection refused")
    monkeypatch.setattr(cli.urllib.request, "urlopen", refuse)
    assert cli._probe_server("http://127.0.0.1:1") is None


def test_find_running_server_cfg_port_fast_path(monkeypatch):
    """Быстрый путь: сервер на порту из config.yaml — ps/lsof не запускаются."""
    monkeypatch.setattr(cli, "_probe_server",
                        lambda base: {"indexed": True} if base.endswith(":8765") else None)
    def fail():
        raise AssertionError("find_instances must not run")
    monkeypatch.setattr(web, "find_instances", fail)
    base, stats = cli._find_running_server({"server": {"port": 8765}})
    assert base == "http://127.0.0.1:8765" and stats == {"indexed": True}


def test_find_running_server_cfg_dead_then_instances(monkeypatch):
    """Конфиг-порт молчит (сервер запущен со своим PORT) — кандидаты из
    find_instances; за прогревающимся (порт None) не ходим."""
    monkeypatch.setattr(web, "find_instances",
                        lambda exclude_pid=None: [(1, 7001), (2, None), (3, 7002)])
    probed = []
    def fake_probe(base):
        probed.append(base)
        return {"indexed": True} if base.endswith(":7001") else None
    monkeypatch.setattr(cli, "_probe_server", fake_probe)
    base, stats = cli._find_running_server({"server": {"port": 8765}})
    assert base == "http://127.0.0.1:7001" and stats == {"indexed": True}
    assert probed == ["http://127.0.0.1:8765", "http://127.0.0.1:7001"]


def test_find_running_server_none(monkeypatch):
    monkeypatch.setattr(web, "find_instances", lambda exclude_pid=None: [])
    monkeypatch.setattr(cli, "_probe_server", lambda base: None)
    assert cli._find_running_server({"server": {"port": 8765}}) == (None, None)


# ---------- cmd_search: серверный путь, фолбэк, --stub/--local ----------

SERVER_PAYLOAD = {
    "verdict": "exact", "verdict_text": "точное совпадение", "best_score": 0.9,
    "items": [{"name": "Игрушка", "product_id": 111, "score": 0.9,
               "matched_photo_i": 1, "wb_url": "https://wb.ru/111"}],
}


class FakeSvc:
    """Подмена SearchService для локального пути (без реальной модели)."""
    last = None

    def __init__(self, cfg, stub=False, data_dir=None):
        self.stub = stub
        self.load_index_called = False
        FakeSvc.last = self

    def load_index(self):
        self.load_index_called = True

    def stale(self):
        return False

    def search_bytes(self, data):
        return {"verdict": "match", "verdict_text": "локальный match",
                "best_score": 0.7, "items": []}


def test_cmd_search_via_server(monkeypatch, capsys, tmp_path):
    photo = tmp_path / "q.png"
    photo.write_bytes(b"img-bytes")
    monkeypatch.setattr(cli, "_find_running_server",
                        lambda cfg: ("http://127.0.0.1:4321", {"indexed": True, "model": "real"}))
    seen = {}
    def fake_server_search(base, datas):
        seen["base"], seen["datas"] = base, list(datas)
        return SERVER_PAYLOAD
    monkeypatch.setattr(cli, "_server_search", fake_server_search)

    assert cli.main(["search", str(photo)]) == 0
    out = capsys.readouterr().out
    assert seen == {"base": "http://127.0.0.1:4321", "datas": [b"img-bytes"]}
    assert "поиск через него" in out and "ВЕРДИКТ: точное совпадение" in out
    assert "артикул 111" in out  # вывод карточек тот же, что локально (D4)
    assert FakeSvc.last is None  # локальная модель не поднималась


def test_cmd_search_server_stale_warns(monkeypatch, capsys, tmp_path):
    photo = tmp_path / "q.png"
    photo.write_bytes(b"x")
    monkeypatch.setattr(cli, "_find_running_server",
                        lambda cfg: ("http://127.0.0.1:4321",
                                     {"indexed": True, "model": "real", "stale": True}))
    monkeypatch.setattr(cli, "_server_search", lambda base, datas: SERVER_PAYLOAD)
    assert cli.main(["search", str(photo)]) == 0
    assert "индекс сервера устарел" in capsys.readouterr().out


def test_cmd_search_falls_back_when_server_fails(monkeypatch, capsys, tmp_path):
    """Сервер найден, но поиск не прошёл (упал/503) — локальная загрузка как раньше."""
    photo = tmp_path / "q.png"
    photo.write_bytes(b"x")
    monkeypatch.setattr(cli, "_find_running_server",
                        lambda cfg: ("http://127.0.0.1:4321", {"indexed": True, "model": "real"}))
    def boom(base, datas):
        raise RuntimeError("down")
    monkeypatch.setattr(cli, "_server_search", boom)
    monkeypatch.setattr(cli, "SearchService", FakeSvc)

    assert cli.main(["search", str(photo)]) == 0
    out = capsys.readouterr().out
    assert "загружаю модель локально" in out
    assert "ВЕРДИКТ: локальный match" in out
    assert FakeSvc.last.load_index_called


def test_cmd_search_skips_server_on_stub_server(monkeypatch, capsys, tmp_path):
    """На найденном сервере stub-модель — CLI не должен брать её результаты."""
    photo = tmp_path / "q.png"
    photo.write_bytes(b"x")
    monkeypatch.setattr(cli, "_find_running_server",
                        lambda cfg: ("http://127.0.0.1:4321", {"indexed": True, "model": "stub"}))
    monkeypatch.setattr(cli, "_server_search", lambda base, datas: SERVER_PAYLOAD)
    monkeypatch.setattr(cli, "SearchService", FakeSvc)

    assert cli.main(["search", str(photo)]) == 0
    out = capsys.readouterr().out
    assert "stub-моделью" in out and "ВЕРДИКТ: локальный match" in out


def test_cmd_search_stub_and_local_never_probe(monkeypatch, capsys, tmp_path):
    photo = tmp_path / "q.png"
    photo.write_bytes(b"x")
    def fail(cfg):
        raise AssertionError("probe must not run")
    monkeypatch.setattr(cli, "_find_running_server", fail)
    monkeypatch.setattr(cli, "SearchService", FakeSvc)

    assert cli.main(["search", str(photo), "--stub"]) == 0
    assert cli.main(["search", str(photo), "--local"]) == 0
    assert "ВЕРДИКТ" in capsys.readouterr().out


# ---------- живой путь: реальный сервер + multipart по HTTP ----------

def test_api_decorate_flag(tmp_path):
    """decorate=0 (CLI-путь D53) — без data-URI карточек; по умолчанию — с ними."""
    from fastapi.testclient import TestClient
    from app.web import create_app as _create_app

    data_dir, cfg_path, photos = setup_catalog(tmp_path)
    cfg = load_config(cfg_path)
    svc = SearchService(cfg, stub=True, data_dir=str(data_dir))
    svc.build_index()
    client = TestClient(_create_app(cfg, svc))

    r = client.post("/api/search", files={"file": ("q.png", photos[222][0], "image/png")})
    res = r.json()
    assert "prepared_card_uri" in res["items"][0]  # веб по умолчанию — с декорацией

    r2 = client.post("/api/search?decorate=false", files={"file": ("q.png", photos[222][0], "image/png")})
    res2 = r2.json()
    assert res2["verdict"] == res["verdict"] == "exact"
    assert "prepared_card_uri" not in res2["items"][0]
    assert "photo_url" not in res2["items"][0]

    r3 = client.post("/api/search-multi?decorate=false",
                     files=[("files", ("a.png", photos[222][0], "image/png")),
                            ("files", ("b.png", photos[222][1], "image/png"))])
    assert "prepared_card_uri" not in r3.json()["items"][0]


def _run_live_server(cfg, svc):
    """uvicorn на эфемерном порту в daemon-потоке; возвращает (server, thread, порт)."""
    server = uvicorn.Server(uvicorn.Config(create_app(cfg, svc), host="127.0.0.1",
                                           port=0, log_level="critical"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.time() + 10
    while not server.started and time.time() < deadline:
        time.sleep(0.05)
    assert server.started, "uvicorn не поднялся за 10 с"
    port = server.servers[0].sockets[0].getsockname()[1]
    return server, thread, port


def test_live_server_search_via_cli_helpers(tmp_path, monkeypatch):
    """Полный путь D53 на живом uvicorn (stub): обнаружение по config-порту,
    поиск через /api/search и /api/search-multi — тот же вердикт, что локально."""
    data_dir, cfg_path, photos = setup_catalog(tmp_path)
    cfg = load_config(cfg_path)
    svc = SearchService(cfg, stub=True, data_dir=str(data_dir))
    svc.build_index()

    server, thread, port = _run_live_server(cfg, svc)
    try:
        # find_instances подменён: иначе найдёт боевые экземпляры пользователя
        monkeypatch.setattr(web, "find_instances", lambda exclude_pid=None: [])
        base, stats = cli._find_running_server(cfg | {"server": {"port": port}})
        assert base == "http://127.0.0.1:%d" % port and stats["indexed"]

        res = cli._server_search(base, [photos[222][0]])
        local = svc.search_bytes(photos[222][0])
        assert res["verdict"] == local["verdict"] == "exact"
        assert res["items"][0]["product_id"] == 222

        res2 = cli._server_search(base, [photos[111][0], photos[222][1]])
        local2 = svc.search_multi_bytes([photos[111][0], photos[222][1]])
        assert res2["verdict"] == local2["verdict"] and res2.get("multi")
        assert res2["items"][0]["product_id"] == local2["items"][0]["product_id"]
    finally:
        server.should_exit = True
        thread.join(timeout=10)
        assert not thread.is_alive()
