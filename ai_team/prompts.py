"""Leader and agent prompts."""
from __future__ import annotations

import json
from pathlib import Path

from .config import CAPABILITIES, Limits
from .plan import Plan, Task
from .router import Router
from .skills import Skill

MAX_DEPENDENCY_CHARS = 12_000
LANGUAGE_RULE = "Write in the same language as the user's request."


def _truncate(text: str, limit: int, path: Path | None = None) -> str:
    if len(text) <= limit:
        return text
    more = f" Full text: {path}" if path else ""
    return text[:limit] + f"\n\n[... {len(text) - limit} characters truncated.{more}]"


def _memo_text(approved: list[str], drafts: list[str]) -> str:
    parts = []
    if approved:
        parts.append("Approved shared facts (trusted):\n" + "\n".join(f"- {m}" for m in approved))
    if drafts:
        parts.append(
            "Draft notes from other agents in this run (unverified, use with care):\n"
            + "\n".join(f"- {m}" for m in drafts)
        )
    return "\n\n".join(parts) or "(no shared notes yet)"


def planning_prompt(request: str, router: Router, skills: dict[str, Skill], limits: Limits,
                    project: str | None, approved_memos: list[str], previous_error: str = "",
                    writers: list[str] | None = None) -> str:
    workers = []
    for s in router.states.values():
        if not router.is_available(s.worker.id):
            continue
        quota = "unknown" if s.quota_percent is None else f"{s.quota_percent:.0f}% left"
        strengths = ", ".join(f"{k}={v:.2f}" for k, v in sorted(s.worker.strengths.items(), key=lambda x: -x[1]))
        workers.append(f"- {s.worker.id}: {s.worker.label} | quota: {quota} | strengths: {strengths}")
    skill_list = "\n".join(f"- {s.name}: {s.description}" for s in skills.values()) or "(no skills)"
    project_line = f"Project folder (agents can read it): {project}" if project else "No project folder was given."
    if writers is None:
        write_rule = ("- Agents run READ-ONLY: they cannot change files or run commands. Their output is text. "
                      "Set 'writes' to false.")
    elif not writers:
        write_rule = ("- Writing is allowed in this run, but no available worker can write code. "
                      "Plan read-only tasks only ('writes': false).")
    else:
        write_rule = f"""- The user allowed CODE CHANGES in this run. Set 'writes': true on a task that must change
  project files. Such a task runs in its own isolated copy of the project (a git worktree); its edits reach
  the project only after the user reviews and applies them. Only these workers can write: {", ".join(writers)}.
  Writing agents can edit files but cannot run commands (no builds, no tests).
- Keep writing tasks few. Two writing tasks that run in parallel must not touch the same files.
  A writing task may depend on at most one other writing task; it then continues from that task's code.
- A review task that depends on a writing task reads the changed code; put it after the writing task.
- All other tasks: 'writes': false."""
    error = f"\n\nYOUR PREVIOUS PLAN WAS REJECTED. Fix this error: {previous_error}" if previous_error else ""
    return f"""You lead an AI team. Split the user's request into subtasks and pick the best worker
(subscription + model) for each one. Do not do the work yourself; return only the plan as JSON.

USER'S REQUEST:
{request}

{project_line}

AVAILABLE WORKERS:
{chr(10).join(workers)}

SHARED SKILLS (put a skill's name in a task's 'skills' only if it is really relevant):
{skill_list}

SHARED MEMORY:
{_memo_text(approved_memos, [])}

RULES:
- At most {limits.max_tasks} tasks. Prefer few, meaningful tasks; a simple request can be a single task.
- Independent tasks must not depend on each other: they run in parallel.
- If a task needs another task's output, list that task in 'depends_on'.
- 'capability' is one of: {", ".join(CAPABILITIES)}.
- 'worker' must be an id from the list above. Pick the best fit for the task's capability and explain
  why in 'rationale'. Combine the strengths of different models in one job (e.g. analysis on one model,
  code on another).
- 'instructions' must be self-contained, clear and complete; each agent only sees its own instructions.
- Do not add a task that merges the results; you will synthesise them yourself afterwards.
{write_rule}
- Keep 'id' short (letters, digits, - and _).
- {LANGUAGE_RULE}{error}
"""


MEMO_TOOLS_RULE = """- You have the 'ai-team' MCP tools: memo_read, memo_write, skill_list, skill_get.
  Call memo_read before you start: agents running in parallel may already have added notes.
  Call memo_write once for each important, lasting finding as soon as you find it (one short fact
  per call) so the other agents can use it right away. Do not add a '## MEMO' section."""

MEMO_SECTION_RULE = """- Put important, lasting findings the other agents should know at the very end under a single
  '## MEMO' heading as short bullet points (omit the section if there are none)."""


def task_prompt(request: str, plan: Plan, task: Task, dependency_outputs: dict[str, tuple[str, Path]],
                skills: list[Skill], approved: list[str], drafts: list[str], project: str | None,
                memo_tools: bool = False, workdir: Path | None = None) -> str:
    others = "\n".join(f"- {t.id} ({t.role}): {t.title}" for t in plan.tasks if t.id != task.id)
    deps = "\n\n".join(
        f"### Output of {tid}\n{_truncate(text, MAX_DEPENDENCY_CHARS, path)}"
        for tid, (text, path) in dependency_outputs.items()
    )
    skill_text = "\n\n".join(f"### Skill: {s.name} ({s.path})\n{s.content()}" for s in skills)
    if task.writes:
        project_line = (
            f"Your working directory is an isolated copy of the project (a git worktree): {workdir}.\n"
            "CHANGE THE CODE THERE to complete your task: edit and create files only inside this directory.\n"
            "You cannot run commands (no builds, no tests), so read the surrounding code carefully and keep "
            "changes consistent. Do the change completely; do not leave TODOs for the work you were asked to do.\n"
            "The user reviews your changes before they reach the real project. In your answer, list the files "
            "you changed and why, and what should be tested."
        )
    elif workdir is not None:
        project_line = (f"Your working directory is a copy of the project that already contains the code changes "
                        f"of the task you depend on: {workdir}. You may read files; you may NOT change them.")
    elif project:
        project_line = f"Your working directory is the project folder: {project}. You may read files; you may NOT change them."
    else:
        project_line = "There is no project folder for this job."
    return f"""You are the '{task.role}' on an AI team. The team leader gave you the task below.

THE TEAM'S OVERALL REQUEST: {request}
TEAM PLAN: {plan.summary}
OTHER TASKS (other agents are doing these; do not do them):
{others or "(none)"}

YOUR TASK ({task.id}): {task.title}
{task.instructions}

{project_line}

SHARED MEMORY (as of your start{"; use memo_read for newer notes" if memo_tools else ""}):
{_memo_text(approved, drafts)}
{"" if not deps else chr(10) + "OUTPUTS OF THE TASKS YOU DEPEND ON:" + chr(10) + deps}
{"" if not skill_text else chr(10) + "SKILLS YOU MUST USE:" + chr(10) + skill_text}

OUTPUT RULES:
- Return your result as Markdown; be clear and concrete so the leader can merge it.
- Do not present uncertain things as facts; say what you did not verify.
{MEMO_TOOLS_RULE if memo_tools else MEMO_SECTION_RULE}
- {LANGUAGE_RULE}
"""


def synthesis_prompt(request: str, plan: Plan, results: dict[str, dict]) -> str:
    sections = []
    for t in plan.tasks:
        r = results.get(t.id, {})
        if r.get("status") == "done":
            sections.append(f"### {t.id} — {t.title} ({t.role}, {r.get('worker')})\n"
                            f"{_truncate(r['text'], 20_000, r.get('path'))}")
        else:
            sections.append(f"### {t.id} — {t.title}\n[This task was not completed: {r.get('error', r.get('status'))}]")
    return f"""You are the team lead. Your team's agents produced the outputs below. Compare them,
point out contradictions, remove duplication and write one coherent final result for the user's request.

USER'S REQUEST: {request}
PLAN: {plan.summary}

AGENT OUTPUTS:
{chr(10).join(sections)}

RULES:
- Markdown. A short summary first, then the details.
- If a task was not completed, say so explicitly; do not invent the missing part.
- Do not present the agents' unverified claims as facts.
- {LANGUAGE_RULE}
"""


def plan_to_json(plan: Plan) -> str:
    return json.dumps({"summary": plan.summary, "tasks": [t.__dict__ for t in plan.tasks]},
                      ensure_ascii=False, indent=2)
