"""PreToolUse hook on SendMessage: a lane's start goes only to a lane the board marks cleared."""

import re
import sys
from pathlib import Path
from typing import Optional

_HERE = Path(__file__).resolve().parent
sys.path[:] = [p for p in sys.path if p and Path(p).resolve() != _HERE]
sys.path.insert(0, str(_HERE.parents[1]))

from plugin.hooks import common  # noqa: E402
from tasks.projects import CoordinationRule, ProjectError  # noqa: E402


def start_name(message: str, rule: CoordinationRule) -> Optional[str]:
    """The lane a message starts ("You are lane2 ..."), or None for any other message."""
    found = re.match(rf"\s*You are ({re.escape(rule.lane_prefix)}-?\d+)\b", message)
    return found.group(1).replace("-", "") if found else None


def row_for(name: str, board: str) -> Optional[str]:
    for line in board.splitlines():
        cells = [c.strip() for c in line.split("|")]
        if len(cells) > 2 and cells[1] == name:
            return line
    return None


def decide(data: dict, rule: CoordinationRule, board: str) -> Optional[str]:
    """None to let the message go, else the refusal."""
    name = start_name(common.text(common.tool_input(data).get("message")), rule)
    if name is None or name == rule.coordinator:
        return None
    row = row_for(name, board)
    if row and any(c.lower() == "cleared" for c in (c.strip() for c in row.split("|")[2:])):
        return None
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
