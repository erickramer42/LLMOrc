"""PostToolUse hook, on for a job armed by dispatch.multi_read: after four turns in a row that each made one search or read call, one line names `where --grep --read`, which does several in one call; it advises and never refuses (ADR-0219)."""

import json
import os
import re
import sys
import tempfile
from pathlib import Path
from typing import List, Optional, Tuple

_HERE = Path(__file__).resolve().parent
sys.path[:] = [p for p in sys.path if p and Path(p).resolve() != _HERE]
sys.path.insert(0, str(_HERE.parents[1]))

from plugin.hooks import common, where_hint  # noqa: E402
from tasks import job_guard  # noqa: E402

RUN = 4
TAIL = 1_000_000
SEARCH_TOOLS = {"Read", "Grep", "Glob"}
SHELLS = ("Bash", "PowerShell")
SEARCH_PROGRAMS = where_hint.GREPS | where_hint.READERS | {"git-grep", "ls", "dir", "find", "wc", "sed"}
REDIRECTS = {">", ">>", ">|", "&>", "&>>", ">&"}
NULL_TARGETS = {"/dev/null", "nul", "$null"}
FIND_ACTIONS = {"-delete", "-exec", "-execdir", "-ok", "-okdir", "-fprint", "-fprint0", "-fprintf", "-fls"}
Call = Tuple[str, dict]


def writes_a_file(tokens: List[str]) -> bool:
    """Whether the simple command sends output to a file: a `>`, `>>` or like token not aimed at the null device or, for `>&`,
    at another descriptor (`2>&1`)."""
    for at, token in enumerate(tokens):
        target = tokens[at + 1] if at + 1 < len(tokens) else ""
        if token in REDIRECTS and target.lower() not in NULL_TARGETS and not (token == ">&" and (target.isdigit() or target == "-")):
            return True
    return False


def sed_in_place(args: List[str]) -> bool:
    """Whether sed edits its files: `--in-place[=SUFFIX]`, or `-i` alone or in a cluster such as `-ni` (an `e`, `f` or `l`
    takes the rest of a cluster as its value)."""
    for arg in args:
        if arg.startswith("--in-place"):
            return True
        if arg.startswith("-") and not arg.startswith("--"):
            for letter in arg[1:]:
                if letter == "i":
                    return True
                if letter in "efl":
                    break
    return False


def is_search_or_read(call: Call) -> bool:
    """Whether the call only searches or reads: a Read, Grep or Glob, or a shell command all of whose parts are a search, a
    reader, a listing, a `find` that deletes, runs and writes nothing or a `sed -n` that edits nothing, or the `where` command
    itself, none sending its output to a file."""
    name, given = call
    if name in SEARCH_TOOLS:
        return True
    if name not in SHELLS:
        return False
    parts = where_hint.segments(common.text(given.get("command")))
    if not parts:
        return False
    for tokens in parts:
        program, args = where_hint.program(tokens)
        if writes_a_file(tokens):
            return False
        if program == "find":
            if FIND_ACTIONS.intersection(args):
                return False
        elif program == "sed":
            if "-n" not in args or sed_in_place(args):
                return False
        elif program in ("python", "python3", "py"):
            if not any(a.replace("\\", "/").endswith("agent_tools") for a in args) or "where" not in args:
                return False
        elif program not in SEARCH_PROGRAMS:
            return False
    return True


def turns(path: Path) -> List[Tuple[str, List[Call]]]:
    """The main conversation's assistant turns at the end of the transcript, oldest first, each (the message id, its tool calls);
    a turn is one API message however many rows repeat it, a helper's rows are not the job's turns."""
    try:
        with path.open("rb") as handle:
            size = handle.seek(0, os.SEEK_END)
            handle.seek(max(0, size - TAIL))
            chunk = handle.read()
            cut = size > TAIL
    except OSError:
        return []
    if cut:
        chunk = chunk[chunk.find(b"\n") + 1:]
    found: List[Tuple[str, List[Call]]] = []
    at = {}
    for raw in chunk.splitlines():
        try:
            row = json.loads(raw.decode("utf-8", errors="replace"))
        except ValueError:
            continue
        message = row.get("message") if isinstance(row, dict) else None
        if not isinstance(message, dict) or row.get("type") != "assistant" or row.get("isSidechain"):
            continue
        key = str(message.get("id") or row.get("uuid") or len(found))
        if key not in at:
            at[key] = len(found)
            found.append((key, []))
        content = message.get("content")
        for block in content if isinstance(content, list) else []:
            if isinstance(block, dict) and block.get("type") == "tool_use":
                given = block.get("input")
                found[at[key]][1].append((common.text(block.get("name")), given if isinstance(given, dict) else {}))
    return found


def run_of(found: List[Tuple[str, List[Call]]]) -> int:
    """How many of the latest turns in a row made exactly one call, a search or a read."""
    n = 0
    for _, calls in reversed(found):
        if len(calls) != 1 or not is_search_or_read(calls[0]):
            break
        n += 1
    return n


def hint(count: int) -> str:
    root = str(_HERE.parents[1]).replace("\\", "/")
    return (f'single_reads: the last {count} turns each made one search or read call; `python "{root}/agent_tools" where '
            "--grep <regex> --grep <regex> --read <path>:<first>-<last> --read <path>` runs several searches and file ranges in one "
            "call and names what it cut (a hint: nothing is refused)")


def marker(data: dict, folder: Optional[Path] = None) -> Path:
    raw = common.text(data.get("session_id")) or Path(common.text(data.get("transcript_path"))).stem
    return (folder or Path(tempfile.gettempdir())) / f"single_reads-{re.sub(r'[^A-Za-z0-9_-]', '', raw)}.json"


def main(argv=None, folder: Optional[Path] = None) -> int:
    common.parse(argv)
    if not os.environ.get(job_guard.MULTI_READ_ENV, "").strip():
        return 0
    data = common.stdin_json()
    transcript = common.text(data.get("transcript_path"))
    if not transcript:
        return 0
    found = turns(Path(transcript))
    count = run_of(found)
    if count < RUN:
        return 0
    first = found[len(found) - count + RUN - 1][0]
    done = marker(data, folder)
    try:
        if json.loads(done.read_text(encoding="utf-8")).get("said") == first:
            return 0
    except (OSError, ValueError, AttributeError):
        pass
    try:
        done.write_text(json.dumps({"said": first}), encoding="utf-8")
    except OSError:
        return 0  # trap: a line that cannot be marked said would repeat on every call
    print(json.dumps({"hookSpecificOutput": {"hookEventName": "PostToolUse", "additionalContext": hint(count)}}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
