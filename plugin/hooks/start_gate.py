"""PreToolUse hook on SendMessage: a lane's start goes only to a lane the board marks cleared."""

import os
import re
import subprocess
import sys
from pathlib import Path
from typing import List, Optional

_HERE = Path(__file__).resolve().parent
sys.path[:] = [p for p in sys.path if p and Path(p).resolve() != _HERE]
sys.path.insert(0, str(_HERE.parents[1]))

from plugin.hooks import common  # noqa: E402
from tasks.projects import CoordinationRule, ProjectError  # noqa: E402

REPO = _HERE.parents[1]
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
    name = common.start_name(common.text(common.tool_input(data).get("message")), rule)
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


def fire_prune(project: str) -> bool:
    """Starts prune --apply for the project detached and returns at once; its own log records the result, a launch that fails changes nothing; LLMORCH_NO_AUTOPRUNE set starts nothing."""
    if os.environ.get("LLMORCH_NO_AUTOPRUNE"):
        return False
    flags = (subprocess.CREATE_NO_WINDOW | subprocess.DETACHED_PROCESS) if os.name == "nt" else 0
    try:
        subprocess.Popen([sys.executable, "-m", "agent_tools", "prune", "--project", project, "--apply"], cwd=REPO,
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         creationflags=flags, start_new_session=os.name != "nt")
    except (OSError, ValueError):
        return False
    return True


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
    started = common.start_name(common.text(common.tool_input(data).get("message")), rule)
    if started and started != rule.coordinator:
        fire_prune(ns.project)
    return 0


if __name__ == "__main__":
    sys.exit(main())
