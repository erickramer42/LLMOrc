"""The features a precheck range touches, read from the project's stored feature index; a note, never a gate."""

import json
from typing import Callable, List, Optional

from agent_tools import features

CAP = 10


def block(project: str, changed: List[str], result: Callable) -> Optional[tuple]:
    """A note listing the features the changed paths touch; None when the project has no index or nothing changed."""
    path = features.default_path(project)
    if not path.is_file() or not changed:
        return None
    try:
        found = features.touching(json.loads(path.read_text(encoding="utf-8")), changed)
    except (OSError, ValueError, KeyError, TypeError):
        return result("blast-radius", "note", [f"cannot read the feature index at {path}: run "
                                                f"{features.FIX.format(name=project)}"])
    if not found:
        return None
    lines = [f"{r['id']}: {r['entry']} ({'own' if r['files'] else 'core'})" for r in found[:CAP]]
    if len(found) > CAP:
        lines.append(f"+{len(found) - CAP} more")
    return result("blast-radius", "note", [f"{len(found)} features touch {len(changed)} paths"] + lines)
