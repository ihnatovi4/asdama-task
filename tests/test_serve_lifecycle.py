# -*- coding: utf-8 -*-
"""Жизненный цикл веб-сервера (D52): поиск запущенных экземпляров (ps/lsof
подменяются), защита serve от второго экземпляра, команда stop (SIGTERM →
SIGKILL зависших)."""
import os
import signal

from app import web
from app.cli import main


class FakeRun:
    """Подмена subprocess.run в app.web: ps -axo (cmdline/ppid) → ps_out /
    ppid_out, lsof -p PID → порт, ps -p PID (проверка живости) → pid, если в
    alive_pids."""

    def __init__(self, ps_out, ppid_out="", lsof_by_pid=None, alive_pids=()):
        self.ps_out = ps_out
        self.ppid_out = ppid_out
        self.lsof = lsof_by_pid or {}
        self.alive = set(alive_pids)
        self.kills = []

    def __call__(self, argv, capture_output=False, text=False):
        class R:
            stdout = ""
            returncode = 0
        r = R()
        if argv[:2] == ["ps", "-axo"]:
            r.stdout = self.ppid_out if argv[2] == "pid=,ppid=" else self.ps_out
        elif argv[:1] == ["lsof"]:
            pid = argv[argv.index("-p") + 1]
            r.stdout = self.lsof.get(pid, "")
        elif argv[:1] == ["ps"] and "-p" in argv:
            pid = argv[argv.index("-p") + 1]
            r.stdout = "%s\n" % pid if int(pid) in self.alive else ""
        return r


def test_find_instances_by_cmdline(monkeypatch):
    """Шаблон «python -m app serve» ловит экземпляры (venv-пути, python3.N,
    флаги) и не ловит другие подкоманды; свой процесс исключается."""
    me = os.getpid()
    ps_out = "\n".join([
        " 50818 .venv/bin/python -m app serve",
        " 64503 /Users/x/.venv/bin/python3.12 -m app serve --stub",
        "   777 python -m app search photo.jpg",
        "   888 python -m app stop",
        "  %d python -m app serve" % me,  # сам тестовый процесс — не экземпляр
        "",
    ])
    fake = FakeRun(ps_out, lsof_by_pid={"50818": "python3.1 50818 macbook 10u IPv4 TCP 127.0.0.1:4111 (LISTEN)",
                                        "64503": "python3.1 64503 macbook  6u IPv6 TCP *:8765 (LISTEN)"})
    monkeypatch.setattr(web.subprocess, "run", fake)
    assert web.find_instances() == [(50818, 4111), (64503, 8765)]


def test_find_instances_port_none_on_warmup(monkeypatch):
    """Порт ещё не открыт (прогрев) — экземпляр найден, порт None."""
    fake = FakeRun(" 4242 python -m app serve\n")
    monkeypatch.setattr(web.subprocess, "run", fake)
    assert web.find_instances() == [(4242, None)]


def test_serve_refuses_second_instance(monkeypatch, capsys):
    """serve при уже запущенном экземпляре печатает его адрес и не стартует."""
    monkeypatch.setattr(web, "find_instances", lambda exclude_pid=None: [(4242, 8765)])
    called = {}
    monkeypatch.setattr(web, "run", lambda cfg, stub=False: called.update(stub=stub))
    rc = main(["serve"])
    assert rc == 0 and not called  # run() не вызывался
    out = capsys.readouterr().out
    assert "уже запущен" in out and "http://127.0.0.1:8765/" in out
    assert "python -m app stop" in out


def test_stop_sigterm_graceful(monkeypatch):
    """Все экземпляры завершаются по SIGTERM — SIGKILL не нужен."""
    monkeypatch.setattr(web, "find_instances", lambda: [(4242, 8765), (4243, None)])
    fake = FakeRun("", ppid_out=" 9999  4242\n")  # дочерний build_db
    monkeypatch.setattr(web.subprocess, "run", fake)
    monkeypatch.setattr(web, "_alive", lambda pid: False)
    kills = []
    monkeypatch.setattr(os, "kill", lambda pid, sig: kills.append((pid, sig)))
    assert web.stop_instances() == [(4242, 8765), (4243, None)]
    assert kills == [(4242, signal.SIGTERM), (4243, signal.SIGTERM), (9999, signal.SIGTERM)]


def test_stop_sigkills_stubborn(monkeypatch):
    """Кто не вышел за timeout — добивается SIGKILL."""
    monkeypatch.setattr(web, "find_instances", lambda: [(4242, 8765)])
    monkeypatch.setattr(web, "_children_of", lambda pids: [])
    monkeypatch.setattr(web, "_alive", lambda pid: True)
    kills = []
    monkeypatch.setattr(os, "kill", lambda pid, sig: kills.append((pid, sig)))
    web.stop_instances(timeout=0.3)
    assert kills == [(4242, signal.SIGTERM), (4242, signal.SIGKILL)]


def test_stop_no_instances(monkeypatch, capsys):
    monkeypatch.setattr(web, "find_instances", lambda: [])
    assert main(["stop"]) == 0
    assert "нет" in capsys.readouterr().out
