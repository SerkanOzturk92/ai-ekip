"""Model router: which workers are usable, and how they rank for a capability.

Quota is only used when the CLI really reports it; otherwise it stays
"unknown" and the worker is not excluded.
"""
from __future__ import annotations

from dataclasses import dataclass

from .adapters import Adapter, agy_quota_group
from .config import TeamConfig, Worker


@dataclass
class WorkerState:
    worker: Worker
    available: bool
    reason: str
    quota_percent: float | None  # None = unknown


class Router:
    def __init__(self, config: TeamConfig, adapters: dict[str, Adapter], query_quota: bool = True):
        self.config = config
        self.adapters = adapters
        self.states: dict[str, WorkerState] = {}
        self._excluded: set[str] = set()
        self._scan(query_quota)

    def _scan(self, query_quota: bool) -> None:
        quotas: dict[str, dict[str, float] | None] = {}
        for worker in self.config.workers.values():
            adapter = self.adapters.get(worker.adapter)
            if adapter is None:
                self.states[worker.id] = WorkerState(worker, False, f"unknown adapter '{worker.adapter}'", None)
                continue
            if not getattr(adapter, "supported", True):
                self.states[worker.id] = WorkerState(worker, False, "adapter not supported yet", None)
                continue
            st = adapter.status()
            if not st.installed:
                self.states[worker.id] = WorkerState(worker, False, st.detail, None)
                continue
            if query_quota and worker.adapter not in quotas:
                quotas[worker.adapter] = adapter.quota()
            quota = quotas.get(worker.adapter)
            percent = None
            if quota is not None:
                group = agy_quota_group(worker.model) if worker.adapter == "agy" else worker.adapter
                percent = quota.get(group)
            if percent is not None and percent < self.config.limits.min_quota_percent:
                self.states[worker.id] = WorkerState(worker, False, f"low quota ({percent:.0f}%)", percent)
                continue
            self.states[worker.id] = WorkerState(worker, True, "ready", percent)

    def is_available(self, worker_id: str) -> bool:
        s = self.states.get(worker_id)
        return bool(s and s.available and worker_id not in self._excluded)

    def exclude(self, worker_id: str, reason: str) -> None:
        """Remove a worker (e.g. rate limited) from selection for the rest of this run."""
        self._excluded.add(worker_id)
        if worker_id in self.states:
            self.states[worker_id].reason = reason

    def can_write(self, worker_id: str) -> bool:
        adapter = self.adapters.get(self.config.worker(worker_id).adapter)
        return bool(getattr(adapter, "can_write", False))

    def rank(self, capability: str, writes: bool = False) -> list[Worker]:
        candidates = [s.worker for s in self.states.values() if self.is_available(s.worker.id)
                      and (not writes or self.can_write(s.worker.id))]
        return sorted(candidates, key=lambda w: (-w.score(capability), w.id))

    def select(self, capability: str, preferred: str | None = None,
               writes: bool = False) -> tuple[list[Worker], str]:
        """Return the attempt order and an explanation. A usable preferred worker goes first.

        writes: only workers whose CLI can be confined to a worktree.
        """
        order = self.rank(capability, writes)
        if not order:
            return [], "no usable worker" + (" that can write code" if writes else "")
        if preferred and self.is_available(preferred) and (not writes or self.can_write(preferred)):
            chosen = self.config.worker(preferred)
            order = [chosen] + [w for w in order if w.id != preferred]
            why = f"chosen by leader: {preferred} ({capability} {chosen.score(capability):.2f})"
        else:
            prefix = "" if not preferred else f"leader's choice {preferred} is unavailable{' for writing' if writes else ''}; "
            why = f"{prefix}highest '{capability}' score: {order[0].id} ({order[0].score(capability):.2f})"
        return order[: self.config.limits.max_attempts], why

    def leader_order(self) -> list[Worker]:
        ids = (self.config.leader, *self.config.leader_fallbacks)
        return [self.config.worker(i) for i in ids if self.is_available(i)]
