"""Interactive mode: what `ai-team` (no command) and the desktop shortcut start.

A loop that shows the team's status, asks for a job, runs it with plan
approval, opens the report and waits for the next job.
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Callable

from . import __version__
from .adapters import default_adapters
from .config import data_dir, load_config
from .orchestrator import Orchestrator, TeamError
from .plan import Plan
from .router import Router
from .store import Store
from . import workspace

HELP = """Commands:
  /memo            list draft notes waiting for approval
  /approve 3 4     approve notes (or: /approve all)
  /reject 5        reject notes
  /history         recent runs
  /project PATH    set the project folder the agents may read (/project - to clear)
  /write on|off    allow code changes (needs a git repository as the project); off by default
  /changes         code changes waiting for your decision
  /diff 7          show a change's diff
  /apply 7         apply a change to the project (not committed)
  /discard 7       reject a change
  /help            this help
  /quit            exit
Anything else is a job for the team."""


def _clean_path(text: str) -> str:
    """Paths dragged into a terminal arrive quoted."""
    return text.strip().strip('"').strip("'").strip()


def _opener() -> Callable[[Path], None] | None:
    """The platform's file opener, or None when there is none (e.g. a server without a desktop)."""
    if hasattr(os, "startfile"):
        return os.startfile  # type: ignore[attr-defined]
    for tool in ("open", "xdg-open"):  # macOS, desktop Linux
        if shutil.which(tool):
            return lambda path, tool=tool: subprocess.Popen(
                [tool, str(path)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return None


class Session:
    def __init__(self, ask: Callable[[str], str] = input, say: Callable[[str], None] = print,
                 open_file: Callable[[Path], None] | None = None, config_path: Path | None = None):
        self.ask = ask
        self.say = say
        self.open_file = open_file if open_file is not None else _opener()
        self.config = load_config(config_path)
        self.adapters = default_adapters()
        self.store = Store(data_dir())
        self.project: str | None = None
        self.write = False

    def banner(self) -> None:
        router = Router(self.config, self.adapters)
        ready = [s for s in router.states.values() if s.available]
        self.say("━" * 60)
        self.say(f"  🤝 ai-team {__version__} — your AI subscriptions as one team")
        self.say("━" * 60)
        for s in router.states.values():
            quota = "" if s.quota_percent is None else f" · {s.quota_percent:.0f}% quota left"
            self.say(f"  {'✅' if s.available else '❌'} {s.worker.label}{quota}"
                     + ("" if s.available else f" — {s.reason}"))
        if not ready:
            self.say("\n  No worker is ready. Install and log in to a CLI (claude or agy), then run: ai-team doctor")
        drafts = len(self.store.memos("draft"))
        if drafts:
            self.say(f"\n  📝 {drafts} draft note(s) waiting for approval: /memo")
        self.say("\n  Type a job for the team, or /help. Write in any language; agents answer in it.")

    def loop(self) -> None:
        self.banner()
        while True:
            try:
                where = f" [{Path(self.project).name}{' ✏' if self.write else ''}]" if self.project else (
                    " [✏]" if self.write else "")
                line = self.ask(f"\nai-team{where}> ").strip()
            except (EOFError, KeyboardInterrupt):
                self.say("")
                return
            if not line:
                continue
            if line.startswith("/"):
                if self.command(line) is False:
                    return
                continue
            try:
                self.run_job(line)
            except EOFError:  # input closed at a follow-up prompt: end the session cleanly
                self.say("")
                return

    def command(self, line: str) -> bool | None:
        cmd, _, rest = line.partition(" ")
        cmd = cmd.lower()
        if cmd in ("/quit", "/exit", "/q"):
            return False
        if cmd == "/help":
            self.say(HELP)
        elif cmd == "/memo":
            drafts = self.store.memos("draft")
            if not drafts:
                self.say("No draft notes.")
            for m in drafts:
                self.say(f"#{m['id']:<4} {m['content']}  ({m['source_worker'] or 'user'})")
        elif cmd in ("/approve", "/reject"):
            status = "approved" if cmd == "/approve" else "rejected"
            if rest.strip().lower() == "all":
                ids = [m["id"] for m in self.store.memos("draft")]
            else:
                try:
                    ids = [int(x) for x in rest.replace(",", " ").split()]
                except ValueError:
                    self.say("Usage: /approve 3 4   or   /approve all")
                    return None
            done = sum(self.store.set_memo_status(i, status) for i in ids)
            self.say(f"{done} note(s) {status}.")
        elif cmd == "/write":
            value = rest.strip().lower()
            if value in ("on", "1", "yes", "açık", "acik"):
                self.write = True
                self.say("Code changes allowed. Writing agents work in an isolated git worktree; nothing reaches "
                         "the project until you /apply it.")
                if self.project and not workspace.is_git_repo(self.project):
                    self.say(f"   ⚠ {self.project} is not the root of a git repository: this project stays read-only.")
            elif value in ("off", "0", "no", "kapalı", "kapali"):
                self.write = False
                self.say("Agents are read-only.")
            else:
                self.say(f"Code changes are {'on' if self.write else 'off'}. Usage: /write on | /write off")
        elif cmd == "/changes":
            rows = self.store.changes("proposed")
            if not rows:
                self.say("No code changes waiting.")
            for c in rows:
                self.say(workspace.describe_change(c))
        elif cmd in ("/diff", "/apply", "/discard"):
            try:
                cid = int(rest.strip().lstrip("#"))
            except ValueError:
                self.say(f"Usage: {cmd} 7")
                return None
            self.change_action(cmd, cid)
        elif cmd == "/history":
            for r in self.store.list_runs(10):
                self.say(f"{r['id']}  {r['status']:10} {r['request'][:60]}")
        elif cmd == "/project":
            path = _clean_path(rest)
            if path in ("", "-"):
                self.project = None
                self.say("No project folder.")
            elif Path(path).is_dir():
                self.project = str(Path(path).resolve())
                self.say(f"Project folder: {self.project}")
            else:
                self.say(f"Folder not found: {path}")
        else:
            self.say(f"Unknown command {cmd}. Type /help.")
        return None

    def run_job(self, request: str) -> None:
        if self.project is None:
            answer = _clean_path(self.ask("Project folder the agents may read (Enter = none, or drag a folder here): "))
            if answer:
                if not Path(answer).is_dir():
                    self.say(f"Folder not found: {answer}")
                    return
                self.project = str(Path(answer).resolve())
        writes = self.write and bool(self.project) and workspace.is_git_repo(self.project)
        if self.write and not writes:
            self.say("   ⚠ Code changes need a project folder that is the root of a git repository; "
                     "this job runs read-only.")
        orch = Orchestrator(self.config, self.adapters, self.store, allow_writes=writes)

        def approve(plan: Plan) -> bool:
            from .cli import format_plan
            self.say("\n" + format_plan(plan, orch.router) + "\n")
            try:
                answer = self.ask("Start with this plan? [y/N] ")
            except EOFError:  # input closed: the plan is not approved (recorded as rejected, not failed)
                return False
            return answer.strip().lower() in ("y", "yes", "e", "evet")

        try:
            summary = orch.run(request, self.project, approve)
        except KeyboardInterrupt:
            self.say("\n⛔ Stopped. All agents were stopped; the run was recorded as 'cancelled'.")
            return
        except TeamError as e:
            self.say(f"\n✖ {e}")
            return
        if summary.status == "rejected":
            self.say("Plan rejected. Rephrase the job to get a new plan.")
            return
        self.say(f"\nRun {summary.run_id}: {summary.status}")
        drafts = self.store.memos("draft", run=summary.run_id)
        if drafts:
            self.say(f"📝 {len(drafts)} new draft note(s): /memo, then /approve")
        for cid in summary.changes:
            self.review_change(cid)
        if summary.report_path:
            self.say(f"Report: {summary.report_path}")
            if self.open_file is not None and self.ask("Open the report? [Y/n] ").strip().lower() not in (
                    "n", "no", "h", "hayir", "hayır"):
                self.open_file(summary.report_path)


    def review_change(self, cid: int) -> None:
        """Ask about one proposed change: apply, show the diff, or keep it for later."""
        c = self.store.get_change(cid)
        self.say("\n✏ Proposed code change:\n  " + workspace.describe_change(c))
        while True:
            answer = self.ask("Apply it to the project? [y = apply / d = show diff / n = not now] ").strip().lower()
            if answer in ("d", "diff"):
                self.change_action("/diff", cid)
                continue
            if answer in ("y", "yes", "e", "evet"):
                self.change_action("/apply", cid)
            else:
                self.say(f"Kept for later: /apply {cid} or /discard {cid}")
            return

    def change_action(self, cmd: str, cid: int) -> None:
        c = self.store.get_change(cid)
        if c is None:
            self.say(f"Change #{cid} not found.")
        elif cmd == "/diff":
            self.say(Path(c["patch_path"]).read_text(encoding="utf-8", errors="replace"))
        elif cmd == "/discard":
            ok = workspace.reject_change(self.store, cid)
            self.say(f"Change #{cid} rejected." if ok else f"Change #{cid} is already {c['status']}.")
        else:
            try:
                self.say("✔ " + workspace.apply_change(self.store, cid))
            except workspace.WorkspaceError as e:
                self.say(f"✖ {e}")


def main(config_path: Path | None = None) -> int:
    for stream in (sys.stdin, sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    try:
        session = Session(config_path=config_path)
    except Exception as e:
        print(f"ai-team could not start: {e}")
        input("Press Enter to close.")
        return 1
    try:
        session.loop()
    finally:
        session.store.close()
    return 0
