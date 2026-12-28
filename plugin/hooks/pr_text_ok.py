"""The one gh pr edit a dispatcher job may run: the body of its own pull request from a file the public text rules pass."""

import re
import shlex
import subprocess
from pathlib import Path
from typing import List, Optional

SPLIT = re.compile(r"(&&|\|\||[;|\n])")
REDIRECT = re.compile(r"2>&1")
GH_WORD = re.compile(r"(?i)(?:.*[\\/])?gh(?:\.exe)?")
MAX_BODY = 200_000
GH_SECONDS = 1.2


def _git(cwd: str, *args: str) -> str:
    """git's one-line answer in cwd, empty when it fails or does not answer in time."""
    try:
        done = subprocess.run(["git", "--no-optional-locks", "-C", cwd, *args], capture_output=True, text=True, timeout=GH_SECONDS)
    except (OSError, subprocess.SubprocessError):
        return ""
    return done.stdout.strip() if done.returncode == 0 else ""


def _own(number: str, cwd: str) -> bool:
    """Whether pull request number is the one for the branch checked out in cwd, read through gh; false when gh cannot say."""
    branch = _git(cwd, "branch", "--show-current")
    try:
        done = subprocess.run(["gh", "pr", "view", number, "--json", "headRefName", "--jq", ".headRefName"], capture_output=True,
                              text=True, cwd=cwd, timeout=GH_SECONDS)
    except (OSError, subprocess.SubprocessError):
        return False
    return bool(branch) and done.returncode == 0 and done.stdout.strip() == branch


def _body_file(words: List[str]) -> Optional[tuple]:
    """(the pull request number or "", the body file) of gh pr edit [N] --body-file F, with nothing else; None otherwise."""
    if len(words) < 4 or not GH_WORD.fullmatch(words[0]) or words[1:3] != ["pr", "edit"]:
        return None
    rest = words[3:]
    number = rest.pop(0) if rest and rest[0].isdigit() else ""
    if len(rest) == 2 and rest[0] in ("--body-file", "-F"):
        return number, rest[1]
    if len(rest) == 1 and rest[0].startswith("--body-file="):
        return number, rest[0].split("=", 1)[1]
    return None


def _text_clean(body: str, repo: str) -> bool:
    """Whether the repository's prose rules find nothing in the body (the checks pr-create runs on a text it posts)."""
    from agent_tools import prose_tells
    extra = prose_tells.load_extra(repo)
    return not prose_tells.check_message(body, subject=False, git_comments=False, extra=extra)


def _read_after(separator: str, segment: str) -> bool:
    """Whether a part after the edit only reads its output: a pipe into tail or head with a count and no redirect, no
    substitution and no file operand."""
    if separator != "|" or re.search(r"[$`()<>&]", segment):
        return False
    words = shlex.split(segment, posix=True)
    return bool(words) and words[0] in ("tail", "head") and all(re.fullmatch(r"[-+]?[nc]?\d+|-[nc]", w) for w in words[1:])


def passes(command: str, cwd: str) -> bool:
    """Whether the whole command is gh pr edit [N] --body-file F on this job's own pull request (no number: the checked-out
    branch's; a number: read through gh as that branch's), the text rules pass F's body, and nothing runs before it (a copy
    over F, a cd to another tree) or beside it: only a 2>&1 and a pipe into tail or head may follow. Any other form, an
    unreadable file, a hit or a fault is false, so the rule that asked refuses as it did."""
    try:
        parts = SPLIT.split(command.strip())
        words = [w for w in shlex.split(parts[0], posix=True) if not REDIRECT.fullmatch(w)]
        found = _body_file(words)
        if found is None or not all(_read_after(parts[i], parts[i + 1]) for i in range(1, len(parts) - 1, 2)):
            return False
        number, name = found
        path = Path(name) if Path(name).is_absolute() else Path(cwd) / name
        if not path.is_file() or path.stat().st_size > MAX_BODY:
            return False
        return (not number or _own(number, cwd)) and _text_clean(path.read_text(encoding="utf-8"), cwd)
    except Exception:  # trap: any fault (a quote shlex cannot read, a file, the rules) leaves the refusal in force
        return False
