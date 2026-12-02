"""Turns the leader's plan into a validated task graph."""
from __future__ import annotations

import re
from dataclasses import dataclass, field

from .config import CAPABILITIES

PLAN_SCHEMA: dict = {
    "type": "object",
    "properties": {
        "summary": {"type": "string"},
        "tasks": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "id": {"type": "string"},
                    "title": {"type": "string"},
                    "role": {"type": "string"},
                    "capability": {"type": "string", "enum": list(CAPABILITIES)},
                    "worker": {"type": "string"},
                    "rationale": {"type": "string"},
                    "depends_on": {"type": "array", "items": {"type": "string"}},
                    "skills": {"type": "array", "items": {"type": "string"}},
                    "instructions": {"type": "string"},
                    "writes": {"type": "boolean"},
                },
                "required": ["id", "title", "role", "capability", "worker", "depends_on", "instructions"],
            },
        },
    },
    "required": ["summary", "tasks"],
}


class PlanError(ValueError):
    pass


@dataclass
class Task:
    id: str
    title: str
    role: str
    capability: str
    worker: str
    instructions: str
    depends_on: list[str] = field(default_factory=list)
    skills: list[str] = field(default_factory=list)
    rationale: str = ""
    writes: bool = False  # changes code in an isolated git worktree


@dataclass
class Plan:
    summary: str
    tasks: list[Task]

    def layers(self) -> list[list[str]]:
        """Tasks in the same layer are independent of each other (they can run in parallel)."""
        remaining = {t.id: set(t.depends_on) for t in self.tasks}
        layers: list[list[str]] = []
        while remaining:
            ready = sorted(i for i, deps in remaining.items() if not deps)
            if not ready:
                raise PlanError("Cyclic dependency: " + ", ".join(sorted(remaining)))
            layers.append(ready)
            for i in ready:
                del remaining[i]
            for deps in remaining.values():
                deps.difference_update(ready)
        return layers


_ID = re.compile(r"^[A-Za-z0-9_-]{1,40}$")


def _str_list(value, name: str, task_id: str) -> list[str]:
    if value is None:
        return []
    if not isinstance(value, list):
        raise PlanError(f"{task_id}: '{name}' must be a list")
    return [str(x).strip() for x in value]


def parse_plan(raw: dict, max_tasks: int) -> Plan:
    if not isinstance(raw, dict) or not isinstance(raw.get("tasks"), list):
        raise PlanError("The plan has no 'tasks' list.")
    tasks: list[Task] = []
    for t in raw["tasks"]:
        if not isinstance(t, dict):
            raise PlanError("A task is not an object.")
        try:
            tid = str(t["id"]).strip()
            task = Task(
                id=tid,
                title=str(t["title"]).strip(),
                role=str(t["role"]).strip(),
                capability=str(t["capability"]).strip(),
                worker=str(t.get("worker", "")).strip(),
                instructions=str(t["instructions"]).strip(),
                depends_on=_str_list(t.get("depends_on"), "depends_on", tid),
                skills=_str_list(t.get("skills"), "skills", tid),
                rationale=str(t.get("rationale", "")).strip(),
                writes=t.get("writes") is True,
            )
        except KeyError as e:
            raise PlanError(f"A task is missing a field: {e}") from None
        if not _ID.match(task.id):
            raise PlanError(f"Invalid task id: {task.id!r}")
        if task.capability not in CAPABILITIES:
            raise PlanError(f"{task.id}: unknown capability {task.capability!r}")
        if not task.instructions:
            raise PlanError(f"{task.id}: empty instructions")
        tasks.append(task)
    plan = Plan(str(raw.get("summary", "")), tasks)
    validate_plan(plan, max_tasks)
    return plan


def validate_plan(plan: Plan, max_tasks: int) -> None:
    if not plan.tasks:
        raise PlanError("The plan is empty.")
    if len(plan.tasks) > max_tasks:
        raise PlanError(f"The plan has {len(plan.tasks)} tasks; the limit is {max_tasks}.")
    # case-insensitive: on Windows 'A' and 'a' would write to the same output file
    ids = [t.id.casefold() for t in plan.tasks]
    duplicates = {i for i in ids if ids.count(i) > 1}
    if duplicates:
        raise PlanError(f"Duplicate task id: {sorted(duplicates)}")
    known = {t.id for t in plan.tasks}
    for t in plan.tasks:
        if t.id in t.depends_on:
            raise PlanError(f"{t.id} depends on itself.")
        missing = [d for d in t.depends_on if d not in known]
        if missing:
            raise PlanError(f"{t.id}: unknown dependency {missing}")
    plan.layers()  # cycle check
    writers = {t.id for t in plan.tasks if t.writes}
    for t in plan.tasks:
        if t.writes and len([d for d in t.depends_on if d in writers]) > 1:
            # a writing task continues from the code of one earlier writing task
            raise PlanError(f"{t.id}: a writing task may depend on at most one other writing task")
