"""ai-team command line."""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

from . import __version__
from .adapters import AntigravityAdapter, default_adapters
from .config import ConfigError, data_dir, load_config
from .orchestrator import Orchestrator, TeamError
from .plan import Plan
from .router import Router
from .skills import discover_skills
from .store import Store
from .workspace import WorkspaceError, apply_change, describe_change, is_git_repo, reject_change


def _utf8() -> None:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace", line_buffering=True)


def format_plan(plan: Plan, router: Router) -> str:
    lines = [f"Plan: {plan.summary}", ""]
    for n, layer in enumerate(plan.layers(), 1):
        lines.append(f"Step {n}{' (parallel)' if len(layer) > 1 else ''}:")
        for tid in layer:
            t = next(x for x in plan.tasks if x.id == tid)
            order, why = router.select(t.capability, t.worker, writes=t.writes)
            worker = order[0].label if order else "— (no suitable worker)"
            deps = f" ← {', '.join(t.depends_on)}" if t.depends_on else ""
            skills = f" | skills: {', '.join(t.skills)}" if t.skills else ""
            writes = " ✏ changes code (isolated worktree, your approval before it reaches the project)" if t.writes else ""
            lines.append(f"  • {t.id} [{t.role}] {t.title}{deps}{writes}")
            lines.append(f"      model: {worker} — {t.rationale or why}{skills}")
    return "\n".join(lines)


def cmd_doctor(args) -> int:
    config = load_config(args.config)
    adapters = default_adapters()
    print("Subscriptions (CLIs):")
    for name, a in adapters.items():
        st = a.status(check_login=args.check)
        mark = "✅" if st.installed and st.logged_in is not False else "❌"
        print(f"  {mark} {name:7} {st.detail}")
        if st.installed and getattr(a, "supported", True):
            memo = "yes" if a.memo_tools() else "no" + (" (run: ai-team mcp install)" if name == "agy" else "")
            print(f"       shared-memo tools: {memo}")
        quota = a.quota() if st.installed else None
        for group, percent in (quota or {}).items():
            print(f"       quota: {group}: {percent:.0f}% left")
    from .mcp_server import health_check
    ok, detail = health_check()
    print(f"\nShared-memo MCP server: {'✅ ok' if ok else '❌ ' + detail}")
    router = Router(config, adapters)
    print("\nWorkers (subscription + model):")
    for s in router.states.values():
        mark = "✅" if s.available else "❌"
        lead = " 🧭leader" if s.worker.id == config.leader else ""
        print(f"  {mark} {s.worker.id:20} {s.worker.label} — {s.reason}{lead}")
    skills = discover_skills(config.skill_dirs)
    print(f"\nShared skills: {len(skills)} ({', '.join(str(d) for d in config.skill_dirs)})")
    print(f"Data folder: {data_dir()}")
    if not args.check:
        print("\nTo verify logins: ai-team doctor --check (sends a tiny request to each CLI)")
    return 0


def cmd_run(args) -> int:
    config = load_config(args.config)
    request = " ".join(args.request).strip()
    if not request:
        print("The request is empty.", file=sys.stderr)
        return 2
    project = None
    if args.project:
        p = Path(args.project).resolve()
        if not p.is_dir():
            print(f"Project folder not found: {p}", file=sys.stderr)
            return 2
        project = str(p)
    if args.write and not (project and is_git_repo(project)):
        print("--write needs --project pointing to the root of a git repository.", file=sys.stderr)
        return 2
    with Store(data_dir()) as store:
        orch = Orchestrator(config, default_adapters(), store, allow_writes=args.write)

        def approve(plan: Plan) -> bool:
            print("\n" + format_plan(plan, orch.router) + "\n")
            if args.plan_only:
                return False
            if args.yes:
                return True
            try:
                return input("Start with this plan? [y/N] ").strip().lower() in ("y", "yes")
            except EOFError:
                return False

        try:
            summary = orch.run(request, project, approve)
        except KeyboardInterrupt:
            print("\n⛔ Stopped. The run was recorded as 'cancelled'.")
            return 130
        except TeamError as e:
            print(f"\n✖ {e}", file=sys.stderr)
            return 1
        print(f"\nRun: {summary.run_id} — status: {summary.status}")
        if summary.report_path:
            print(f"Report: {summary.report_path}")
        drafts = store.memos("draft", run=summary.run_id)
        if drafts:
            print(f"{len(drafts)} draft memo(s) awaiting approval: ai-team memo list")
        for cid in summary.changes:
            print("\nProposed code change:\n  " + describe_change(store.get_change(cid)))
        if summary.changes:
            print("Review: ai-team changes show ID · apply: ai-team changes apply ID · reject: ai-team changes reject ID")
    return 0 if summary.status in ("completed", "rejected") else 1


def cmd_history(args) -> int:
    with Store(data_dir()) as store:
        if not args.run:
            for r in store.list_runs(args.limit):
                print(f"{r['id']}  {r['status']:10} {r['request'][:70]}")
            return 0
        r = store.get_run(args.run)
        if r is None:
            print("Run not found.", file=sys.stderr)
            return 1
        print(f"{r['id']} — {r['status']}\nRequest: {r['request']}\nProject: {r['project'] or '-'}\n"
              f"Report: {r['report_path'] or '-'}\n")
        for t in store.tasks(r["id"]):
            print(f"  {t['id']:14} {t['status']:9} {t['worker'] or '-':20} {t['title']}"
                  + (f"\n      error: {t['error'][:200]}" if t["error"] else ""))
        if args.events:
            print("\nEvents:")
            for e in store.events(r["id"]):
                print(f"  {e['at']} {e['kind']:18} {e['data'][:200]}")
    return 0


def _since(iso: str | None) -> str:
    if not iso:
        return ""
    from datetime import datetime, timezone
    seconds = int((datetime.now(timezone.utc) - datetime.fromisoformat(iso)).total_seconds())
    m, s = divmod(max(seconds, 0), 60)
    return f"{m}m {s:02d}s" if m else f"{s}s"


def cmd_status(args) -> int:
    """Live status of a run (the latest one by default), readable from another terminal."""
    with Store(data_dir()) as store:
        runs = [store.get_run(args.run)] if args.run else store.list_runs(1)
        if not runs or runs[0] is None:
            print("No runs yet." if not args.run else "Run not found.")
            return 1
        r = runs[0]
        marks = {"done": "✅", "running": "⏳", "pending": "·", "failed": "✖", "skipped": "⏭", "cancelled": "⛔"}
        print(f"{r['id']} — {r['status']} (started {_since(r['created_at'])} ago)")
        print(r["request"][:100] + "\n")
        for t in store.tasks(r["id"]):
            took = (f"running for {_since(t['started_at'])}" if t["status"] == "running"
                    else "" if not t["finished_at"] else "finished")
            print(f"  {marks.get(t['status'], '?')} {t['id']:16} {t['status']:9} {t['worker'] or '-':20} {took}")
        notes = store.memos(run=r["id"])
        print(f"\n📝 {len(notes)} note(s) in the shared memo for this run")
        for m in notes[-args.notes:]:
            print(f"   {m['source_task'] or '?'}: {' '.join(m['content'].split())[:120]}")
        if r["report_path"]:
            print(f"\nReport: {r['report_path']}")
    return 0


def cmd_memo(args) -> int:
    with Store(data_dir()) as store:
        if args.action == "list":
            for m in store.memos(None if args.all else "draft"):
                print(f"#{m['id']:<4} [{m['status']}] {m['content']}  "
                      f"({m['source_worker'] or 'user'}, {m['source_task'] or '-'})")
            return 0
        if args.action == "add":
            mid = store.add_memo(" ".join(args.value), "approved")
            print(f"#{mid} added (approved).")
            return 0
        try:
            ids = [int(v) for v in args.value]
        except ValueError:
            print("Memo ids must be numbers.", file=sys.stderr)
            return 2
        status = "approved" if args.action == "approve" else "rejected"
        missing = [i for i in ids if not store.set_memo_status(i, status)]
        if missing:
            print(f"Not found: {missing}", file=sys.stderr)
            return 1
        print(f"{len(ids)} memo(s) → {status}")
    return 0


def cmd_changes(args) -> int:
    with Store(data_dir()) as store:
        if args.action == "list":
            rows = store.changes(None if args.all else "proposed")
            if not rows:
                print("No proposed code changes." + ("" if args.all else " (--all shows decided ones)"))
            for c in rows:
                print(describe_change(c))
            return 0
        if args.id is None:
            print(f"Usage: ai-team changes {args.action} ID", file=sys.stderr)
            return 2
        c = store.get_change(args.id)
        if c is None:
            print(f"Change #{args.id} not found.", file=sys.stderr)
            return 1
        if args.action == "show":
            print(describe_change(c) + "\n")
            sys.stdout.write(Path(c["patch_path"]).read_text(encoding="utf-8", errors="replace"))
            return 0
        if args.action == "reject":
            ok = reject_change(store, args.id)
            print(f"Change #{args.id} rejected." if ok else f"Change #{args.id} is already {c['status']}.")
            return 0 if ok else 1
        try:
            print(apply_change(store, args.id))
        except WorkspaceError as e:
            print(f"✖ {e}", file=sys.stderr)
            return 1
    return 0


def cmd_mcp(args) -> int:
    if args.action == "serve":
        from .mcp_server import main as serve
        serve()
        return 0
    agy = AntigravityAdapter()
    ok, message = agy.register_memo_server() if args.action == "install" else agy.unregister_memo_server()
    print(message or ("done" if ok else "failed"))
    if ok and args.action == "install":
        print("Antigravity agents can now use the shared-memo tools. Undo with: ai-team mcp uninstall")
    return 0 if ok else 1


def cmd_skills(args) -> int:
    config = load_config(args.config)
    for s in discover_skills(config.skill_dirs).values():
        print(f"- {s.name}: {s.description[:110]}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="ai-team", description="A multi-model agent team built from your own AI subscriptions. "
                                "Run without a command for interactive mode.")
    p.add_argument("--version", action="version", version=f"ai-team {__version__}")
    p.add_argument("--config", type=Path,
                   help="team TOML file (default: ./team.local.toml, ~/.ai-team/team.toml, built-in)")
    sub = p.add_subparsers(dest="command")  # no command = interactive mode

    d = sub.add_parser("doctor", help="installed CLIs, logins, quotas and workers")
    d.add_argument("--check", action="store_true", help="send a tiny test request to each CLI")
    d.set_defaults(func=cmd_doctor)

    r = sub.add_parser("run", help="give the team a job")
    r.add_argument("request", nargs="+")
    r.add_argument("--project", help="project folder the agents may read")
    r.add_argument("--yes", action="store_true", help="approve the plan without asking")
    r.add_argument("--plan-only", action="store_true", help="show the plan, do not run it")
    r.add_argument("--write", action="store_true",
                   help="allow code changes: writing agents work in isolated git worktrees and you apply "
                        "their patches afterwards (needs --project at a git repository root)")
    r.set_defaults(func=cmd_run)

    h = sub.add_parser("history", help="past runs")
    h.add_argument("run", nargs="?")
    h.add_argument("--events", action="store_true")
    h.add_argument("--limit", type=int, default=20)
    h.set_defaults(func=cmd_history)

    st = sub.add_parser("status", help="live status of the latest (or a given) run")
    st.add_argument("run", nargs="?")
    st.add_argument("--notes", type=int, default=5, help="how many of the newest notes to show")
    st.set_defaults(func=cmd_status)

    m = sub.add_parser("memo", help="shared memory: list | approve ID.. | reject ID.. | add TEXT")
    m.add_argument("action", choices=["list", "approve", "reject", "add"])
    m.add_argument("value", nargs="*")
    m.add_argument("--all", action="store_true")
    m.set_defaults(func=cmd_memo)

    ch = sub.add_parser("changes", help="code changes proposed by writing agents: list | show ID | apply ID | reject ID")
    ch.add_argument("action", choices=["list", "show", "apply", "reject"])
    ch.add_argument("id", nargs="?", type=int)
    ch.add_argument("--all", action="store_true", help="also list applied and rejected changes")
    ch.set_defaults(func=cmd_changes)

    mc = sub.add_parser("mcp", help="shared-memo MCP server: serve | install (register in agy) | uninstall")
    mc.add_argument("action", choices=["serve", "install", "uninstall"])
    mc.set_defaults(func=cmd_mcp)

    s = sub.add_parser("skills", help="list shared skills")
    s.set_defaults(func=cmd_skills)
    return p


def main(argv: list[str] | None = None) -> int:
    _utf8()
    args = build_parser().parse_args(argv)
    if args.command is None:
        from .interactive import main as interactive
        return interactive(args.config)
    try:
        return int(args.func(args))
    except ConfigError as e:
        print(f"Config error: {e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
