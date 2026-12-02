from __future__ import annotations

from ai_team.adapters import RunResult
from ai_team.orchestrator import Orchestrator
from ai_team.router import Router

from .conftest import FakeAdapter

SYNTHESIS = "You are the team lead."


def _plan(*tasks):
    return {"summary": "test plan", "tasks": list(tasks)}


def _t(id, worker, deps=(), capability="code"):
    return {"id": id, "title": id, "role": f"role-{id}", "capability": capability, "worker": worker,
            "depends_on": list(deps), "instructions": f"{id} instructions"}


def _setup(config, store, plan, x_behaviour=None, y_behaviour=None, delay=0.0):
    def leader_or(behaviour):
        def respond(prompt, model, schema):
            if schema is not None:
                return RunResult(True, "{}", plan)
            if prompt.startswith(SYNTHESIS):
                return RunResult(True, "# Final report\n" + prompt[-200:])
            return behaviour(prompt, model, schema) if behaviour else RunResult(True, f"{model} output")
        return respond

    x = FakeAdapter("x", leader_or(x_behaviour), delay=delay)
    y = FakeAdapter("y", leader_or(y_behaviour), delay=delay)
    adapters = {"x": x, "y": y}
    orch = Orchestrator(config, adapters, store, Router(config, adapters), notify=lambda m: None)
    orch.skills = {}
    return orch, x, y


def _task_calls(*adapters):
    return [c for a in adapters for c in a.calls if c["schema"] is None and "YOUR TASK" in c["prompt"]]


def test_parallel_and_dependent_tasks_produce_a_report(config, store):
    plan = _plan(_t("analysis", "b", capability="analysis"), _t("code", "a"), _t("review", "b", ["analysis", "code"]))
    orch, x, y = _setup(config, store, plan, delay=0.2)
    summary = orch.run("job")
    assert summary.status == "completed"
    assert summary.report_path.read_text(encoding="utf-8").startswith("# Final report")
    calls = _task_calls(x, y)
    assert len(calls) == 3
    review = next(c for c in calls if "YOUR TASK (review)" in c["prompt"])
    assert "B output" in review["prompt"] and "A output" in review["prompt"]
    assert all(c["read_only"] for a in (x, y) for c in a.calls)
    kinds = [e["kind"] for e in store.events(summary.run_id)]
    assert "plan" in kinds and kinds.count("model_selection") == 3 and kinds[-1] == "report"


def test_independent_tasks_really_run_in_parallel(config, store):
    orch, x, _ = _setup(config, store, _plan(_t("k1", "a"), _t("k2", "a"), _t("k3", "a")), delay=0.3)
    assert orch.run("job").status == "completed"
    assert x.max_concurrent >= 2


def test_rate_limit_falls_back_to_next_worker(config, store):
    limited = lambda p, m, s: RunResult(False, error="usage limit reached", rate_limited=True)
    orch, x, y = _setup(config, store, _plan(_t("code", "a")), x_behaviour=limited)
    summary = orch.run("job")
    assert summary.status == "completed"
    task = store.tasks(summary.run_id)[0]
    assert task["worker"] == "b" and task["attempt"] == 2
    assert not orch.router.is_available("a")


def test_failed_dependency_skips_dependents_and_run_is_partial(config, store):
    plan = _plan(_t("analysis", "b", capability="analysis"), _t("code", "a", ["analysis"]), _t("independent", "a"))
    fail_analysis = lambda p, m, s: (RunResult(False, error="crashed") if "YOUR TASK (analysis)" in p
                                     else RunResult(True, f"{m} output"))
    orch, x, _ = _setup(config, store, plan, x_behaviour=fail_analysis, y_behaviour=fail_analysis)
    summary = orch.run("job")
    assert summary.task_statuses == {"analysis": "failed", "code": "skipped", "independent": "done"}
    assert summary.status == "partial"
    synthesis = [c["prompt"] for c in x.calls if c["prompt"].startswith(SYNTHESIS)]
    assert "not completed" in synthesis[0]


def test_memo_is_stored_as_draft_and_shared_with_next_agent(config, store):
    analysis = lambda p, m, s: RunResult(True, "findings\n\n## MEMO\n- The database is PostgreSQL")
    orch, x, _ = _setup(config, store, _plan(_t("analysis", "b", capability="analysis"), _t("code", "a", ["analysis"])),
                        y_behaviour=analysis)
    summary = orch.run("job")
    assert [m["content"] for m in store.memos("draft", run=summary.run_id)] == ["The database is PostgreSQL"]
    code_prompt = next(c["prompt"] for c in x.calls if "YOUR TASK (code)" in c["prompt"])
    assert "Draft notes" in code_prompt and "The database is PostgreSQL" in code_prompt


def test_rejected_plan_does_not_run(config, store):
    orch, x, _ = _setup(config, store, _plan(_t("code", "a")))
    assert orch.run("job", approve=lambda p: False).status == "rejected"
    assert all(c["schema"] is not None for c in x.calls)  # planning call only


def test_invalid_plan_is_fixed_once(config, store):
    good = _plan(_t("code", "a"))
    bad = _plan(_t("a", "a", ["b"]), _t("b", "a", ["a"]))
    count = {"n": 0}

    def respond(prompt, model, schema):
        if schema is not None:
            count["n"] += 1
            return RunResult(True, "{}", bad if count["n"] == 1 else good)
        return RunResult(True, "output")

    orch, x, _ = _setup(config, store, good)
    x.respond = respond
    assert orch.run("job").status == "completed"
    assert count["n"] == 2
    assert "Cyclic" in [c for c in x.calls if c["schema"]][1]["prompt"]


def test_failed_synthesis_keeps_raw_outputs(config, store):
    orch, x, y = _setup(config, store, _plan(_t("code", "a")))
    for a in (x, y):
        a.respond = (lambda old: lambda p, m, s: RunResult(False, error="crashed")
                     if p.startswith(SYNTHESIS) else old(p, m, s))(a.respond)
    summary = orch.run("job")
    assert summary.status == "partial"
    text = summary.report_path.read_text(encoding="utf-8")
    assert "Raw agent outputs" in text and "A output" in text


def test_adapter_exception_falls_back_to_next_worker(config, store):
    def explode(p, m, s):
        raise OSError("WinError 206")

    orch, _, _ = _setup(config, store, _plan(_t("code", "a")), x_behaviour=explode)
    summary = orch.run("job")
    assert summary.status == "completed"
    assert store.tasks(summary.run_id)[0]["worker"] == "b"


def test_memo_tools_get_run_context_and_prompt(config, store, monkeypatch):
    monkeypatch.setattr(Orchestrator, "memo_health_check", staticmethod(lambda: (True, "ok")))
    orch, x, y = _setup(config, store, _plan(_t("code", "a"), _t("analysis", "b", capability="analysis")))
    x.memo = True  # x supports the memo tools, y does not
    summary = orch.run("job")
    assert summary.status == "completed"
    code = next(c for c in _task_calls(x) if "YOUR TASK (code)" in c["prompt"])
    env = code["memo_env"]
    assert env["AI_TEAM_RUN_ID"] == summary.run_id and env["AI_TEAM_TASK_ID"] == "code" and env["AI_TEAM_WORKER_ID"] == "a"
    assert env["AI_TEAM_HOME"] == str(store.root.resolve())
    assert "memo_write" in code["prompt"] and "## MEMO' heading" not in code["prompt"]
    analysis = next(c for c in _task_calls(y) if "YOUR TASK (analysis)" in c["prompt"])
    assert analysis["memo_env"] is None and "'## MEMO' heading" in analysis["prompt"]
    leader_calls = [c for c in x.calls if c["schema"] is not None or c["prompt"].startswith(SYNTHESIS)]
    assert all(c["memo_env"] is None for c in leader_calls)


def test_memo_section_does_not_duplicate_notes_written_via_mcp(config, store):
    def respond(p, m, s):
        rid = store.list_runs(1)[0]["id"]
        store.add_memo("Uses PostgreSQL", "draft", rid, "code", "a")  # as if written through MCP
        return RunResult(True, "done\n\n## MEMO\n- Uses PostgreSQL\n- Has no cache")

    orch, x, _ = _setup(config, store, _plan(_t("code", "a")), x_behaviour=respond)
    summary = orch.run("job")
    assert sorted(m["content"] for m in store.memos(run=summary.run_id)) == ["Has no cache", "Uses PostgreSQL"]


def test_broken_memo_server_falls_back_to_memo_section(config, store, monkeypatch):
    monkeypatch.setattr(Orchestrator, "memo_health_check", staticmethod(lambda: (False, "boom")))
    orch, x, _ = _setup(config, store, _plan(_t("code", "a")))
    x.memo = True
    messages = []
    orch.notify = messages.append
    assert orch.run("job").status == "completed"
    code = next(c for c in _task_calls(x) if "YOUR TASK (code)" in c["prompt"])
    assert code["memo_env"] is None and "'## MEMO' heading" in code["prompt"]
    assert any("Shared-memo tools disabled: boom" in m for m in messages)


def test_live_progress_shows_status_lines_and_new_notes(config, store):
    def slow_with_note(p, m, s):
        rid = store.list_runs(1)[0]["id"]
        store.add_memo("Found the save system", "draft", rid, "code", "a")  # as if written through MCP
        import time
        time.sleep(0.8)
        return RunResult(True, "done")

    orch, x, _ = _setup(config, store, _plan(_t("code", "a"), _t("review", "b", ["code"])), x_behaviour=slow_with_note)
    orch.heartbeat_s = 0.3
    messages = []
    orch.notify = messages.append
    assert orch.run("job").status == "completed"
    assert any(m.startswith("⏳ working: code (") and "waiting: review" in m for m in messages)
    assert any("📝 code: Found the save system" in m for m in messages)


def test_leader_calls_show_a_heartbeat(config, store):
    def slow_plan(p, m, s):
        import time
        time.sleep(0.8)
        return RunResult(True, "{}", _plan(_t("code", "a")))

    orch, x, _ = _setup(config, store, _plan(_t("code", "a")))
    x.respond = lambda p, m, s: slow_plan(p, m, s) if s is not None else RunResult(True, "out")
    orch.heartbeat_s = 0.3
    messages = []
    orch.notify = messages.append
    orch.run("job")
    assert any(m.strip().startswith("⏳ leader planning ·") for m in messages)
