"""The agent_tools commands a project's configured lane-doc files do not name, each with the file to add it to."""

import re
from pathlib import Path
from typing import List, Tuple

from agent_tools.cli_parser import build_parser
from tasks.lane_docs import LaneDocs


def _files(root: Path, patterns: Tuple[str, ...]) -> List[Path]:
    found = []
    for pattern in patterns:
        found += [p for p in sorted(root.glob(pattern)) if p.is_file()]
    return found


def missing(root: Path, rule: LaneDocs) -> List[Tuple[str, str]]:
    """(command, file to add it to) for each command no listed file names, in command order."""
    patterns, exclude = rule
    files = _files(root, patterns)
    text = "\n".join(p.read_text(encoding="utf-8", errors="replace") for p in files)
    target = files[0].relative_to(root).as_posix() if files else patterns[0]
    names = build_parser()[1]
    return [(n, target) for n in names if n not in exclude
            and not re.search(rf"(?<![\w-]){re.escape(n)}(?![\w-])", text)]
