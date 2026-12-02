"""Write access: isolated worktrees, change sets and hash-bound approval (real git, fake agents)."""
from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from ai_team import workspace
from ai_team.adapters import AntigravityAdapter, ClaudeAdapter, RunResult
from ai_team.config import parse_config
from ai_team.orchestrator import Orchestrator
from ai_team.plan import PlanError, parse_plan
from ai_team.router import Router

from .conftest import CONFIG, FakeAdapter

SYNTHESIS = "You are the team lead."
GIT = ["-c", "user.name=t", "-c", "user.email=t@t", "-c", "commit.gpgsign=false"]


def git(repo, *args):
    return subprocess.run(["git", "-C", str(repo), *GIT, *args], capture_output=True, text=True, check=True).stdout


@pytest.fixture
def repo(tmp_path):
    r = tmp_path / "project"
    r.mkdir()
    git(r, "init", "-q")
    (r / "app.py").write_text("print('v1')\n", encoding="utf-8")
    git(r, "add", "-A")
    git(r, "commit", "-q", "-m", "init")
    return r


def _t(id, worker, deps=(), writes=False, capability="code"):
    return {"id": id, "title": id, "role": f"role-{id}", "capability": capability, "worker": worker,
            "depends_on": list(deps), "instructions": f"{id} instructions", "writes": writes}


def _orch(store, plan, x_run=None, y_run=None, allow_writes=True):
    config = parse_config(CONFIG)

    def respond(prompt, model, schema):
        if schema is not None:
            return RunResult(True, "{}", {"summary": "s", "tasks": plan})
        if prompt.startswith(SYNTHESIS):
            return RunResult(True, "# report")
        return RunResult(True, f"{model} output")

    x = FakeAdapter("x", respond, can_write=True, on_run=x_run)
    y = FakeAdapter("y", respond, can_write=False, on_run=y_run)
    adapters = {"x": x, "y": y}
    orch = Orchestrator(config, adapters, store, Router(config, adapters), notify=lambda m: None,
                        allow_writes=allow_writes)
    return orch, x, y


def edit_app(workdir, prompt, read_only):
    if not read_only:
        (workdir / "app.py").write_text("print('v2')\n", encoding="utf-8")
        (workdir / "new.py").write_text("x = 1\n", encoding="utf-8")


# --- workspace -------------------------------------------------------------------
def test_worktree_patch_and_hash_bound_apply(repo, tmp_path):
    base = workspace.head(repo)
    wt = workspace.create_worktree(repo, tmp_path / "wt", "ai-team/r/t", base)
    (wt / "app.py").write_text("print('v2')\n", encoding="utf-8")
    cs = workspace.collect_changes(wt, base, tmp_path / "t.patch", "msg")
    assert cs.files == ["app.py"] and "1 file changed" in cs.stat
    assert (repo / "app.py").read_text() == "print('v1')\n"  # the project is untouched

    tampered = tmp_path / "bad.patch"
    tampered.write_bytes(cs.patch_path.read_bytes().replace(b"v2", b"evil"))
    with pytest.raises(workspace.WorkspaceError, match="hash mismatch"):
        workspace.apply_patch(repo, tampered, cs.sha256)

    workspace.apply_patch(repo, cs.patch_path, cs.sha256)
    assert (repo / "app.py").read_text() == "print('v2')\n"
    assert git(repo, "log", "--oneline").count("\n") == 1  # applied, not committed

    workspace.remove_worktree(repo, wt, "ai-team/r/t")
    assert not wt.exists() and "ai-team/r/t" not in git(repo, "branch")


def test_patch_that_no_longer_applies_is_refused(repo, tmp_path):
    base = workspace.head(repo)
    wt = workspace.create_worktree(repo, tmp_path / "wt", "b1", base)
    (wt / "app.py").write_text("print('agent')\n", encoding="utf-8")
    cs = workspace.collect_changes(wt, base, tmp_path / "t.patch", "msg")
    (repo / "app.py").write_text("print('user changed it')\n", encoding="utf-8")
    with pytest.raises(workspace.WorkspaceError, match="does not apply"):
        workspace.apply_patch(repo, cs.patch_path, cs.sha256)


def test_no_changes_gives_no_change_set(repo, tmp_path):
    base = workspace.head(repo)
    wt = workspace.create_worktree(repo, tmp_path / "wt", "b2", base)
    assert workspace.collect_changes(wt, base, tmp_path / "t.patch", "msg") is None


def test_is_git_repo_only_at_the_root(repo, tmp_path):
    (repo / "sub").mkdir()
    assert workspace.is_git_repo(repo)
    assert not workspace.is_git_repo(repo / "sub") and not workspace.is_git_repo(tmp_path)


# --- orchestrator ------------------------------------------------------------------
def test_writing_task_proposes_a_change_and_review_reads_the_new_code(repo, store):
    seen = {}

    def review(workdir, prompt, read_only):
        seen["code"] = (workdir / "app.py").read_text()
        seen["read_only"] = read_only
        seen["prompt"] = prompt

    plan = [_t("impl", "a", writes=True), _t("review", "b", ["impl"], capability="analysis")]
    orch, x, y = _orch(store, plan, x_run=edit_app, y_run=review)
    summary = orch.run("job", str(repo))

    assert summary.status == "completed" and len(summary.changes) == 1
    assert (repo / "app.py").read_text() == "print('v1')\n"  # nothing applied yet
    assert seen["code"] == "print('v2')\n" and seen["read_only"] is True
    assert "+print('v2')" in seen["prompt"]  # the reviewer gets the diff
    impl_call = next(c for c in x.calls if not c["read_only"])
    assert impl_call["workdir"] == store.run_dir(summary.run_id) / "worktrees" / "impl"

    c = store.get_change(summary.changes[0])
    assert c["task_id"] == "impl" and c["status"] == "proposed"
    assert not (store.run_dir(summary.run_id) / "worktrees" / "impl").exists()  # cleaned up
    assert "ai-team/" not in git(repo, "branch")

    workspace.apply_change(store, c["id"])
    assert (repo / "app.py").read_text() == "print('v2')\n" and (repo / "new.py").exists()
    assert store.get_change(c["id"])["status"] == "applied"
    with pytest.raises(workspace.WorkspaceError, match="already applied"):
        workspace.apply_change(store, c["id"])


def test_chained_writers_give_one_combined_change(repo, store):
    def write(workdir, prompt, read_only):
        if read_only:
            return
        name = "first.py" if "first instructions" in prompt else "second.py"
        (workdir / name).write_text("ok\n", encoding="utf-8")

    plan = [_t("first", "a", writes=True), _t("second", "a", ["first"], writes=True)]
    orch, x, _ = _orch(store, plan, x_run=write)
    summary = orch.run("job", str(repo))
    assert len(summary.changes) == 1
    c = store.get_change(summary.changes[0])
    assert c["task_id"] == "second" and "first.py" in c["files"] and "second.py" in c["files"]


def test_writes_are_off_unless_allowed(repo, store):
    orch, x, _ = _orch(store, [_t("impl", "a", writes=True)], x_run=edit_app, allow_writes=False)
    summary = orch.run("job", str(repo))
    assert summary.changes == [] and all(c["read_only"] for c in x.calls)
    assert (repo / "app.py").read_text() == "print('v1')\n"
    assert any(e["kind"] == "writes_disabled" for e in store.events(summary.run_id))


def test_writes_are_off_without_a_git_project(tmp_path, store):
    orch, x, _ = _orch(store, [_t("impl", "a", writes=True)], x_run=edit_app)
    summary = orch.run("job", str(tmp_path))
    assert summary.changes == [] and all(c["read_only"] for c in x.calls)


def test_writing_task_never_goes_to_a_worker_that_cannot_write(repo, store):
    orch, x, y = _orch(store, [_t("impl", "b", writes=True)], x_run=edit_app)  # leader picked b (adapter y)
    summary = orch.run("job", str(repo))
    assert summary.changes and not any(not c["read_only"] for c in y.calls)


def test_retry_discards_the_failed_attempts_edits(repo, store):
    attempts = []

    def flaky(workdir, prompt, read_only):
        if read_only:
            return None
        attempts.append(1)
        if len(attempts) == 1:
            (workdir / "junk.py").write_text("half done\n", encoding="utf-8")
            return RunResult(False, error="crashed")
        (workdir / "good.py").write_text("done\n", encoding="utf-8")

    orch, x, _ = _orch(store, [_t("impl", "a", writes=True)], x_run=flaky)
    summary = orch.run("job", str(repo))
    c = store.get_change(summary.changes[0])
    assert "good.py" in c["files"] and "junk.py" not in c["files"]


# --- plan and adapters -------------------------------------------------------------
def test_writer_may_build_on_one_writer_only():
    plan = {"summary": "s", "tasks": [_t("a", "a", writes=True), _t("b", "a", writes=True),
                                      _t("c", "a", ["a", "b"], writes=True)]}
    with pytest.raises(PlanError, match="at most one other writing task"):
        parse_plan(plan, 5)


def test_claude_write_mode_has_edit_tools_but_no_shell(tmp_path):
    seen = {}

    def runner(cmd, stdin, cwd, timeout, env):
        seen["cmd"] = cmd
        return subprocess.CompletedProcess(cmd, 0, '{"result": "ok"}', "")

    ClaudeAdapter(runner, binary="claude").run("p", "opus", tmp_path, read_only=False)
    cmd = seen["cmd"]
    assert cmd[cmd.index("--tools") + 1] == "Read,Glob,Grep,Edit,Write"
    assert cmd[cmd.index("--permission-mode") + 1] == "acceptEdits" and "Bash" not in " ".join(cmd)


def test_agy_refuses_to_write(tmp_path):
    calls = []
    r = AntigravityAdapter(lambda *a: calls.append(a), binary="agy").run("p", "", tmp_path, read_only=False)
    assert not r.ok and "read-only" in r.error and calls == []
