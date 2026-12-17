"""The coordination kit's text half: the coordinator and lane skills and the silent-terminal output style, rendered from a project's coordination block (ADR-0138)."""

import re
from pathlib import Path
from typing import Dict

from tasks.projects import CoordinationRule

PLUGIN_DIR = Path(__file__).resolve().parent
MARKER = "Installed by `python plugin coord`; a rerun replaces edits to this file."
PLACEHOLDER = re.compile(r"\{([a-z_]+)\}")


def values(rule: CoordinationRule, board: str) -> Dict[str, str]:
    return {"lane_prefix": rule.lane_prefix, "coordinator": rule.coordinator, "board": board,
            "report_lines": str(rule.report_lines)}


def render(text: str, given: Dict[str, str]) -> str:
    return PLACEHOLDER.sub(lambda m: given.get(m.group(1), m.group(0)), text)


def planned(spec: dict, root: Path, given: Dict[str, str]) -> Dict[Path, str]:
    """Each file's target path and rendered text: skills under each skills folder, styles under each style folder."""
    kit, where = spec["coordination"], spec["install"]
    out = {}
    for kind, folders, name in (("skills", where["skills_dirs"], lambda n: Path(n) / "SKILL.md"),
                                ("output_styles", where["output_styles_dirs"], lambda n: Path(n + ".md"))):
        for item in kit[kind]:
            text = render((PLUGIN_DIR / item["source"]).read_text(encoding="utf-8"), given).rstrip("\n")
            for folder in folders:
                out[root / folder / name(item["name"])] = f"{text}\n\n{MARKER}\n"
    return out


def state(path: Path, text: str, uninstall: bool = False) -> str:
    """What a write does: created, unchanged, updated (a file the plugin wrote that differs) or kept (a file it did not write); an uninstall removes the files it wrote."""
    if uninstall:
        return "removed" if owned(path) else "kept" if path.exists() else "unchanged"
    if not path.exists():
        return "created"
    have = path.read_text(encoding="utf-8", errors="replace")
    return "unchanged" if have == text else "updated" if MARKER in have else "kept"


def owned(path: Path) -> bool:
    return path.is_file() and MARKER in path.read_text(encoding="utf-8", errors="replace")
