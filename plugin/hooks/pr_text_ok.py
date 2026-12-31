"""The one gh pr edit a dispatcher job may run: the body of its own pull request from a file the public text rules pass, alone or with the reads around it a job runs in one call (a cd into its own tree first; a git read or push, a gh pr view, a ci-wait or a tail after it)."""

import os
import re
import shlex
import subprocess
from pathlib import Path
from typing import List, Optional, Tuple

from plugin.hooks import shell_commands, shell_text

REDIRECT = re.compile(r"2>&1")
GH_WORD = re.compile(r"(?i)(?:.*[\\/])?gh(?:\.exe)?")
GH_READS = (["pr", "view"], ["pr", "checks"], ["pr", "status"], ["pr", "list"], ["pr", "diff"])
RUNTIME_RUNNER = re.compile(r"(?:[A-Za-z]:)?/[\w./ -]*/mcp_records/dispatch/[\w-]+/runtime/[0-9a-f]{12}/scripts/run_tasks\.py")
ORIGIN = re.compile(r"^(?:[a-z][a-z0-9+.-]*://)?(?:[^/@:\s]+@)?[\w-]+(?:\.[\w-]+)+[:/]([\w.-]+/[\w.-]+?)(?:\.git)?/?$", re.I)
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


def _origin(cwd: str) -> str:
    """The owner/name of the repository cwd's origin names, lower case; empty when it names none."""
    found = ORIGIN.search(_git(cwd, "config", "--get", "remote.origin.url"))
    return found.group(1).lower() if found else ""


def _body_file(words: List[str], cwd: str) -> Optional[tuple]:
    """(the pull request number or "", the body file) of gh pr edit [N] --body-file F [--repo this repository's own], with
    nothing else; None otherwise."""
    if len(words) < 4 or not GH_WORD.fullmatch(words[0]) or words[1:3] != ["pr", "edit"]:
        return None
    rest, number, body, repo = words[3:], "", None, None
    if rest and rest[0].isdigit():
        number = rest.pop(0)
    while rest:
        word = rest.pop(0)
        if word in ("--body-file", "-F", "--repo", "-R") and rest:
            value = rest.pop(0)
        elif word.startswith(("--body-file=", "--repo=")):
            word, value = word.split("=", 1)
        else:
            return None
        if word in ("--body-file", "-F") and body is None:
            body = value
        elif word in ("--repo", "-R") and repo is None:
            repo = value
        else:
            return None
    if body is None or (repo is not None and (not _origin(cwd) or repo.lower() != _origin(cwd))):
        return None
    return number, body


def _text_clean(body: str, repo: str) -> bool:
    """Whether the repository's prose rules find nothing in the body (the checks pr-create runs on a text it posts)."""
    from agent_tools import prose_tells
    extra = prose_tells.load_extra(repo)
    return not prose_tells.check_message(body, subject=False, git_comments=False, extra=extra)


def _body_ok(name: str, cwd: str) -> bool:
    """Whether the body file is there, not over MAX_BODY, and the prose rules find nothing in it."""
    path = Path(name) if Path(name).is_absolute() else Path(cwd) / name
    return path.is_file() and path.stat().st_size <= MAX_BODY and _text_clean(path.read_text(encoding="utf-8"), cwd)


def split(command: str) -> Optional[List[str]]:
    """The command as [part, separator, part, ...], split at && || ; | and a newline outside quotes; None for a quote left open, a
    substitution, a heredoc or an escape outside single quotes, which this does not follow."""
    if "$(" in command or "`" in command or "<<" in command:
        return None
    out, current, quote, i = [], [], "", 0
    while i < len(command):
        c = command[i]
        if c == "\\" and quote != "'":
            return None
        if quote:
            quote = "" if c == quote else quote
        elif c in "'\"":
            quote = c
        elif c in ";|&\n" and (c != "&" or command[i:i + 2] == "&&"):
            width = 2 if command[i:i + 2] in ("&&", "||") else 1
            out += ["".join(current).strip(), command[i:i + width]]
            current, i = [], i + width
            continue
        current.append(c)
        i += 1
    return None if quote else out + ["".join(current).strip()]


def _read_after(separator: str, segment: str) -> bool:
    """Whether a part after the edit only reads its output: a pipe into tail or head with a count and no redirect, no
    substitution and no file operand."""
    if separator != "|" or re.search(r"[$`()<>&]", segment):
        return False
    words = shlex.split(segment, posix=True)
    return bool(words) and words[0] in ("tail", "head") and all(re.fullmatch(r"[-+]?[nc]?\d+|-[nc]", w) for w in words[1:])


def _companion(separator: str, segment: str) -> bool:
    """Whether a part after the edit is one a job runs with it: the tail or head of its output, or a read (a git read or a
    push, a grep, a cat, a gh pr view, checks, status, list or diff, or this runtime's ci-wait)."""
    from plugin.hooks import deny_narrow, job_hints
    segment = deny_narrow.QUIET.sub(" ", segment).strip()
    if _read_after(separator, segment):
        return True
    try:
        words = shlex.split(segment, posix=True)
    except ValueError:
        return False
    if not words:
        return False
    if GH_WORD.fullmatch(words[0]):
        return words[1:3] in GH_READS and "--web" not in words and not re.search(r"[<>]", segment)
    if words[0] in ("python", "python3", "py") and words[2:3] == ["ci-wait"] and len(words) > 1 and (
            words[1].replace("\\", "/") == f"{job_hints.ROOT}/scripts/run_tasks.py" or RUNTIME_RUNNER.fullmatch(words[1].replace("\\", "/"))):
        return not re.search(r"[<>$`()]", segment)
    return deny_narrow.inert(segment, shell_commands.lines(shell_text.read(segment).texts), deny_narrow.GIT_READS | {"push"})


def _own_tree(segment: str, cwd: str) -> Optional[str]:
    """The folder the part reaches when it is a cd into the tree cwd is in (its top or cwd itself), nothing else; None otherwise."""
    words = segment.split()
    if len(words) != 2 or words[0] != "cd" or not cwd:
        return None
    target = words[1].strip("\"'")
    path = target if os.path.isabs(target) or re.match(r"[A-Za-z]:", target) else os.path.join(cwd, target)
    real = os.path.realpath(path)
    own = {os.path.normcase(os.path.realpath(cwd)), os.path.normcase(os.path.realpath(_git(cwd, "rev-parse", "--show-toplevel") or cwd))}
    return real if os.path.normcase(real) in own else None


def _edit(parts: List[str], cwd: str) -> Optional[Tuple[int, tuple, str]]:
    """(the index of the part that is the edit, its number and body file, the folder it runs in) when the call is the edit with
    only a cd into the tree before it, the edit's --repo and body file read from the folder that cd reached; None when there
    is none, more than one, or anything else before it."""
    from plugin.hooks import deny_narrow
    reached = _own_tree(parts[0], cwd) if len(parts) > 2 and parts[1] == "&&" else None
    found = []
    for i in range(0, len(parts), 2):
        words = [w for w in shlex.split(deny_narrow.QUIET.sub(" ", parts[i]), posix=True) if not REDIRECT.fullmatch(w)]
        edit = _body_file(words, reached if i and reached else cwd)
        if edit is not None:
            found.append((i, edit))
    if len(found) != 1:
        return None
    i, edit = found[0]
    if i and not (i == 2 and reached):
        return None
    return i, edit, reached if i else cwd


def passes(command: str, cwd: str) -> bool:
    """Whether the whole command is gh pr edit [N] --body-file F on this job's own pull request (no number: the checked-out
    branch's; a number: read through gh as that branch's; a --repo only when it is the origin's), the text rules pass F's
    body, and nothing else runs but a cd into this tree before it and, after it, a tail or head of its output, a git read or
    push, a grep or cat, a gh pr view, checks, status, list or diff, or this runtime's ci-wait. F, the branch and the origin
    are read from the folder the edit runs in (the one a cd before it reached). Any other form, an unreadable file, a hit or a
    fault is false, so the rule that asked refuses as it did."""
    try:
        parts = split(command.strip())
        if parts is None:
            return False
        found = _edit(parts, cwd)
        if found is None or not all(_companion(parts[i], parts[i + 1]) for i in range(found[0] + 1, len(parts) - 1, 2)):
            return False
        (number, name), base = found[1], found[2]
        return _body_ok(name, base) and (not number or _own(number, base))
    except Exception:  # trap: any fault (a quote shlex cannot read, a file, the rules) leaves the refusal in force
        return False
