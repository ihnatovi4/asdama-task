# -*- coding: utf-8 -*-
"""Тесты CLI как единой точки входа: python -m app build-db | index | search | serve | evaluate."""
import os

import pytest

from app import build_db
from app.cli import main


def test_build_db_delegates_and_reads_collect_config(monkeypatch):
    """build-db: аргументы пробрасываются в build_db.main; collect-параметры
    берутся из config.yaml, явные флаги переопределяют."""
    seen = {}
    monkeypatch.setattr(build_db, "main", lambda argv: seen.update(argv=argv) or 0)

    rc = main(["build-db", "dump.json"])
    assert rc == 0
    assert seen["argv"][0] == "dump.json"
    assert "--out" in seen["argv"] and "--photos-dir" in seen["argv"]
    # значения из config.yaml → collect (6/8/8)
    assert seen["argv"][seen["argv"].index("--images-per-product") + 1] == "6"
    assert seen["argv"][seen["argv"].index("--workers") + 1] == "8"

    rc2 = main(["build-db", "dump.json", "--workers", "3"])
    assert rc2 == 0
    assert seen["argv"][seen["argv"].index("--workers") + 1] == "3"


def test_cli_has_all_subcommands(capsys):
    """--help перечисляет все подкоманды — единая точка входа покрывает сбор базы."""
    with pytest.raises(SystemExit):
        main(["--help"])
    out = capsys.readouterr().out
    for cmd in ("index", "search", "serve", "stop", "evaluate", "build-db"):
        assert cmd in out


def test_script_shim_imports_same_module():
    """scripts/build_db.py — обёртка над app.build_db: импортируется и та же main."""
    import importlib.util
    spec = importlib.util.spec_from_file_location(
        "build_db_shim", os.path.join(os.path.dirname(__file__), "..", "scripts", "build_db.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    assert mod.main is build_db.main
