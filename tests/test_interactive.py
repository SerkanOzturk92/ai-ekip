from __future__ import annotations

from pathlib import Path

import pytest

import ai_team.interactive as interactive
from ai_team.adapters import RunResult
from ai_team.config import parse_config

from .conftest import CONFIG, FakeAdapter


@pytest.fixture
def session(tmp_path, monkeypatch):
    monkeypatch.setenv("AI_TEAM_HOME", str(tmp_path / "home"))
    plan = {"summary": "s", "tasks": [{"id": "t1", "title": "t", "role": "r", "capability": "code", "worker": "a",
                                       "depends_on": [], "instructions": "do"}]}

    def respond(prompt, model, schema):
        if schema is not None:
            return RunResult(True, "{}", plan)
        return RunResult(True, "done\n\n## MEMO\n- a fact")

    adapters = {"x": FakeAdapter("x", respond), "y": FakeAdapter("y", respond)}
    monkeypatch.setattr(interactive, "load_config", lambda path=None: parse_config(CONFIG))
    monkeypatch.setattr(interactive, "default_adapters", lambda: adapters)
    created = []

    def make(answers):
        out, opened = [], []
        it = iter(answers)
        def ask(prompt):
            try:
                return next(it)
            except StopIteration:  # like a terminal whose input has closed
                raise EOFError from None

        s = interactive.Session(ask=ask, say=out.append, open_file=opened.append)
        created.append(s)
        return s, out, opened

    yield make
    for s in created:
        s.store.close()


def test_job_runs_with_approval_and_opens_report(session, tmp_path):
    project = tmp_path / "proj"
    project.mkdir()
    s, out, opened = session(["fix the bug", f'"{project}"', "y", "", "/memo", "/approve all", "/quit"])
    s.loop()
    text = "\n".join(out)
    assert "completed" in text and len(opened) == 1 and Path(opened[0]).name == "report.md"
    assert s.project == str(project.resolve())
    assert "1 note(s) approved." in text and s.store.memos("approved")[0]["content"] == "a fact"


def test_rejected_plan_does_not_run(session):
    s, out, opened = session(["job", "", "n", "/quit"])
    s.loop()
    assert "Plan rejected" in "\n".join(out) and opened == []


def test_commands_and_bad_input(session, tmp_path):
    s, out, _ = session(["/project nowhere", "/approve x", "/what", "/history", "/project -", "/help", "/quit"])
    s.loop()
    text = "\n".join(out)
    assert "Folder not found" in text and "Usage: /approve" in text and "Unknown command" in text
    assert "/memo" in text and s.project is None


def test_eof_ends_the_loop(session):
    s, _, _ = session([])

    def eof(prompt):
        raise EOFError

    s.ask = eof
    s.loop()  # returns instead of raising


def test_eof_at_plan_approval_is_a_rejection(session):
    s, out, opened = session(["job", ""])  # the approval prompt then hits end of input
    s.loop()
    runs = s.store.list_runs(1)
    assert runs[0]["status"] == "rejected" and opened == []


def test_config_flag_reaches_interactive_mode(monkeypatch, tmp_path):
    import ai_team.cli as cli
    seen = {}
    monkeypatch.setattr(interactive, "main", lambda config_path=None: seen.setdefault("path", config_path) and 0)
    cli.main(["--config", str(tmp_path / "team.toml")])
    assert seen["path"] == tmp_path / "team.toml"


def test_opener_per_platform(monkeypatch):
    monkeypatch.delattr(interactive.os, "startfile", raising=False)
    monkeypatch.setattr(interactive.shutil, "which", lambda tool: "/usr/bin/xdg-open" if tool == "xdg-open" else None)
    assert interactive._opener() is not None
    monkeypatch.setattr(interactive.shutil, "which", lambda tool: None)
    assert interactive._opener() is None
