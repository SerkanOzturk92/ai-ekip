"""Loads and validates the team configuration (TOML)."""
from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass, field
from importlib import resources
from pathlib import Path

CAPABILITIES = ("code", "architecture", "analysis", "research", "writing", "review", "long_context")


class ConfigError(ValueError):
    pass


@dataclass(frozen=True)
class Worker:
    """A worker is one subscription (adapter) plus one model."""

    id: str
    label: str
    adapter: str
    model: str
    strengths: dict[str, float]

    def score(self, capability: str) -> float:
        return float(self.strengths.get(capability, 0.0))


@dataclass(frozen=True)
class Limits:
    max_tasks: int = 8
    max_parallel: int = 3
    task_timeout_s: int = 900
    min_quota_percent: int = 10
    max_attempts: int = 2


@dataclass(frozen=True)
class TeamConfig:
    leader: str
    leader_fallbacks: tuple[str, ...]
    limits: Limits
    workers: dict[str, Worker]
    skill_dirs: tuple[Path, ...] = field(default_factory=tuple)

    def worker(self, worker_id: str) -> Worker:
        try:
            return self.workers[worker_id]
        except KeyError:
            raise ConfigError(f"Unknown worker: {worker_id}") from None


def data_dir() -> Path:
    """Run records, the database and personal skills live here."""
    # an empty value counts as unset (it must not silently mean "the current folder")
    return Path(os.environ.get("AI_TEAM_HOME") or Path.home() / ".ai-team").expanduser()


def _read_raw(path: Path | None) -> dict:
    if path is not None:
        return tomllib.loads(Path(path).read_text(encoding="utf-8"))
    for candidate in (Path.cwd() / "team.local.toml", data_dir() / "team.toml"):
        if candidate.exists():
            return tomllib.loads(candidate.read_text(encoding="utf-8"))
    text = resources.files("ai_team").joinpath("default_team.toml").read_text(encoding="utf-8")
    return tomllib.loads(text)


def load_config(path: Path | None = None) -> TeamConfig:
    try:
        return parse_config(_read_raw(path))
    except (OSError, tomllib.TOMLDecodeError) as e:
        raise ConfigError(f"Cannot read config: {e}") from None


def parse_config(raw: dict) -> TeamConfig:
    workers: dict[str, Worker] = {}
    for w in raw.get("worker", []):
        try:
            worker = Worker(
                id=str(w["id"]),
                label=str(w.get("label", w["id"])),
                adapter=str(w["adapter"]),
                model=str(w.get("model", "")),
                strengths={str(k): float(v) for k, v in dict(w.get("strengths", {})).items()},
            )
        except KeyError as e:
            raise ConfigError(f"Worker definition is missing a field: {e}") from None
        except (TypeError, ValueError) as e:
            raise ConfigError(f"Invalid worker definition: {e}") from None
        if worker.id in workers:
            raise ConfigError(f"Worker defined twice: {worker.id}")
        unknown = set(worker.strengths) - set(CAPABILITIES)
        if unknown:
            raise ConfigError(f"{worker.id}: unknown capability {sorted(unknown)}")
        workers[worker.id] = worker
    if not workers:
        raise ConfigError("The configuration has no workers.")

    leader = raw.get("leader", {})
    leader_id = str(leader.get("worker", next(iter(workers))))
    fallbacks = tuple(str(x) for x in leader.get("fallbacks", []))
    for wid in (leader_id, *fallbacks):
        if wid not in workers:
            raise ConfigError(f"Leader or fallback is not a defined worker: {wid}")

    try:
        limits = Limits(**{k: int(v) for k, v in raw.get("limits", {}).items() if k in Limits.__dataclass_fields__})
    except (TypeError, ValueError) as e:
        raise ConfigError(f"Invalid limits: {e}") from None
    if limits.max_parallel < 1 or limits.max_tasks < 1 or limits.max_attempts < 1:
        raise ConfigError("max_parallel, max_tasks and max_attempts must be at least 1.")

    dirs = tuple(Path(os.path.expanduser(d)) for d in raw.get("skills", {}).get("dirs", []))
    return TeamConfig(leader_id, fallbacks, limits, workers, dirs)
