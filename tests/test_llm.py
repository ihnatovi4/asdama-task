# -*- coding: utf-8 -*-
"""Тесты LLM-арбитра (D37): парсинг ответов, стаб, интеграция с _decide сервиса."""
import pytest

from app.llm import LlmArbiter, StubArbiter, jpeg_b64, parse_reply


def test_parse_reply_plain_json():
    r = parse_reply('{"answer": "2", "confidence": 95, "reason": "тот же цвет"}')
    assert r["raw_answer"] == "2" and r["confidence"] == 95 and r["reason"] == "тот же цвет"


def test_parse_reply_fenced_and_reasoning():
    fenced = '```json\n{"answer": "none", "confidence": 100, "reason": "не совпадает"}\n```'
    assert parse_reply(fenced)["raw_answer"] == "none"
    # reasoning-модель: до JSON — рассуждения, content пустой
    messy = 'Пользователь просит выбрать. Кандидат 1 синий, запрос синий. ' \
            '{"answer": "1", "confidence": 90, "reason": "цвет совпал"}'
    assert parse_reply(messy)["raw_answer"] == "1"
    assert parse_reply("совсем не JSON") is None
    assert parse_reply("") is None


def test_parse_reply_confidence_clamped():
    assert parse_reply('{"answer": "1", "confidence": 500}')["confidence"] == 100
    assert parse_reply('{"answer": "1", "confidence": "abc"}')["confidence"] == 0


def test_jpeg_b64_from_bytes():
    import io
    from PIL import Image
    buf = io.BytesIO()
    Image.new("RGB", (100, 200), (10, 200, 10)).save(buf, format="PNG")
    uri = jpeg_b64(buf.getvalue())
    assert uri.startswith("data:image/jpeg;base64,")


def test_stub_arbiter_requires_enabled():
    assert not StubArbiter({}).available()
    assert StubArbiter({"enabled": True}).available()


def test_stub_arbiter_answers():
    cand = [{"product_id": 1, "path": "a"}, {"product_id": 2, "path": "b"}]
    a = StubArbiter({"enabled": True, "stub_answer": "2", "stub_confidence": 100})
    res = a.arbitrate([b"img"], cand)
    assert res == {"answer": 2, "confidence": 100, "reason": "stub", "applied": "candidate"}
    none_cfg = StubArbiter({"enabled": True, "stub_answer": "none", "stub_confidence": 100})
    assert none_cfg.arbitrate([b"img"], cand)["applied"] == "none"


def test_stub_arbiter_low_confidence_falls_back():
    a = StubArbiter({"enabled": True, "stub_answer": "1", "stub_confidence": 50,
                     "min_confidence": 60})
    assert a.arbitrate([b"img"], [{"product_id": 1, "path": "a"}])["applied"] == "low_confidence"


def test_real_arbiter_unavailable_without_key(monkeypatch):
    monkeypatch.delenv("ASDAMA_LLM_API_KEY", raising=False)
    a = LlmArbiter({"enabled": True, "model": "m"})
    assert not a.available()
    monkeypatch.setenv("ASDAMA_LLM_API_KEY", "sk-test")
    assert LlmArbiter({"enabled": True, "model": "m"}).available()
    # выключенный флаг — тоже недоступен
    assert not LlmArbiter({"enabled": False, "model": "m"}).available()


def _png():
    import io
    from PIL import Image
    buf = io.BytesIO()
    Image.new("RGB", (16, 16), (1, 2, 3)).save(buf, format="PNG")
    return buf.getvalue()


def test_real_arbiter_http_failure_returns_none(monkeypatch, tmp_path):
    import httpx
    monkeypatch.setenv("ASDAMA_LLM_API_KEY", "sk-test")
    a = LlmArbiter({"enabled": True, "model": "m", "timeout_s": 1})
    cand_file = tmp_path / "cand.png"
    cand_file.write_bytes(_png())

    def boom(*args, **kwargs):
        raise httpx.ConnectError("net down")

    monkeypatch.setattr(httpx, "post", boom)
    assert a.arbitrate([_png()], [{"product_id": 1, "path": str(cand_file)}]) is None


def test_real_arbiter_success(monkeypatch, tmp_path):
    import httpx
    monkeypatch.setenv("ASDAMA_LLM_API_KEY", "sk-test")
    a = LlmArbiter({"enabled": True, "model": "m"})
    cand_file = tmp_path / "cand.png"
    cand_file.write_bytes(_png())

    class R:
        def raise_for_status(self):
            return None

        def json(self):
            return {"choices": [{"message": {"content":
                '{"answer": "1", "confidence": 97, "reason": "ок"' + '}'}}]}

    monkeypatch.setattr(httpx, "post", lambda *args, **kwargs: R())
    res = a.arbitrate([_png()], [{"product_id": 7, "path": str(cand_file)}])
    assert res["answer"] == 1 and res["applied"] == "candidate" and res["confidence"] == 97


def test_arbiter_ping_real_call(monkeypatch):
    import httpx
    monkeypatch.setenv("ASDAMA_LLM_API_KEY", "sk-test")
    a = LlmArbiter({"enabled": True, "model": "m", "timeout_s": 5})

    class R:
        def raise_for_status(self):
            return None

        def json(self):
            return {"choices": [{"message": {"content": "ok"}}]}

    monkeypatch.setattr(httpx, "post", lambda *args, **kwargs: R())
    res = a.ping()
    assert res["ok"] and res["model"] == "m" and res["latency_ms"] >= 0


def test_arbiter_ping_provider_error(monkeypatch):
    import httpx
    monkeypatch.setenv("ASDAMA_LLM_API_KEY", "sk-test")
    a = LlmArbiter({"enabled": True, "model": "m"})

    class R:
        def raise_for_status(self):
            return None

        def json(self):
            return {"error": {"message": "rate limited"}}

    monkeypatch.setattr(httpx, "post", lambda *args, **kwargs: R())
    res = a.ping()
    assert not res["ok"] and "rate limited" in res["error"]


def test_arbiter_ping_unavailable():
    a = LlmArbiter({"enabled": False})
    res = a.ping()
    assert not res["ok"] and "ключ" in res["error"]
