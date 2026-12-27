"""PreToolUse hook on Edit, Write and MultiEdit: a board edit that marks a lane cleared passes only when the lane's worktrees hold no unpushed commits and no uncommitted files."""

import os
import re
import sys
from pathlib import Path
from typing import List, Optional

_HERE = Path(__file__).resolve().parent
sys.path[:] = [p for p in sys.path if p and Path(p).resolve() != _HERE]
sys.path.insert(0, str(_HERE.parents[1]))

from plugin.hooks import common, start_gate  # noqa: E402
from tasks.projects import CoordinationRule, ProjectError  # noqa: E402


def same_file(path: str, rule: CoordinationRule) -> bool:
    board = rule.state_dir / rule.board_file
    return bool(path) and os.path.normcase(os.path.realpath(path)) == os.path.normcase(os.path.realpath(board))


def after(data: dict, before: str) -> Optional[str]:
    """The board text the call leaves, or None when the call's input says nothing about it."""
    given = common.tool_input(data)
    if data.get("tool_name") == "Write":
        return common.text(given.get("content")) if isinstance(given.get("content"), str) else None
    edits = given.get("edits") if data.get("tool_name") == "MultiEdit" else [given]
    text = before
    for edit in edits if isinstance(edits, list) else []:
        if not isinstance(edit, dict) or not isinstance(edit.get("old_string"), str) or not isinstance(edit.get("new_string"), str):
            return None
        old, new = edit["old_string"], edit["new_string"]
        text = text.replace(old, new) if edit.get("replace_all") else text.replace(old, new, 1)
    return text


def lanes_of(board: str, rule: CoordinationRule) -> List[str]:
    found = [cells[1] for cells in map(start_gate.cells_of, board.splitlines()) if len(cells) > 2]
    return list(dict.fromkeys(n for n in found if re.fullmatch(rf"{re.escape(rule.lane_prefix)}-?\d+", n) and n != rule.coordinator))


def marked(name: str, board: str, rule: CoordinationRule) -> bool:
    return bool(start_gate.is_cleared(name, board, rule) or start_gate.carried_slug(name, board, rule))


def newly_cleared(old: str, new: str, rule: CoordinationRule) -> List[str]:
    """The lanes whose row the new board marks cleared and the old one did not."""
    return [n for n in lanes_of(new, rule) if marked(n, new, rule) and not marked(n, old, rule)]


def main(argv=None) -> int:
    ns = common.parse(argv)
    data = common.stdin_json()
    try:
        rule = common.load(ns)
    except ProjectError:
        return 0
    if not same_file(common.text(common.tool_input(data).get("file_path")), rule):
        return 0
    try:
        before = (rule.state_dir / rule.board_file).read_text(encoding="utf-8")
    except OSError:
        before = ""
    new = after(data, before)
    if new is None:
        return 0
    for lane in newly_cleared(before, new, rule):
        why = common.lane_gate(ns, "clear", lane)
        if why:
            print(why, file=sys.stderr)
            return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
