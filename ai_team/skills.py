"""Shared skill registry: reads Agent Skills compatible SKILL.md folders."""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

MAX_SKILL_CHARS = 15_000


@dataclass(frozen=True)
class Skill:
    name: str
    description: str
    path: Path  # SKILL.md

    def content(self) -> str:
        text = self.path.read_text(encoding="utf-8", errors="replace")
        if len(text) > MAX_SKILL_CHARS:
            text = text[:MAX_SKILL_CHARS] + f"\n\n[... truncated; full file: {self.path}]"
        return text


def parse_frontmatter(text: str) -> dict[str, str]:
    """Minimal YAML frontmatter reader (top-level 'key: value' lines only)."""
    if not text.startswith("---"):
        return {}
    end = text.find("\n---", 3)
    if end == -1:
        return {}
    fields: dict[str, str] = {}
    for line in text[3:end].splitlines():
        if not line or line[0].isspace() or ":" not in line:
            continue
        k, v = line.split(":", 1)
        fields[k.strip()] = v.strip().strip("'\"")
    return fields


def discover_skills(dirs: tuple[Path, ...] | list[Path]) -> dict[str, Skill]:
    """Earlier directories win when two skills share a name."""
    found: dict[str, Skill] = {}
    for root in dirs:
        if not Path(root).is_dir():
            continue
        for skill_md in sorted(Path(root).glob("*/SKILL.md")):
            meta = parse_frontmatter(skill_md.read_text(encoding="utf-8", errors="replace"))
            name = meta.get("name") or skill_md.parent.name
            if name in found:
                continue
            found[name] = Skill(name, meta.get("description", "")[:300], skill_md)
    return found
