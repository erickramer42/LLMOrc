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
from tasks import hidden_console  # noqa: E402
from tasks.projects import CoordinationRule, ProjectError  # noqa: E402

REPO = _HERE.parents[1]
CLEARED = re.compile(r"(?<!\bnot )(?<!n't )\bcleared\b", re.I)
FOLD = re.compile(r"^[ \t]*Fold:[ \t]*(.+)$", re.I | re.M)
NEXT = re.compile(r"\bnext:\s*([a-z0-9][a-z0-9-]*)", re.I)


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


def carried_slug(name: str, board: str, rule: CoordinationRule) -> Optional[str]:
    """The slug a cleared row carries as 'next: <slug>'; None for any other row or an unreadable status column."""
    row = row_for(name, board)
    if rule.status_column is None:
        text = " | ".join(row[2:]) if row else ""
        cleared = bool(CLEARED.search(text))
    else:
        index = column_of(board, rule.status_column)
        if not row or index is None or len(row) <= index:
            return None
        text = row[index]
        cleared = text.lower().startswith("cleared")
    found = NEXT.search(text) if cleared else None
    return found.group(1) if found else None


def names_slug(message: str, slug: str) -> bool:
    return bool(re.search(rf"(?<![\w-]){re.escape(slug)}(?![\w-])", message, re.I))


def fold_parts(message: str) -> int:
    """The parts a start's `Fold:` line names, split at commas and semicolons; 0 without the line."""
    found = FOLD.search(message)
    return len([p for p in re.split(r"[;,]", found.group(1)) if p.strip()]) if found else 0


def fold_refusal(message: str, rule: CoordinationRule) -> Optional[str]:
    parts = fold_parts(message)
    if parts <= rule.fold_parts:
        return None
    return (f"denied: the start's Fold: line names {parts} parts and a fold takes at most {rule.fold_parts} "
            f"(coordination.fold_parts): split the fold into folds of {rule.fold_parts} parts or fewer, one start each.")


def decide(data: dict, rule: CoordinationRule, board: str) -> Optional[str]:
    """None to let the message go, else the refusal: the board's, then the fold cap's."""
    message = common.text(common.tool_input(data).get("message"))
    return board_refusal(data, rule, board) or (fold_refusal(message, rule) if common.start_name(message, rule) not in (None, rule.coordinator) else None)


def board_refusal(data: dict, rule: CoordinationRule, board: str) -> Optional[str]:
    """None to let the message go, else the refusal."""
    message = common.text(common.tool_input(data).get("message"))
    name = common.start_name(message, rule)
    if name is None or name == rule.coordinator:
        return None
    slug = carried_slug(name, board, rule)
    if slug:
        if names_slug(message, slug):
            return None
        return (f"denied: {name}'s row in {rule.board_file} carries {slug!r} ('next: <slug>' on a cleared row), "
                f"but the start does not name it: send the start for {slug} or change the row.")
    cleared = is_cleared(name, board, rule)
    if cleared:
        return None
    if cleared is None:
        return (f"denied: {rule.board_file} has no table column named {rule.status_column!r}, so no start can "
                "pass: fix coordination.board.status_column or the board's header row.")
    return (f"denied: {name} is not marked cleared on the board ({rule.board_file}). One task per start: "
            f"report, the owner clears, mark {name}'s row in {rule.board_file} 'cleared' (or 'cleared; next: <slug>', the slug "
            f"named in the start), then send the start.")


def fire_prune(project: str) -> bool:
    """Starts prune --apply for the project detached and returns at once; its own log records the result, a launch that fails changes nothing; LLMORCH_NO_AUTOPRUNE set starts nothing."""
    if os.environ.get("LLMORCH_NO_AUTOPRUNE"):
        return False
    try:
        subprocess.Popen([sys.executable, "-m", "agent_tools", "tidy", "--prune", "--project", project, "--apply"], cwd=REPO,
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         creationflags=hidden_console.flags(), start_new_session=os.name != "nt")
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
    message = common.text(common.tool_input(data).get("message"))
    started = common.start_name(message, rule)
    if started and started != rule.coordinator:
        why = common.lane_gate(ns, "start", started, message)
        if why:
            print(why, file=sys.stderr)
            return 2
        fire_prune(ns.project)
    return 0


if __name__ == "__main__":
    sys.exit(main())
