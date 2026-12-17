"""PreToolUse hook on SendMessage: a lane's start goes only to a lane the board marks cleared."""

import re
import sys
from pathlib import Path
from typing import List, Optional

_HERE = Path(__file__).resolve().parent
sys.path[:] = [p for p in sys.path if p and Path(p).resolve() != _HERE]
sys.path.insert(0, str(_HERE.parents[1]))

from plugin.hooks import common  # noqa: E402
from tasks.projects import CoordinationRule, ProjectError  # noqa: E402


def start_name(message: str, rule: CoordinationRule) -> Optional[str]:
    """The lane a message starts ("You are lane2 ..."), or None for any other message."""
    found = re.match(rf"\s*You are ({re.escape(rule.lane_prefix)}-?\d+)\b", message)
    return found.group(1).replace("-", "") if found else None


CLEARED = re.compile(r"(?<!\bnot )(?<!n't )\bcleared\b", re.I)


def cells_of(line: str) -> List[str]:
    return [c.strip() for c in line.split("|")]


def row_for(name: str, board: str) -> Optional[List[str]]:
    for line in board.splitlines():
        cells = cells_of(line)
        if len(cells) > 2 and cells[1] == name:
            return cells
    return None


def column_of(board: str, column: str) -> Optional[int]:
    for line in board.splitlines():
        cells = cells_of(line)
        if column in cells[1:-1]:
            return cells.index(column)
    return None


def is_cleared(name: str, board: str, rule: CoordinationRule) -> Optional[bool]:
    """Whether the lane's row says cleared; None when the status column is not in the board's header."""
    row = row_for(name, board)
    if rule.status_column is None:
        return bool(row and CLEARED.search(" | ".join(row[2:])))
    index = column_of(board, rule.status_column)
    if index is None:
        return None
    return bool(row and len(row) > index and row[index].lower() == "cleared")


def decide(data: dict, rule: CoordinationRule, board: str) -> Optional[str]:
    """None to let the message go, else the refusal."""
    name = start_name(common.text(common.tool_input(data).get("message")), rule)
    if name is None or name == rule.coordinator:
        return None
    cleared = is_cleared(name, board, rule)
    if cleared:
        return None
    if cleared is None:
        return (f"denied: {rule.board_file} has no table column named {rule.status_column!r}, so no start can "
                "pass: fix coordination.board.status_column or the board's header row.")
    return (f"denied: {name} is not marked cleared on the board ({rule.board_file}). One task per start: "
            f"report, the owner clears, mark {name}'s row in {rule.board_file} 'cleared', then send the start.")


def main(argv=None) -> int:
    ns = common.parse(argv)
    data = common.stdin_json()
    try:
        rule = common.load(ns)
    except ProjectError as exc:
        if not re.match(r"\s*You are \w", common.text(common.tool_input(data).get("message"))):
            return 0
        print(f"denied: the start gate cannot read its rule: {exc}", file=sys.stderr)
        return 2
    try:
        board = (rule.state_dir / rule.board_file).read_text(encoding="utf-8")
    except OSError:
        board = ""
    why = decide(data, rule, board)
    if why:
        print(why, file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
