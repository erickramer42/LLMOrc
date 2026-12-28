"""A coordination board's shape against its lanes.json limits, and its edits kept inside them; git read only."""

import json
import os
import re
import subprocess
from collections import Counter
from dataclasses import dataclass
from datetime import date
from pathlib import Path

from agent_tools import board_rows, bounded, lane_config, lane_status

DATE = re.compile(r"\((\d{4}-\d{2}-\d{2})")
SUFFIX = re.compile(r"\s*\(.*\)$")
LINE_NO = re.compile(r"^line \d+: ")
CLAUSE = "; "


@dataclass(frozen=True)
class Rules:
    """The board's limits and schema, from lanes.json's board section; a rule left out is not checked."""
    file: str
    section: str
    max_lines: int
    max_line_chars: int
    max_bytes: int = 0
    headings: tuple = ()
    heading_patterns: tuple = ()
    dated: str = ""
    max_age_days: int = 1
    branch_pattern: str = ""
    columns: tuple = ()
    trim: str = ""
    trim_keep: tuple = ()


def rules(config: dict, name: str = "lanes.json") -> Rules:
    """The board section as Rules, each optional key checked; a bad one is refused with the fix."""
    section = lane_config.board(config, name)
    words = {k: section[k] for k in ("file", "section", "max_lines", "max_line_chars")}
    if "max_bytes" in section:
        words["max_bytes"] = _whole(section["max_bytes"], "max_bytes", name)
    for key in ("headings", "heading_patterns", "columns", "trim_keep"):
        if key in section:
            words[key] = _strings(section[key], key, name)
    for key in ("dated", "trim", "branch_pattern"):
        if key in section:
            if not isinstance(section[key], str) or not section[key].strip():
                raise lane_config.LaneConfigError(f"{name}: board.{key} is a non-empty string")
            words[key] = section[key]
    if "max_age_days" in section:
        words["max_age_days"] = _whole(section["max_age_days"], "max_age_days", name)
    for pattern in [*words.get("heading_patterns", ()), words.get("branch_pattern", "")]:
        try:
            compiled = re.compile(pattern)
        except re.error as exc:
            raise lane_config.LaneConfigError(f"{name}: board pattern {pattern!r} is not a regex: {exc}") from None
        if pattern == words.get("branch_pattern") and compiled.groups != 1:
            raise lane_config.LaneConfigError(f"{name}: board.branch_pattern has one group, the branch name")
    return Rules(**words)


def _whole(value, key: str, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise lane_config.LaneConfigError(f"{name}: board.{key} is a whole number, 1 or more")
    return value


def _strings(value, key: str, name: str) -> tuple:
    if not isinstance(value, list) or not all(isinstance(v, str) and v.strip() for v in value):
        raise lane_config.LaneConfigError(f"{name}: board.{key} is a list of non-empty strings")
    return tuple(value)


def size_problems(text: str, r: Rules) -> list[str]:
    """The limits a text breaks: lines, bytes and each over-long line."""
    lines = text.splitlines()
    out = []
    if len(lines) > r.max_lines:
        out.append(f"{len(lines)} lines (max {r.max_lines}): move follow-ups to the roadmap, drop done items")
    size = len(text.encode("utf-8"))
    if r.max_bytes and size > r.max_bytes:
        out.append(f"{size} bytes (max {r.max_bytes})")
    out += [f"line {n}: {len(line)} chars (max {r.max_line_chars}): split or point to a brief"
            for n, line in enumerate(lines, 1) if len(line) > r.max_line_chars]
    return out


def same_heading(line: str, heading: str) -> bool:
    """The line is the heading as written, or the heading is the short name of a line with a trailing "(...)"."""
    line = line.rstrip()
    return line == heading.rstrip() or SUFFIX.sub("", line).rstrip() == heading.rstrip()


def heading_ok(line: str, r: Rules) -> bool:
    head = SUFFIX.sub("", line) if line.startswith("## ") else line
    return head in r.headings or any(re.match(p, head) for p in r.heading_patterns)


def shape_problems(text: str, r: Rules, today: date) -> list[str]:
    """Size, headings, the dated section's age and the table's columns."""
    return size_problems(text, r) + form_problems(text, r, today)


def form_problems(text: str, r: Rules, today: date) -> list[str]:
    """Shape without size: headings, the dated section's age and the table's columns."""
    out = []
    lines = text.splitlines()
    if r.headings or r.heading_patterns:
        out += [f"line {n}: heading '{line}' is not one of the fixed sections"
                for n, line in enumerate(lines, 1) if line.startswith("#") and not heading_ok(line, r)]
    if r.dated:
        out += _age(lines, r, today)
    if r.columns:
        out += _column_problems(lines, r)
    return out


def new_form_problems(old: str, new: str, r: Rules, today: date | None = None) -> list[str]:
    """The shape problems `new` has that `old` did not, matched without their line numbers so a problem that only
    moved down a line is not new; a problem the board already had never blocks an unrelated edit."""
    today = today or date.today()
    held = Counter(LINE_NO.sub("", p) for p in form_problems(old, r, today))
    out = []
    for problem in form_problems(new, r, today):
        key = LINE_NO.sub("", problem)
        if held[key] > 0:
            held[key] -= 1
        else:
            out.append(problem)
    return out


def _age(lines: list[str], r: Rules, today: date) -> list[str]:
    for line in lines:
        if same_heading(line, r.dated):
            found = DATE.search(line[len(r.dated):])
            if not found:
                continue
            try:
                dated = date.fromisoformat(found.group(1))
            except ValueError:
                return [f"'{r.dated}' is dated {found.group(1)}, not a date: write it as YYYY-MM-DD"]
            if (today - dated).days > r.max_age_days:
                return [f"'{r.dated}' is dated {found.group(1)}: rewrite it for today"]
    return []


def _column_problems(lines: list[str], r: Rules) -> list[str]:
    start = next((i for i, line in enumerate(lines) if line.strip() == r.section), None)
    if start is None:
        return [f"no {r.section} heading: add it with the table | {' | '.join(r.columns)} |"]
    out, seen = [], 0
    for i in range(start + 1, len(lines)):
        line = lines[i]
        if line.startswith("#") or (seen and not line.startswith("|")):
            break
        if not line.startswith("|"):
            continue
        seen += 1
        cells = board_rows.cells(line)
        if seen == 1 and tuple(cells) != r.columns:
            out.append(f"line {i + 1}: the header is | {' | '.join(cells)} |, not | {' | '.join(r.columns)} |")
        elif len(cells) != len(r.columns) and not board_rows._is_rule(line):
            out.append(f"line {i + 1}: {len(cells)} cells, the table has {len(r.columns)}: "
                       f"a | inside a cell splits it, write it as /")
    return out


def _git(root, args: list[str], run) -> int:
    try:
        done = (run or bounded.run)(["git", "--no-optional-locks", "-C", str(root), *args],
                                    capture_output=True, check=False, timeout=bounded.GIT_SECS)
    except subprocess.TimeoutExpired:
        raise lane_status.LaneStatusError(
            bounded.gave_no_answer(f"git {args[0]} in {root}", bounded.GIT_SECS, "git")) from None
    return done.returncode


def branch_problems(text: str, r: Rules, root, run=None) -> list[str]:
    """Each branch the board names that git has nowhere, or that the trunk already holds."""
    if not r.branch_pattern:
        return []
    return _named_problems(sorted(set(re.findall(r.branch_pattern, text))), root, run)


def new_branch_problems(old: str, new: str, r: Rules, root, run=None) -> list[str]:
    """The branch problems of the branches `new` names that `old` did not: a branch the old board already named never
    blocks an unrelated edit. A git lookup that gives no answer is one problem, so nothing is written on a guess."""
    if not r.branch_pattern:
        return []
    names = sorted(set(re.findall(r.branch_pattern, new)) - set(re.findall(r.branch_pattern, old)))
    if not names:
        return []
    try:
        return _named_problems(names, root, run)
    except lane_status.LaneStatusError as exc:
        return [f"the branches {', '.join(names)} could not be checked: {' '.join(str(exc).split())}"]


def _named_problems(names: list[str], root, run) -> list[str]:
    top = lane_status.trunk(root, run)
    out = []
    for name in names:
        ref = f"refs/remotes/origin/{name}"
        if _git(root, ["rev-parse", "-q", "--verify", ref], run) != 0:
            ref = f"refs/heads/{name}"
            if _git(root, ["rev-parse", "-q", "--verify", ref], run) != 0:
                out.append(f"{name}: no such branch here or on origin: drop its line")
                continue
        if top and _git(root, ["merge-base", "--is-ancestor", ref, top], run) == 0:
            out.append(f"{name}: merged into {top.removeprefix('refs/remotes/')}: drop its line")
    return out


def check(text: str, r: Rules, root, today: date | None = None, run=None) -> list[str]:
    return shape_problems(text, r, today or date.today()) + branch_problems(text, r, root, run)


def path_of(root: Path, r: Rules) -> Path:
    return (Path(root) / r.file).resolve()


def hook_target(stdin_text: str, board: Path) -> bool:
    """True when an edit hook's JSON names the board file as the edited path."""
    try:
        edited = json.loads(stdin_text).get("tool_input", {}).get("file_path", "")
    except (ValueError, AttributeError):
        return False
    if not isinstance(edited, str) or not edited:
        return False
    return os.path.normcase(str(Path(edited).resolve())) == os.path.normcase(str(board))
