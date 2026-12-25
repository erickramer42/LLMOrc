"""A project's per-skill config blocks (ADR-0160): each plugin skill's values, read from the project's `skills` entry."""

import json
import re
from pathlib import Path
from typing import Tuple

Config = Tuple[Tuple[str, Tuple[Tuple[str, str], ...]], ...]
KEY = re.compile(r"[a-z][a-z_]*")
MANIFEST = Path(__file__).resolve().parent.parent / "plugin" / "plugin.json"


def known() -> Tuple[str, ...]:
    """The config names the manifest's skills read: the coordination skills and the install skills."""
    spec = json.loads(MANIFEST.read_text(encoding="utf-8"))
    return tuple(i["config"] for i in [*spec["coordination"]["skills"], *spec["skills"]] if "config" in i)


def parse(entry, name: str) -> Config:
    """Skill name to its values; ValueError names the fix for a skill the plugin lacks, a key that is not a placeholder name or a value that is not text."""
    if entry is None:
        return ()
    if not isinstance(entry, dict):
        raise ValueError(f"project {name!r}: skills takes an object of skill name to its values, for example "
                         "{\"dead-code\": {\"entry_points\": \"...\"}}")
    out = []
    for skill, block in entry.items():
        if skill not in known():
            raise ValueError(f"project {name!r}: skills.{skill} is not a skill the plugin has; the skills are {', '.join(known())}")
        if not isinstance(block, dict) or not all(KEY.fullmatch(k) and isinstance(v, str) and v.strip() for k, v in block.items()):
            raise ValueError(f"project {name!r}: skills.{skill} takes an object of lower-case keys with non-empty text values")
        out.append((skill, tuple((k, v.strip()) for k, v in block.items())))
    return tuple(out)
