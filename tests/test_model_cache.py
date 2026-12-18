# -*- coding: utf-8 -*-
"""Тесты офлайн-флага HF (D49): HF_HUB_OFFLINE=1 — только когда снапшот
уже в локальном кэше; пустой/отсутствующий кэш и явная переменная
пользователя не переопределяются."""
import os

from app.model_cache import set_hf_offline_if_cached


def _fake_snapshot(tmp_path):
    snap = tmp_path / "models--Marqo--m" / "snapshots" / "abc123"
    snap.mkdir(parents=True)
    (snap / "config.json").write_text("{}", encoding="utf-8")
    return tmp_path


def test_offline_when_snapshot_cached(tmp_path, monkeypatch):
    monkeypatch.delenv("HF_HUB_OFFLINE", raising=False)
    set_hf_offline_if_cached("hf-hub:Marqo/m", str(_fake_snapshot(tmp_path)))
    assert os.environ["HF_HUB_OFFLINE"] == "1"


def test_online_when_cache_missing(tmp_path, monkeypatch):
    monkeypatch.delenv("HF_HUB_OFFLINE", raising=False)
    set_hf_offline_if_cached("hf-hub:Marqo/m", str(tmp_path))
    assert "HF_HUB_OFFLINE" not in os.environ


def test_online_when_snapshot_empty(tmp_path, monkeypatch):
    # прерванная загрузка: каталог snapshots есть, файлов нет → в сеть
    monkeypatch.delenv("HF_HUB_OFFLINE", raising=False)
    (tmp_path / "models--Marqo--m" / "snapshots").mkdir(parents=True)
    set_hf_offline_if_cached("hf-hub:Marqo/m", str(tmp_path))
    assert "HF_HUB_OFFLINE" not in os.environ


def test_user_env_not_overridden(tmp_path, monkeypatch):
    monkeypatch.setenv("HF_HUB_OFFLINE", "0")  # форсировать проверку обновлений
    set_hf_offline_if_cached("hf-hub:Marqo/m", str(_fake_snapshot(tmp_path)))
    assert os.environ["HF_HUB_OFFLINE"] == "0"
