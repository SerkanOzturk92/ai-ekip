from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

from ai_team.adapters import AntigravityAdapter, ClaudeAdapter, _run, parse_quota
from ai_team.config import ConfigError, load_config, parse_config
from ai_team.plan import PlanError, parse_plan
from ai_team.router import Router
from ai_team.skills import discover_skills, parse_frontmatter
from ai_team.store import extract_memos

from .conftest import CONFIG, FakeAdapter


def _t(id, deps=(), capability="code", worker="a"):
    return {"id": id, "title": id, "role": "r", "capability": capability, "worker": worker,
            "depends_on": list(deps), "instructions": "do it"}


def _copy(d):
    return json.loads(json.dumps(d))


# --- config -------------------------------------------------------------------
def test_builtin_config_is_valid():
    config = load_config(Path(__file__).parents[1] / "ai_team" / "default_team.toml")
    assert config.leader == "claude-opus"
    assert "agy-gemini-high" in config.workers


def test_unknown_capability_is_rejected():
    raw = _copy(CONFIG)
    raw["worker"][0]["strengths"]["flying"] = 1
    with pytest.raises(ConfigError):
        parse_config(raw)


def test_undefined_leader_is_rejected():
    raw = _copy(CONFIG)
    raw["leader"]["worker"] = "nobody"
    with pytest.raises(ConfigError):
        parse_config(raw)


def test_zero_attempts_is_rejected():
    raw = _copy(CONFIG)
    raw["limits"]["max_attempts"] = 0
    with pytest.raises(ConfigError):
        parse_config(raw)


def test_unreadable_config_becomes_config_error(tmp_path):
    bad = tmp_path / "team.toml"
    bad.write_text("this is = = not toml", encoding="utf-8")
    with pytest.raises(ConfigError):
        load_config(bad)


# --- plan ---------------------------------------------------------------------
def test_plan_layers_parallel_and_sequential():
    plan = parse_plan({"summary": "s", "tasks": [_t("a1"), _t("a2"), _t("b", ["a1", "a2"])]}, 5)
    assert plan.layers() == [["a1", "a2"], ["b"]]


@pytest.mark.parametrize("tasks,message", [
    ([_t("a", ["b"]), _t("b", ["a"])], "Cyclic"),
    ([_t("a", ["missing"])], "unknown dependency"),
    ([_t("a", ["a"])], "itself"),
    ([_t("a"), _t("a")], "Duplicate"),
    ([_t("A"), _t("a")], "Duplicate"),  # same output file on Windows
    ([], "empty"),
    ([_t("a", capability="dancing")], "capability"),
    ([_t(f"t{i}") for i in range(6)], "limit"),
    ([{**_t("a"), "depends_on": "b"}], "must be a list"),
])
def test_invalid_plans(tasks, message):
    with pytest.raises(PlanError, match=message):
        parse_plan({"summary": "", "tasks": tasks}, 5)


# --- router -------------------------------------------------------------------
def test_router_scores_and_preference(config):
    router = Router(config, {"x": FakeAdapter("x"), "y": FakeAdapter("y")})
    assert [w.id for w in router.rank("analysis")] == ["b", "a", "lead"]
    order, why = router.select("code", "b")
    assert [w.id for w in order] == ["b", "a"] and "chosen by leader" in why


def test_router_drops_missing_cli_and_low_quota(config):
    router = Router(config, {"x": FakeAdapter("x", installed=False), "y": FakeAdapter("y", quota={"y": 5.0})})
    assert router.rank("code") == []
    assert "low quota" in router.states["b"].reason


def test_unknown_quota_does_not_exclude(config):
    router = Router(config, {"x": FakeAdapter("x", quota=None), "y": FakeAdapter("y")})
    assert router.states["a"].available and router.states["a"].quota_percent is None


def test_exclude_removes_rate_limited_worker(config):
    router = Router(config, {"x": FakeAdapter("x"), "y": FakeAdapter("y")})
    router.exclude("a", "rate limited")
    assert [w.id for w in router.rank("code")] == ["b", "lead"]


# --- adapter parsing (no real CLI is called) -------------------------------------
def _cp(stdout="", stderr="", rc=0):
    return subprocess.CompletedProcess([], rc, stdout, stderr)


def test_claude_adapter_structured_output_and_flags(tmp_path):
    seen = {}

    def runner(cmd, stdin, cwd, timeout, env=None):
        seen.update(cmd=cmd, stdin=stdin)
        return _cp(json.dumps({"is_error": False, "result": "{}", "structured_output": {"x": 1},
                               "total_cost_usd": 0.01, "usage": {"output_tokens": 3}}))

    r = ClaudeAdapter(runner, binary="claude").run("hello", "opus", tmp_path, schema={"type": "object"})
    assert r.ok and r.structured == {"x": 1} and r.cost_usd == 0.01
    assert seen["stdin"] == "hello"  # prompt goes over stdin
    assert "--tools" in seen["cmd"] and "Read,Glob,Grep" in seen["cmd"]


def test_claude_adapter_detects_rate_limit(tmp_path):
    runner = lambda *a: _cp(json.dumps({"is_error": True, "result": "Usage limit reached", "api_error_status": 429}))
    r = ClaudeAdapter(runner, binary="claude").run("p", "opus", tmp_path)
    assert not r.ok and r.rate_limited


def test_429_in_model_text_is_not_a_rate_limit(tmp_path):
    runner = lambda *a: _cp(json.dumps({"is_error": False, "result": "I reviewed the HTTP 429 and quota handling"}))
    r = ClaudeAdapter(runner, binary="claude").run("p", "opus", tmp_path)
    assert r.ok and not r.rate_limited


def test_missing_binary_oserror_becomes_failed_result(tmp_path):
    def runner(*a):
        raise FileNotFoundError("missing")
    assert not ClaudeAdapter(runner, binary="claude").run("p", "", tmp_path).ok
    assert not AntigravityAdapter(runner, binary="agy").run("p", "", tmp_path).ok


def test_agy_adapter_success_and_plan_mode(tmp_path):
    seen = {}

    def runner(cmd, stdin, cwd, timeout, env=None):
        seen["cmd"] = cmd
        return _cp('{"status":"SUCCESS","response":"answer","usage":{"total_tokens":5}}')

    r = AntigravityAdapter(runner, binary="agy").run("p", "gemini-4-neon-high", tmp_path)
    assert r.ok and r.text == "answer"
    assert seen["cmd"][seen["cmd"].index("--mode") + 1] == "plan"
    assert seen["cmd"][-2:] == ["-p", "p"]


def test_agy_long_prompt_goes_to_own_folder_and_is_deleted(tmp_path, monkeypatch):
    monkeypatch.setenv("AI_TEAM_HOME", str(tmp_path / "home"))
    seen = {}

    def runner(cmd, stdin, cwd, timeout, env=None):
        path = cmd[-1].split("in this file: ")[1].split("\n")[0]
        seen.update(content=Path(path).read_text(encoding="utf-8"), path=path, cmd=cmd)
        return _cp('{"status":"SUCCESS","response":"ok"}')

    long_prompt = "x" * 30_000
    assert AntigravityAdapter(runner, binary="agy").run(long_prompt, "", tmp_path / "project").ok
    assert seen["content"] == long_prompt and not Path(seen["path"]).exists()
    assert Path(seen["path"]).parent == tmp_path / "home" / "prompts"  # never inside the project
    assert "--add-dir" in seen["cmd"]


def test_timeout_kills_process_tree(tmp_path):
    with pytest.raises(subprocess.TimeoutExpired):
        _run([sys.executable, "-c", "import time; time.sleep(30)"], None, tmp_path, 1)


def test_parse_quota():
    text = ("Gemini Models\tWeekly Limit Remaining\t70%\t2026\n"
            "Gemini Models\tFive Hour Limit Remaining\t87%\t2026\n"
            "Claude and GPT models\tWeekly Limit Remaining\t100%\t1970\n")
    assert parse_quota(text) == {"Gemini Models": 70.0, "Claude and GPT models": 100.0}
    assert parse_quota("nonsense") is None


# --- memo and skills ------------------------------------------------------------
def test_extract_memos():
    text = "Report...\n\n## MEMO\n- The project uses Next.js 15\n* There is no API layer\nplain line\n"
    assert extract_memos(text) == ["The project uses Next.js 15", "There is no API layer"]
    assert extract_memos("no memo") == []


def test_skills_discovered_and_earlier_dir_wins(tmp_path):
    for root, desc in (("d1", "first"), ("d2", "second")):
        d = tmp_path / root / "example"
        d.mkdir(parents=True)
        (d / "SKILL.md").write_text(f"---\nname: example\ndescription: {desc}\n---\nbody", encoding="utf-8")
    skills = discover_skills([tmp_path / "d1", tmp_path / "d2", tmp_path / "missing"])
    assert skills["example"].description == "first"
    assert parse_frontmatter("body") == {}


def test_memo_lifecycle(store):
    rid = store.create_run("job", None)
    mid = store.add_memo("note", "draft", rid)
    assert [m["content"] for m in store.memos("draft", run=rid)] == ["note"]
    assert store.set_memo_status(mid, "approved")
    assert store.memos("draft") == [] and len(store.memos("approved")) == 1
    assert not store.set_memo_status(9999, "approved")


# --- shared-memo MCP wiring in adapters ------------------------------------------
MEMO_ENV = {"AI_TEAM_HOME": "h", "AI_TEAM_RUN_ID": "r1", "AI_TEAM_TASK_ID": "t1",
            "AI_TEAM_WORKER_ID": "w1", "AI_TEAM_SKILL_DIRS": ""}


def test_claude_gets_per_run_mcp_config_and_allowed_tools(tmp_path):
    seen = {}

    def runner(cmd, stdin, cwd, timeout, env=None):
        seen["cmd"] = cmd
        return _cp(json.dumps({"is_error": False, "result": "ok"}))

    assert ClaudeAdapter(runner, binary="claude").run("p", "opus", tmp_path, memo_env=MEMO_ENV).ok
    cmd = seen["cmd"]
    config = json.loads(cmd[cmd.index("--mcp-config") + 1])
    server = config["mcpServers"]["ai-team"]
    assert server["args"][-1] == "ai_team.mcp_server" and server["env"]["AI_TEAM_RUN_ID"] == "r1"
    assert "--strict-mcp-config" in cmd
    allowed = cmd[cmd.index("--allowedTools") + 1].split(",")
    assert "mcp__ai-team__memo_write" in allowed and "mcp__ai-team__memo_read" in allowed
    assert cmd[cmd.index("--tools") + 1] == "Read,Glob,Grep"  # still read-only


def test_claude_without_memo_env_has_no_mcp(tmp_path):
    seen = {}

    def runner(cmd, stdin, cwd, timeout, env=None):
        seen["cmd"] = cmd
        return _cp(json.dumps({"is_error": False, "result": "ok"}))

    ClaudeAdapter(runner, binary="claude").run("p", "opus", tmp_path)
    assert "--mcp-config" not in seen["cmd"]


def test_agy_passes_context_by_env_and_session_allow_rules(tmp_path):
    seen = {}

    def runner(cmd, stdin, cwd, timeout, env=None):
        seen.update(cmd=cmd, env=env)
        return _cp('{"status":"SUCCESS","response":"ok"}')

    assert AntigravityAdapter(runner, binary="agy").run("p", "m", tmp_path, memo_env=MEMO_ENV).ok
    cmd = seen["cmd"]
    settings = json.loads(cmd[cmd.index("--settings") + 1])
    assert "mcp(ai-team/memo_write)" in settings["permissions"]["allow"]
    assert seen["env"]["AI_TEAM_TASK_ID"] == "t1"
    assert cmd[cmd.index("--mode") + 1] == "plan"


def test_agy_denied_action_with_empty_output_is_a_clear_failure(tmp_path):
    runner = lambda *a: _cp('{"status":"SUCCESS","response":"",'
                            '"denied_actions":[{"action":"write_file","display_name":"Edit"}]}')
    r = AntigravityAdapter(runner, binary="agy").run("p", "m", tmp_path)
    assert not r.ok and "write_file" in r.error


def test_agy_memo_tools_detects_registration(tmp_path):
    listing = ("NAME     TYPE   STATUS   COMMAND/URL\n"
               "ai-team  stdio  enabled  python -m ai_team.mcp_server\n")
    assert AntigravityAdapter(lambda *a: _cp(listing), binary="agy").memo_tools()
    assert not AntigravityAdapter(lambda *a: _cp(listing.replace("enabled", "disabled")), binary="agy").memo_tools()
    assert not AntigravityAdapter(lambda *a: _cp("NAME TYPE\n"), binary="agy").memo_tools()


def test_version_flag(capsys):
    from ai_team import __version__
    from ai_team.cli import main
    with pytest.raises(SystemExit):
        main(["--version"])
    assert capsys.readouterr().out.strip() == f"ai-team {__version__}"
