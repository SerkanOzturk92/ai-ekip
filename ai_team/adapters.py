"""Subscription adapters: run official CLIs as subprocesses.

Each adapter wraps an official CLI that uses its own login. ai-team never
touches session data (cookies, tokens); the user logs in once in the CLI
itself.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import signal
import subprocess
import tempfile
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Protocol

from .config import data_dir
from .mcp_server import SERVER_NAME as MCP_SERVER_NAME
from .mcp_server import TOOL_NAMES as MEMO_TOOLS
from .mcp_server import server_command

# The Windows command line is limited to ~32k characters. For CLIs that take
# the prompt as an argument, longer prompts are written to a file instead.
MAX_ARG_PROMPT = 24_000

_RATE_LIMIT_HINTS = re.compile(
    r"rate.?limit|usage limit|quota exceeded|out of quota|\b429\b|limit reached|resource.?exhausted|too many requests",
    re.IGNORECASE,
)


@dataclass
class RunResult:
    ok: bool
    text: str = ""
    structured: dict | None = None
    error: str = ""
    rate_limited: bool = False
    duration_s: float = 0.0
    usage: dict = field(default_factory=dict)
    cost_usd: float | None = None  # only when the CLI reports it; never estimated


@dataclass
class Status:
    installed: bool
    logged_in: bool | None  # None = not checked
    detail: str = ""


class Adapter(Protocol):
    name: str
    # True only when the CLI confines file edits to its working directory, so a
    # writing agent stays inside its isolated worktree
    can_write: bool

    def status(self, check_login: bool = False) -> Status: ...

    def quota(self) -> dict[str, float] | None: ...

    def memo_tools(self) -> bool:
        """True when agents on this adapter can call the shared-memo MCP tools."""
        ...

    def run(
        self,
        prompt: str,
        model: str,
        workdir: Path,
        read_only: bool = True,
        schema: dict | None = None,
        timeout_s: int = 900,
        memo_env: dict[str, str] | None = None,
    ) -> RunResult:
        """memo_env: run context for the shared-memo MCP server; None = no memo tools."""
        ...


Runner = Callable[..., subprocess.CompletedProcess]

_PROCESSES: set[subprocess.Popen] = set()
_PROCESS_LOCK = threading.Lock()


def kill_tree(p: subprocess.Popen) -> None:
    """Kill a process and its children (so grandchildren cannot keep pipes open)."""
    if p.poll() is not None:
        return
    if os.name == "nt":
        subprocess.run(["taskkill", "/T", "/F", "/PID", str(p.pid)], capture_output=True)
    else:
        try:
            os.killpg(p.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            p.kill()


def stop_all_processes() -> int:
    """Emergency stop: kill every running agent process."""
    with _PROCESS_LOCK:
        procs = list(_PROCESSES)
    for p in procs:
        kill_tree(p)
    return len(procs)


def _run(cmd: list[str], stdin: str | None, cwd: Path, timeout_s: int,
         env: dict[str, str] | None = None) -> subprocess.CompletedProcess:
    extra = {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP} if os.name == "nt" else {"start_new_session": True}
    p = subprocess.Popen(
        cmd, cwd=str(cwd), stdin=subprocess.PIPE if stdin is not None else subprocess.DEVNULL,
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding="utf-8", errors="replace",
        env={**os.environ, **env} if env else None, **extra,
    )
    with _PROCESS_LOCK:
        _PROCESSES.add(p)
    try:
        out, err = p.communicate(stdin, timeout=timeout_s)
    except subprocess.TimeoutExpired:
        kill_tree(p)
        p.communicate()
        raise
    finally:
        with _PROCESS_LOCK:
            _PROCESSES.discard(p)
    return subprocess.CompletedProcess(cmd, p.returncode, out, err)


def _is_rate_limited(*texts: str | None) -> bool:
    return any(t and _RATE_LIMIT_HINTS.search(t) for t in texts)


def find_json(text: str) -> dict | None:
    """Return the first valid JSON object in a text (including ```json blocks)."""
    block = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", text, re.DOTALL)
    candidates = [block.group(1)] if block else []
    start = text.find("{")
    if start != -1:
        candidates.append(text[start : text.rfind("}") + 1])
    for c in candidates:
        try:
            d = json.loads(c)
            if isinstance(d, dict):
                return d
        except json.JSONDecodeError:
            continue
    return None


class ClaudeAdapter:
    """Claude Code CLI (`claude -p`). The prompt is sent on stdin."""

    name = "claude"
    # --tools without Bash + acceptEdits: edits are auto-accepted only inside the
    # working directory; anything else would need a prompt, which headless mode denies
    can_write = True

    def __init__(self, runner: Runner = _run, binary: str | None = None):
        self._runner = runner
        self._binary = binary or shutil.which("claude")

    def status(self, check_login: bool = False) -> Status:
        if not self._binary:
            return Status(False, None, "claude CLI not found (https://claude.com/claude-code)")
        if not check_login:
            return Status(True, None, self._binary)
        r = self.run("Reply with OK only.", "haiku", Path.cwd(), timeout_s=120)
        return Status(True, r.ok, "logged in" if r.ok else f"test failed: {r.error[:200]}")

    def quota(self) -> dict[str, float] | None:
        return None  # Claude Code does not report remaining quota in headless mode: unknown.

    def memo_tools(self) -> bool:
        return bool(self._binary)  # the MCP server is passed per run with --mcp-config

    def run(self, prompt, model, workdir, read_only=True, schema=None, timeout_s=900, memo_env=None):
        if not self._binary:
            return RunResult(False, error="claude CLI is not installed")
        cmd = [self._binary, "-p", "--output-format", "json", "--no-session-persistence"]
        if model:
            cmd += ["--model", model]
        if read_only:
            cmd += ["--tools", "Read,Glob,Grep"]
        else:  # file edits inside the working directory; still no shell commands
            cmd += ["--tools", "Read,Glob,Grep,Edit,Write", "--permission-mode", "acceptEdits"]
        if schema is not None:
            cmd += ["--json-schema", json.dumps(schema, ensure_ascii=False)]
        if memo_env is not None:
            command, *args = server_command()
            config = {"mcpServers": {MCP_SERVER_NAME: {"command": command, "args": args, "env": memo_env}}}
            cmd += ["--mcp-config", json.dumps(config, ensure_ascii=False), "--strict-mcp-config",
                    "--allowedTools", ",".join(f"mcp__{MCP_SERVER_NAME}__{t}" for t in MEMO_TOOLS)]
        t0 = time.monotonic()
        try:
            p = self._runner(cmd, prompt, Path(workdir), timeout_s, None)
        except subprocess.TimeoutExpired:
            return RunResult(False, error=f"timed out ({timeout_s} s)", duration_s=time.monotonic() - t0)
        except OSError as e:
            return RunResult(False, error=f"could not start claude: {e}", duration_s=time.monotonic() - t0)
        duration = time.monotonic() - t0
        try:
            d = json.loads(p.stdout)
        except json.JSONDecodeError:
            err = (p.stderr or p.stdout or "empty output").strip()
            return RunResult(False, error=err[:2000], rate_limited=_is_rate_limited(p.stderr), duration_s=duration)
        text = str(d.get("result") or "")
        if d.get("is_error") or p.returncode != 0:
            err = text or str(d.get("subtype") or "unknown error")
            # on error, 'result' holds the CLI's message, not model output
            limited = d.get("api_error_status") == 429 or _is_rate_limited(p.stderr, err)
            return RunResult(False, text, error=err[:2000], rate_limited=limited, duration_s=duration)
        structured = d.get("structured_output")
        if schema is not None and not isinstance(structured, dict):
            structured = find_json(text)
        return RunResult(True, text, structured, duration_s=duration,
                         usage=dict(d.get("usage") or {}), cost_usd=d.get("total_cost_usd"))


class AntigravityAdapter:
    """Antigravity CLI (`agy -p`): Gemini and the other models on the Antigravity quota."""

    name = "agy"
    # agy's accept-edits mode also wrote outside its workspace in a test, so agy
    # agents stay read-only (plan mode)
    can_write = False

    def __init__(self, runner: Runner = _run, binary: str | None = None):
        self._runner = runner
        self._binary = binary or shutil.which("agy")
        self._memo_registered: bool | None = None

    def status(self, check_login: bool = False) -> Status:
        if not self._binary:
            return Status(False, None, "agy (Antigravity CLI) not found")
        if not check_login:
            return Status(True, None, self._binary)
        r = self.run("Reply with OK only.", "", Path.cwd(), timeout_s=120)
        return Status(True, r.ok, "logged in" if r.ok else f"test failed: {r.error[:200]}")

    def quota(self) -> dict[str, float] | None:
        """Read remaining percentages from `agy usage`. None when unreadable (unknown)."""
        if not self._binary:
            return None
        try:
            p = self._runner([self._binary, "usage"], None, Path.cwd(), 60, None)
        except (subprocess.TimeoutExpired, OSError):
            return None
        return parse_quota(p.stdout)

    def memo_tools(self) -> bool:
        """The memo server must be registered once in agy's own config (`ai-team mcp install`)."""
        if self._memo_registered is None:
            self._memo_registered = self._is_registered()
        return self._memo_registered

    def _is_registered(self) -> bool:
        if not self._binary:
            return False
        try:
            p = self._runner([self._binary, "mcp", "list"], None, Path.cwd(), 60, None)
        except (subprocess.TimeoutExpired, OSError):
            return False
        return any(line.split()[:1] == [MCP_SERVER_NAME] and "enabled" in line.split()
                   for line in (p.stdout or "").splitlines())

    def register_memo_server(self) -> tuple[bool, str]:
        if not self._binary:
            return False, "agy is not installed"
        p = self._runner([self._binary, "mcp", "add", MCP_SERVER_NAME, *server_command()], None, Path.cwd(), 60, None)
        self._memo_registered = None
        return p.returncode == 0, (p.stdout or p.stderr).strip()

    def unregister_memo_server(self) -> tuple[bool, str]:
        if not self._binary:
            return False, "agy is not installed"
        p = self._runner([self._binary, "mcp", "remove", MCP_SERVER_NAME], None, Path.cwd(), 60, None)
        self._memo_registered = None
        return p.returncode == 0, (p.stdout or p.stderr).strip()

    def run(self, prompt, model, workdir, read_only=True, schema=None, timeout_s=900, memo_env=None):
        if not self._binary:
            return RunResult(False, error="agy is not installed")
        if not read_only:
            return RunResult(False, error="agy agents are read-only in ai-team (edits are not confined to a folder)")
        if schema is not None:
            prompt += (
                "\n\nAnswer ONLY with a single JSON object matching this JSON schema, with no other text:\n"
                + json.dumps(schema, ensure_ascii=False)
            )
        tmp = None
        extra_dirs: list[str] = []
        if len(prompt) > MAX_ARG_PROMPT:
            # The instruction file goes to ai-team's own folder, never into the user's project.
            prompt_dir = data_dir() / "prompts"
            prompt_dir.mkdir(parents=True, exist_ok=True)
            extra_dirs = ["--add-dir", str(prompt_dir)]
            tmp = tempfile.NamedTemporaryFile(
                "w", encoding="utf-8", suffix=".md", prefix="prompt-", dir=prompt_dir, delete=False
            )
            tmp.write(prompt)
            tmp.close()
            prompt = (
                f"Your full instructions are in this file: {tmp.name}\n"
                "Read the whole file first, then carry out the task it describes completely."
            )
        cmd = [self._binary, "--output-format", "json", "--print-timeout", f"{timeout_s}s",
               "--mode", "plan", *extra_dirs]
        if memo_env is not None:
            # session-only allow rules: headless agy auto-denies MCP tools otherwise.
            # The run context reaches the globally registered server through the environment.
            allow = [f"mcp({MCP_SERVER_NAME}/{t})" for t in MEMO_TOOLS]
            cmd += ["--settings", json.dumps({"permissions": {"allow": allow}})]
        if model:
            cmd += ["--model", model]
        cmd += ["-p", prompt]
        t0 = time.monotonic()
        try:
            p = self._runner(cmd, None, Path(workdir), timeout_s + 60, memo_env)
        except subprocess.TimeoutExpired:
            return RunResult(False, error=f"timed out ({timeout_s} s)", duration_s=time.monotonic() - t0)
        except OSError as e:
            return RunResult(False, error=f"could not start agy: {e}", duration_s=time.monotonic() - t0)
        finally:
            if tmp is not None:
                Path(tmp.name).unlink(missing_ok=True)
        duration = time.monotonic() - t0
        d = find_json(p.stdout or "")
        if d is None or "status" not in d:
            err = (p.stderr or p.stdout or "empty output").strip()
            return RunResult(False, error=err[:2000], rate_limited=_is_rate_limited(p.stderr), duration_s=duration)
        text = str(d.get("response") or "")
        denied = [a.get("action", "?") for a in d.get("denied_actions") or [] if isinstance(a, dict)]
        if not text.strip() and denied:
            # a denied action ends agy's headless turn without output
            return RunResult(False, error=f"the agent tried an action that is not allowed here: {', '.join(denied)}",
                             duration_s=duration)
        if d.get("status") != "SUCCESS":
            err = f"{d.get('status')}: {d.get('error') or text}"
            limited = _is_rate_limited(p.stderr, str(d.get("error") or ""))
            return RunResult(False, text, error=err[:2000], rate_limited=limited, duration_s=duration)
        structured = find_json(text) if schema is not None else None
        return RunResult(True, text, structured, duration_s=duration, usage=dict(d.get("usage") or {}))


def parse_quota(text: str) -> dict[str, float] | None:
    """`agy usage` lines: <group>\\t<window>\\t<percent>%\\t<reset time>.

    Returns group -> lowest remaining percentage (the smaller of weekly and 5-hour).
    """
    result: dict[str, float] = {}
    for line in text.splitlines():
        parts = [x.strip() for x in line.split("\t")]
        if len(parts) < 3 or not parts[2].endswith("%"):
            continue
        try:
            percent = float(parts[2].rstrip("%"))
        except ValueError:
            continue
        result[parts[0]] = min(percent, result.get(parts[0], 100.0))
    return result or None


def agy_quota_group(model: str) -> str:
    return "Gemini Models" if model.startswith("gemini") or not model else "Claude and GPT models"


class CodexAdapter:
    """OpenAI Codex CLI. Not tested yet because it is not installed on the development machine."""

    name = "codex"
    supported = False
    can_write = False

    def __init__(self, binary: str | None = None):
        self._binary = binary or shutil.which("codex")

    def status(self, check_login: bool = False) -> Status:
        if not self._binary:
            return Status(False, None, "codex CLI not found")
        return Status(True, None, "installed, but the adapter is not tested yet")

    def quota(self):
        return None

    def memo_tools(self) -> bool:
        return False

    def run(self, prompt, model, workdir, read_only=True, schema=None, timeout_s=900, memo_env=None):
        return RunResult(False, error="The Codex adapter is not supported yet (untested).")


def default_adapters() -> dict[str, Adapter]:
    return {"claude": ClaudeAdapter(), "agy": AntigravityAdapter(), "codex": CodexAdapter()}
