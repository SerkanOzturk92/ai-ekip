from __future__ import annotations

import threading
import time
from pathlib import Path

import pytest

from ai_team.adapters import RunResult, Status
from ai_team.config import parse_config
from ai_team.store import Store


class FakeAdapter:
    """Mimics an adapter without calling a real CLI."""

    def __init__(self, name: str, respond=None, installed=True, quota=None, delay=0.0, memo=False,
                 can_write=False, on_run=None):
        self.name = name
        self.can_write = can_write
        self.on_run = on_run  # on_run(workdir, prompt, read_only): e.g. edit files like a writing agent
        self.respond = respond or (lambda prompt, model, schema: RunResult(True, f"{name}:{model} output"))
        self._installed = installed
        self._quota = quota
        self.delay = delay
        self.memo = memo
        self.calls: list[dict] = []
        self.concurrent = 0
        self.max_concurrent = 0
        self._lock = threading.Lock()

    def status(self, check_login=False):
        return Status(self._installed, None, "fake")

    def quota(self):
        return self._quota

    def memo_tools(self):
        return self.memo

    def run(self, prompt, model, workdir, read_only=True, schema=None, timeout_s=900, memo_env=None):
        with self._lock:
            self.concurrent += 1
            self.max_concurrent = max(self.max_concurrent, self.concurrent)
            self.calls.append({"prompt": prompt, "model": model, "schema": schema, "read_only": read_only,
                               "memo_env": memo_env, "workdir": Path(workdir)})
        try:
            time.sleep(self.delay)
            if self.on_run is not None and schema is None:
                result = self.on_run(Path(workdir), prompt, read_only)
                if result is not None:
                    return result
            return self.respond(prompt, model, schema)
        finally:
            with self._lock:
                self.concurrent -= 1


CONFIG = {
    "leader": {"worker": "lead", "fallbacks": ["b"]},
    "limits": {"max_tasks": 5, "max_parallel": 3, "max_attempts": 2, "min_quota_percent": 10},
    "worker": [
        {"id": "lead", "adapter": "x", "model": "L", "strengths": {"architecture": 0.9, "code": 0.6}},
        {"id": "a", "adapter": "x", "model": "A", "strengths": {"code": 0.95, "analysis": 0.5}},
        {"id": "b", "adapter": "y", "model": "B", "strengths": {"code": 0.7, "analysis": 0.9}},
    ],
}


@pytest.fixture
def config():
    return parse_config(CONFIG)


@pytest.fixture
def store(tmp_path: Path):
    s = Store(tmp_path / "data")
    yield s
    s.close()
