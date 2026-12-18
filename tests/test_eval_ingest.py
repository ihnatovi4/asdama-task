"""Тесты приёма eval-набора (D40): разбор манифеста, именование <артикул>-<N>,
дедуп по sha256, эндпоинт /ingest-eval и CLI ingest-eval. Сеть не используется —
даунлоадер подменяется (паттерн теста /api/fetch-image: monkeypatch httpx.get).
"""
import json
import os

import pytest

from app import eval_ingest, fetch_image

WEBP_BYTES = b"RIFF" + b"\x00\x00\x00\x00" + b"WEBP" + b"0" * 100


def fake_downloader_by_url(mapping):
    def dl(url):
        data = mapping[url]
        if isinstance(data, Exception):
            raise data
        return (data, "image/webp", ".webp")
    return dl


def test_parse_manifest_valid_and_strict():
    m = {"schema": "asdama-eval-manifest", "version": 1,
         "items": [{"url": "https://x/fs.webp", "nm": 1241395435, "ts": 1, "page": None}]}
    items = eval_ingest.parse_manifest(m)
    assert items == [{"url": "https://x/fs.webp", "nm": 1241395435}]
    # без schema тоже принимаем — дружелюбно к ручному файлу
    assert eval_ingest.parse_manifest({"items": [{"url": "https://x/fs.webp", "nm": 123456789}]})
    for bad in (None, [], {"schema": "asdama-wb-dump", "items": []},
                {"items": []}, {"items": [{"url": "x", "nm": "str"}]},
                {"items": [{"url": "", "nm": 1}]}):
        with pytest.raises(ValueError):
            eval_ingest.parse_manifest(bad)


def test_save_naming_counter_and_dedup(tmp_path):
    """Имена продолжают счётчик артикула; то же содержимое не дублируется."""
    # предзаполним: у артикула уже есть фото №1 (то же содержимое, что придёт)
    with open(os.path.join(tmp_path, "1241395435-1.webp"), "wb") as f:
        f.write(WEBP_BYTES)
    dl = fake_downloader_by_url({
        "https://x/a/fs.webp": WEBP_BYTES,                   # дубль содержимого
        "https://x/b/fs.webp": b"RIFF....WEBP-other-bytes",  # новое фото
    })
    summary = eval_ingest.save_eval_items(
        [{"url": "https://x/a/fs.webp", "nm": 1241395435},
         {"url": "https://x/b/fs.webp", "nm": 1241395435}],
        str(tmp_path), downloader=dl, log=lambda m: None)
    assert summary["saved"] == 1 and summary["duplicates"] == 1
    assert summary["files"] == ["1241395435-2.webp"]  # счётчик продолжился
    assert summary["errors"] == []


def test_save_errors_collected(tmp_path):
    dl = fake_downloader_by_url({
        "https://x/dead.webp": fetch_image.DownloadError("не удалось скачать: timeout"),
        "https://x/bad.webp": ValueError("внутренние адреса не скачиваются"),
    })
    summary = eval_ingest.save_eval_items(
        [{"url": "https://x/dead.webp", "nm": 1111111111},
         {"url": "https://x/bad.webp", "nm": 1111111111}],
        str(tmp_path), downloader=dl, log=lambda m: None)
    assert summary["saved"] == 0
    assert len(summary["errors"]) == 2


def test_endpoint_ingest_eval(tmp_path, monkeypatch):
    """/ingest-eval: скачивает в eval/photos; невалидный манифест — 400."""
    import httpx
    from fastapi.testclient import TestClient

    from app.config import load_config
    from app.service import SearchService
    from app.web import create_app

    eval_dir = str(tmp_path / "eval" / "photos")
    monkeypatch.setattr(eval_ingest, "EVAL_DIR", eval_dir)

    class R:
        content = WEBP_BYTES
        headers = {"content-type": "image/webp"}

        def raise_for_status(self):
            return None

    monkeypatch.setattr(httpx, "get", lambda *a, **k: R())
    svc = SearchService(load_config(), stub=True, data_dir=str(tmp_path / "data"))
    client = TestClient(create_app(load_config(), svc))

    r = client.post("/ingest-eval", json={"schema": "asdama-eval-manifest", "items": [
        {"url": "https://feedback.example/uuid/fs.webp", "nm": 1241395435}]})
    j = r.json()
    assert r.status_code == 200 and j["ok"] and j["saved"] == 1
    assert j["files"] == ["1241395435-1.webp"]
    assert os.path.exists(os.path.join(eval_dir, "1241395435-1.webp"))

    r2 = client.post("/ingest-eval", json={"schema": "wrong", "items": []})
    assert r2.status_code == 400


def test_cli_ingest_eval(tmp_path, monkeypatch):
    """CLI: файл-манифест → фото в --eval-dir; код возврата 0."""
    import httpx

    from app.cli import main

    eval_dir = tmp_path / "evalphotos"
    manifest = tmp_path / "manifest.json"
    manifest.write_text(json.dumps({"schema": "asdama-eval-manifest", "items": [
        {"url": "https://feedback.example/uuid/fs.webp", "nm": 987654321}]}), encoding="utf-8")

    class R:
        content = WEBP_BYTES
        headers = {"content-type": "image/webp"}

        def raise_for_status(self):
            return None

    monkeypatch.setattr(httpx, "get", lambda *a, **k: R())
    rc = main(["ingest-eval", str(manifest), "--eval-dir", str(eval_dir)])
    assert rc == 0
    assert (eval_dir / "987654321-1.webp").exists()
