"""Orchestrator: the leader plans, the scheduler runs agents in parallel or in sequence,
and the leader synthesises the results."""
from __future__ import annotations

import os
import time
from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, wait
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from . import prompts
from .adapters import Adapter, RunResult, stop_all_processes
from .config import TeamConfig, Worker
from .plan import PLAN_SCHEMA, Plan, PlanError, Task, parse_plan
from .router import Router
from .skills import Skill, discover_skills
from .store import Store, extract_memos, now

Notify = Callable[[str], None]


class TeamError(RuntimeError):
    pass


@dataclass
class RunSummary:
    run_id: str
    status: str  # completed | partial | failed | cancelled | rejected
    report_path: Path | None
    task_statuses: dict[str, str]


class Orchestrator:
    def __init__(self, config: TeamConfig, adapters: dict[str, Adapter], store: Store,
                 router: Router | None = None, notify: Notify = print):
        self.config = config
        self.adapters = adapters
        self.store = store
        self.router = router or Router(config, adapters)
        self.notify = notify
        self.skills: dict[str, Skill] = discover_skills(config.skill_dirs)
        self._memo_server_ok: bool | None = None
        self.heartbeat_s = 20.0  # how often a status line is shown while agents work
        self._task_worker: dict[str, str] = {}  # task id -> label of the worker running it now
        self._last_memo_id = 0

    # ------------------------------------------------------------------ main flow
    def run(self, request: str, project: str | None = None,
            approve: Callable[[Plan], bool] = lambda p: True) -> RunSummary:
        run_id = self.store.create_run(request, project)
        try:
            plan = self.plan(run_id, request, project)
            if not approve(plan):
                self.store.update_run(run_id, status="rejected", finished_at=now())
                self.store.event(run_id, "plan_rejected")
                return RunSummary(run_id, "rejected", None, {})
            self.store.event(run_id, "plan_approved")
            return self.execute(run_id, request, plan, project)
        except KeyboardInterrupt:
            self.store.update_run(run_id, status="cancelled", finished_at=now())
            self.store.event(run_id, "cancelled", reason="stopped by user")
            raise
        except Exception as e:
            self.store.update_run(run_id, status="failed", finished_at=now())
            self.store.event(run_id, "error", message=str(e))
            raise

    # ------------------------------------------------------------------ planning
    def _run_leader(self, run_id: str, prompt: str, schema: dict | None, stage: str) -> tuple[RunResult, Worker]:
        leaders = self.router.leader_order()
        if not leaders:
            raise TeamError("No usable leader model (check with: ai-team doctor).")
        last_error = ""
        for leader in leaders:
            self.notify(f"🧭 Leader ({leader.label}) {stage}...")
            r = self._with_heartbeat(f"leader {stage}",
                                     lambda: self._safe_run(leader, prompt, self.store.run_dir(run_id), schema))
            self.store.event(run_id, f"leader_{stage}", worker=leader.id, ok=r.ok, error=r.error,
                             duration_s=round(r.duration_s, 1), cost_usd=r.cost_usd)
            if r.ok:
                return r, leader
            last_error = r.error
            if r.rate_limited:
                self.router.exclude(leader.id, "rate limited")
            self.notify(f"   ⚠ {leader.id} failed: {r.error[:150]}")
        raise TeamError(f"No leader could finish '{stage}'. Last error: {last_error[:300]}")

    def plan(self, run_id: str, request: str, project: str | None) -> Plan:
        approved = [m["content"] for m in self.store.memos("approved")]
        error = ""
        for _ in range(2):  # one chance to fix an invalid plan
            prompt = prompts.planning_prompt(request, self.router, self.skills, self.config.limits,
                                             project, approved, error)
            r, leader = self._run_leader(run_id, prompt, PLAN_SCHEMA, "planning")
            try:
                if r.structured is None:
                    raise PlanError("The leader did not return a JSON plan.")
                plan = parse_plan(r.structured, self.config.limits.max_tasks)
            except PlanError as e:
                error = str(e)
                self.store.event(run_id, "plan_invalid", worker=leader.id, error=error)
                self.notify(f"   ⚠ Invalid plan: {error}")
                continue
            for t in plan.tasks:
                t.skills = [s for s in t.skills if s in self.skills]
                self.store.add_task(run_id, t)
            self.store.update_run(run_id, status="plan_ready", plan_json=prompts.plan_to_json(plan))
            self.store.event(run_id, "plan", leader=leader.id, task_count=len(plan.tasks))
            return plan
        raise TeamError(f"The leader could not produce a valid plan: {error}")

    # ------------------------------------------------------------------ execution
    def execute(self, run_id: str, request: str, plan: Plan, project: str | None) -> RunSummary:
        self.store.update_run(run_id, status="running")
        tasks = {t.id: t for t in plan.tasks}
        status = {tid: "pending" for tid in tasks}
        results: dict[str, dict] = {}
        active: dict[Future, str] = {}
        started: dict[str, float] = {}
        self._task_worker = {}
        self._last_memo_id = max((m["id"] for m in self.store.memos(run=run_id)), default=0)
        last_beat = time.monotonic()

        pool = ThreadPoolExecutor(max_workers=self.config.limits.max_parallel)
        try:
            while True:
                self._mark_skipped(run_id, tasks, status, results)
                ready = [tid for tid, t in tasks.items() if status[tid] == "pending"
                         and all(status[d] == "done" for d in t.depends_on)]
                for tid in ready:
                    if len(active) >= self.config.limits.max_parallel:
                        break
                    status[tid] = "running"
                    started[tid] = time.monotonic()
                    deps = {d: (results[d]["text"], results[d]["path"]) for d in tasks[tid].depends_on}
                    active[pool.submit(self._run_task, run_id, request, plan, tasks[tid], deps, project)] = tid
                if not active:
                    break
                # short timeout so Ctrl+C is also caught while waiting on Windows
                finished, _ = wait(list(active), timeout=0.5, return_when=FIRST_COMPLETED)
                for f in finished:
                    tid = active.pop(f)
                    try:
                        results[tid] = f.result()
                    except Exception as e:  # an unexpected error fails the task; it is never swallowed
                        results[tid] = {"status": "failed", "error": f"internal error: {e}"}
                        self.store.update_task(run_id, tid, status="failed", error=str(e), finished_at=now())
                    status[tid] = results[tid]["status"]
                self._show_new_memos(run_id)
                if time.monotonic() - last_beat >= self.heartbeat_s and active:
                    last_beat = time.monotonic()
                    self._show_status(status, started)
        except KeyboardInterrupt:
            killed = stop_all_processes()
            pool.shutdown(wait=False, cancel_futures=True)
            for tid, s in status.items():
                if s in ("running", "pending"):
                    self.store.update_task(run_id, tid, status="cancelled", finished_at=now())
            self.store.event(run_id, "emergency_stop", killed_processes=killed)
            raise
        pool.shutdown(wait=True)

        done = [t for t, s in status.items() if s == "done"]
        if not done:
            self.store.update_run(run_id, status="failed", finished_at=now())
            return RunSummary(run_id, "failed", None, status)

        overall = "completed" if len(done) == len(tasks) else "partial"
        report = self.store.run_dir(run_id) / "report.md"
        try:
            r, leader = self._run_leader(run_id, prompts.synthesis_prompt(request, plan, results), None,
                                         "synthesising")
            if not r.text.strip():
                raise TeamError("the leader returned an empty report")
            report.write_text(r.text, encoding="utf-8")
            leader_id = leader.id
        except TeamError as e:
            # Without a synthesis the finished outputs are still kept: they go into the report raw.
            overall, leader_id = "partial", None
            self.notify(f"   ⚠ Synthesis failed ({e}); writing the raw agent outputs to the report.")
            parts = [f"# Raw agent outputs\n\n> The leader's synthesis failed: {e}\n"]
            for tid, res in results.items():
                parts.append(f"## {tid} ({res.get('status')})\n\n{res.get('text') or res.get('error', '')}")
            report.write_text("\n\n".join(parts), encoding="utf-8")
        self.store.update_run(run_id, status=overall, report_path=str(report), finished_at=now())
        self.store.event(run_id, "report", leader=leader_id, path=str(report), status=overall)
        return RunSummary(run_id, overall, report, status)

    # ------------------------------------------------------------------ live progress
    def _with_heartbeat(self, label: str, fn: Callable[[], RunResult]) -> RunResult:
        """Run a blocking call while showing that it is still working."""
        pool = ThreadPoolExecutor(max_workers=1)
        future = pool.submit(fn)
        t0 = last = time.monotonic()
        try:
            while True:
                done, _ = wait([future], timeout=0.5)
                if done:
                    return future.result()
                if time.monotonic() - last >= self.heartbeat_s:
                    last = time.monotonic()
                    self.notify(f"   ⏳ {label} · {_elapsed(time.monotonic() - t0)}")
        except KeyboardInterrupt:
            stop_all_processes()
            raise
        finally:
            pool.shutdown(wait=False, cancel_futures=True)

    def _show_status(self, status: dict[str, str], started: dict[str, float]) -> None:
        nowt = time.monotonic()
        running = [f"{tid} ({self._task_worker.get(tid, '?')}) {_elapsed(nowt - started[tid])}"
                   for tid, s in status.items() if s == "running"]
        waiting = [tid for tid, s in status.items() if s == "pending"]
        done = sum(1 for s in status.values() if s == "done")
        line = f"⏳ working: {', '.join(running)} · done {done}/{len(status)}"
        if waiting:
            line += f" · waiting: {', '.join(waiting)}"
        self.notify(line)

    def _show_new_memos(self, run_id: str) -> None:
        """Show notes as agents write them through the shared-memo tools."""
        for m in self.store.memos(run=run_id):
            if m["id"] > self._last_memo_id:
                self._last_memo_id = m["id"]
                text = " ".join(m["content"].split())
                self.notify(f"   📝 {m['source_task'] or '?'}: {text[:140]}{'…' if len(text) > 140 else ''}")

    def _mark_skipped(self, run_id: str, tasks: dict[str, Task], status: dict[str, str], results: dict) -> None:
        changed = True
        while changed:
            changed = False
            for tid, t in tasks.items():
                if status[tid] != "pending":
                    continue
                bad = [d for d in t.depends_on if status[d] in ("failed", "skipped")]
                if bad:
                    status[tid] = "skipped"
                    results[tid] = {"status": "skipped", "error": f"dependency not completed: {bad}"}
                    self.store.update_task(run_id, tid, status="skipped", error=f"dependency: {bad}", finished_at=now())
                    self.store.event(run_id, "task_skipped", task=tid, because=bad)
                    self.notify(f"⏭  {tid} skipped (dependency failed: {', '.join(bad)})")
                    changed = True

    def _run_task(self, run_id: str, request: str, plan: Plan, t: Task,
                  deps: dict[str, tuple[str, Path]], project: str | None) -> dict:
        order, why = self.router.select(t.capability, t.worker)
        self.store.event(run_id, "model_selection", task=t.id, candidates=[w.id for w in order], why=why)
        if not order:
            self.store.update_task(run_id, t.id, status="failed", error=why, finished_at=now())
            return {"status": "failed", "error": why}
        workdir = Path(project) if project else self.store.run_dir(run_id)
        skills = [self.skills[s] for s in t.skills if s in self.skills]
        last_error = ""
        for attempt, worker in enumerate(order, 1):
            approved = [m["content"] for m in self.store.memos("approved")]
            drafts = [m["content"] for m in self.store.memos("draft", run=run_id)]
            memo_tools = self._memo_tools(worker)
            prompt = prompts.task_prompt(request, plan, t, deps, skills, approved, drafts, project, memo_tools)
            memo_env = self._memo_env(run_id, t.id, worker.id) if memo_tools else None
            self._task_worker[t.id] = worker.label
            self.store.update_task(run_id, t.id, worker=worker.id, status="running", attempt=attempt, started_at=now())
            self.store.event(run_id, "task_started", task=t.id, worker=worker.id, model=worker.model, attempt=attempt)
            self.notify(f"▶  {t.id} [{t.role}] → {worker.label}" + (f" (attempt {attempt})" if attempt > 1 else ""))
            r = self._safe_run(worker, prompt, workdir, None, memo_env)
            self.store.event(run_id, "task_finished", task=t.id, worker=worker.id, ok=r.ok, error=r.error[:500],
                             duration_s=round(r.duration_s, 1), usage=r.usage, cost_usd=r.cost_usd)
            if r.ok and r.text.strip():
                path = self.store.run_dir(run_id) / "outputs" / f"{t.id}.md"
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(r.text, encoding="utf-8")
                known = {m["content"] for m in self.store.memos(run=run_id)}
                for note in extract_memos(r.text):  # fallback channel; skip notes already written via MCP
                    if note not in known:
                        self.store.add_memo(note, "draft", run_id, t.id, worker.id)
                        known.add(note)
                self.store.update_task(run_id, t.id, status="done", output_path=str(path), error=None, finished_at=now())
                self.notify(f"✔  {t.id} done ({worker.id}, {r.duration_s:.0f} s)")
                return {"status": "done", "text": r.text, "path": path, "worker": worker.id}
            last_error = r.error or "empty output"
            if r.rate_limited:
                self.router.exclude(worker.id, "rate limited")
            self.notify(f"   ⚠ {t.id}: {worker.id} failed: {last_error[:150]}")
        self.store.update_task(run_id, t.id, status="failed", error=last_error[:2000], finished_at=now())
        self.notify(f"✖  {t.id} failed")
        return {"status": "failed", "error": last_error}

    def _memo_tools(self, worker: Worker) -> bool:
        adapter = self.adapters.get(worker.adapter)
        try:
            if not (adapter and adapter.memo_tools()):
                return False
        except Exception:
            return False
        if self._memo_server_ok is None:  # checked once per orchestrator: a broken server must not fail silently
            self._memo_server_ok, detail = self.memo_health_check()
            if not self._memo_server_ok:
                self.notify(f"   ⚠ Shared-memo tools disabled: {detail}. Agents use the '## MEMO' section instead.")
        return self._memo_server_ok

    @staticmethod
    def memo_health_check() -> tuple[bool, str]:
        from .mcp_server import health_check
        return health_check()

    def _memo_env(self, run_id: str, task_id: str, worker_id: str) -> dict[str, str]:
        """Run context for the shared-memo MCP server the agent's CLI starts."""
        return {
            # absolute: the server starts in the agent's working directory, not ours
            "AI_TEAM_HOME": str(self.store.root.resolve()),
            "AI_TEAM_RUN_ID": run_id,
            "AI_TEAM_TASK_ID": task_id,
            "AI_TEAM_WORKER_ID": worker_id,
            "AI_TEAM_SKILL_DIRS": os.pathsep.join(str(d.resolve()) for d in self.config.skill_dirs),
        }

    def _safe_run(self, worker: Worker, prompt: str, workdir: Path, schema: dict | None,
                  memo_env: dict[str, str] | None = None) -> RunResult:
        """An unexpected adapter exception must not prevent falling back to the next worker."""
        try:
            adapter = self.adapters[worker.adapter]
        except KeyError:
            return RunResult(False, error=f"no adapter '{worker.adapter}' for {worker.id}")
        try:
            return adapter.run(prompt, worker.model, workdir, True, schema, self.config.limits.task_timeout_s,
                               memo_env)
        except Exception as e:
            return RunResult(False, error=f"adapter error: {type(e).__name__}: {e}")


def _elapsed(seconds: float) -> str:
    m, s = divmod(int(seconds), 60)
    return f"{m}m {s:02d}s" if m else f"{s}s"
