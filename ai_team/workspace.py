"""Isolated workspaces for agents that change code.

A writing task never touches the user's project directly. It runs in its own
git worktree (an isolated checkout on a branch of its own) and its edits are
collected as a patch. The patch reaches the project only when the user applies
it, and only if its SHA-256 still matches the hash the user was shown.
"""
from __future__ import annotations

import hashlib
import os
import subprocess
from dataclasses import dataclass
from pathlib import Path

BRANCH_PREFIX = "ai-team"
# ai-team's own git calls: a fixed identity, and no repository hook ever runs
# (hooksPath is the null device: no hook file can exist there, and an agent cannot create one)
_NO_HOOKS = ["-c", f"core.hooksPath={os.devnull}"]
_IDENTITY = ["-c", "user.name=ai-team", "-c", "user.email=ai-team@localhost"]


class WorkspaceError(RuntimeError):
    pass


def _git(repo: Path, *args: str, check: bool = True, binary: bool = False) -> subprocess.CompletedProcess:
    p = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=not binary,
                       **({} if binary else {"encoding": "utf-8", "errors": "replace"}))
    if check and p.returncode != 0:
        err = p.stderr if not binary else p.stderr.decode("utf-8", "replace")
        raise WorkspaceError(f"git {args[0]} failed: {err.strip()[:500]}")
    return p


def is_git_repo(path: str | Path) -> bool:
    try:
        p = _git(Path(path), "rev-parse", "--show-toplevel", check=False)
    except OSError:  # git is not installed
        return False
    return p.returncode == 0 and Path(p.stdout.strip()).resolve() == Path(path).resolve()


def head(repo: Path) -> str:
    return _git(repo, "rev-parse", "HEAD").stdout.strip()


def has_uncommitted_changes(repo: Path) -> bool:
    return bool(_git(repo, "status", "--porcelain").stdout.strip())


def branch_name(run_id: str, task_id: str) -> str:
    return f"{BRANCH_PREFIX}/{run_id}/{task_id}"


def create_worktree(project: Path, path: Path, branch: str, base: str) -> Path:
    """An isolated checkout of `base` on a new branch, outside the project folder."""
    path.parent.mkdir(parents=True, exist_ok=True)
    _git(project, *_NO_HOOKS, "worktree", "add", "-b", branch, str(path), base)
    return path


def reset_worktree(worktree: Path, ref: str) -> None:
    """Throw away a failed attempt's edits before the next worker tries."""
    _git(worktree, *_NO_HOOKS, "reset", "-q", "--hard", ref)
    _git(worktree, "clean", "-q", "-fdx")


@dataclass
class ChangeSet:
    patch_path: Path
    sha256: str
    stat: str  # git diff --shortstat, e.g. "2 files changed, 10 insertions(+)"
    files: list[str]


def collect_changes(worktree: Path, base: str, patch_path: Path, message: str) -> ChangeSet | None:
    """Commit the agent's edits in its worktree and save the diff from `base` as a patch.

    Returns None when nothing changed since `base`.
    """
    _git(worktree, "add", "-A")
    if _git(worktree, "diff", "--cached", "--quiet", check=False).returncode != 0:
        _git(worktree, *_NO_HOOKS, *_IDENTITY, "commit", "-q", "--no-verify", "-m", message)
    files = [f for f in _git(worktree, "diff", "--name-only", base, "HEAD").stdout.splitlines() if f]
    if not files:
        return None
    patch = _git(worktree, "diff", "--binary", "--no-color", base, "HEAD", binary=True).stdout
    patch_path.parent.mkdir(parents=True, exist_ok=True)
    patch_path.write_bytes(patch)
    stat = _git(worktree, "diff", "--shortstat", base, "HEAD").stdout.strip()
    return ChangeSet(patch_path, sha256_file(patch_path), stat, files)


def sha256_file(path: Path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def apply_patch(project: Path, patch_path: Path, expected_sha256: str) -> None:
    """Apply an approved patch to the project's working tree (not committed: the user reviews and commits).

    The approval is bound to the patch's content: a patch that changed after it
    was shown is refused.
    """
    if not Path(patch_path).is_file():
        raise WorkspaceError(f"patch file not found: {patch_path}")
    actual = sha256_file(patch_path)
    if actual != expected_sha256:
        raise WorkspaceError("the patch changed after it was recorded (hash mismatch); refusing to apply it")
    check = _git(project, "apply", "--check", "--whitespace=nowarn", str(Path(patch_path).resolve()), check=False)
    if check.returncode != 0:
        raise WorkspaceError("the patch does not apply cleanly to the project (it changed meanwhile?): "
                             + check.stderr.strip()[:500])
    _git(project, "apply", "--whitespace=nowarn", str(Path(patch_path).resolve()))


def remove_worktree(project: Path, path: Path, branch: str) -> None:
    """Best effort: the patch files are the record, the worktree and branch are temporary."""
    _git(project, "worktree", "remove", "--force", str(path), check=False)
    _git(project, "branch", "-D", branch, check=False)
    _git(project, "worktree", "prune", check=False)


def apply_change(store, change_id: int) -> str:
    """Apply a proposed change set to its project; returns a message. Raises WorkspaceError."""
    c = store.get_change(change_id)
    if c is None:
        raise WorkspaceError(f"change #{change_id} not found")
    if c["status"] != "proposed":
        raise WorkspaceError(f"change #{change_id} is already {c['status']}")
    apply_patch(Path(c["project"]), Path(c["patch_path"]), c["sha256"])
    store.set_change_status(change_id, "applied")
    store.event(c["run_id"], "change_applied", change=change_id, sha256=c["sha256"])
    return (f"Change #{change_id} applied to {c['project']} (not committed: review it with git diff, "
            "then commit it yourself).")


def reject_change(store, change_id: int) -> bool:
    c = store.get_change(change_id)
    if c is None or not store.set_change_status(change_id, "rejected"):
        return False
    store.event(c["run_id"], "change_rejected", change=change_id)
    return True


def describe_change(c) -> str:
    import json
    files = json.loads(c["files"])
    shown = ", ".join(files[:8]) + (f" (+{len(files) - 8} more)" if len(files) > 8 else "")
    return (f"#{c['id']} [{c['status']}] {c['task_id']} ({c['worker'] or '?'}) — {c['stat']}\n"
            f"      files: {shown}\n      sha256: {c['sha256'][:16]}  patch: {c['patch_path']}")
