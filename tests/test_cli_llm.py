# -*- coding: utf-8 -*-
"""Тесты CLI-настройки LLM (D38): status / set / set-key."""
import json

import yaml

from app.cli import main
from app.config import load_config


def test_llm_set_writes_config(tmp_path, capsys):
    cfg_path = tmp_path / "config.yaml"
    cfg_path.write_text(yaml.safe_dump({
        "server": {"port": 8765}, "model": {"name": "stub"}, "decision": {},
        "preprocess": {}, "llm": {"enabled": False, "model": "old"}}), encoding="utf-8")

    rc = main(["--config", str(cfg_path), "llm", "set",
               "--model", "new-model", "--min-confidence", "70",
               "--enable"])
    assert rc == 0
    saved = yaml.safe_load(cfg_path.read_text(encoding="utf-8"))
    assert saved["llm"]["model"] == "new-model"
    assert saved["llm"]["min_confidence"] == 70
    assert saved["llm"]["enabled"] is True
    assert saved["model"]["name"] == "stub"  # остальные секции не тронуты
    out = capsys.readouterr().out
    assert "model=new-model" in out


def test_llm_set_key_writes_managed_file(tmp_path, monkeypatch, capsys):
    from app import llm as llm_mod
    keyfile = tmp_path / "llm.key"
    monkeypatch.setattr(llm_mod, "managed_key_path", lambda: str(keyfile))
    rc = main(["llm", "set-key", "--key", "  sk-test-9999  "])
    assert rc == 0
    assert keyfile.read_text(encoding="utf-8") == "sk-test-9999"
    assert "••" in capsys.readouterr().out  # маска в выводе, не сырой ключ

    # пустой ключ не сохраняется
    rc2 = main(["llm", "set-key", "--key", "   "])
    assert rc2 == 1


def test_llm_status_masks_key(tmp_path, capsys, monkeypatch):
    from app import llm as llm_mod
    keyfile = tmp_path / "llm.key"
    keyfile.write_text("sk-or-v1-abcdef123456", encoding="utf-8")
    monkeypatch.setattr(llm_mod, "managed_key_path", lambda: str(keyfile))
    monkeypatch.delenv("ASDAMA_LLM_API_KEY", raising=False)
    rc = main(["llm", "status"])
    assert rc == 0
    out = capsys.readouterr().out
    assert "3456" in out and "abcdef123456" not in out and "готов к работе: да" in out
