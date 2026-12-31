"""The secrets a job's branch adds, read from its added lines, its pull request title and its body (ADR-0225): a token shape or a known value is named by path and line, never printed."""

import re
from typing import Callable, Iterable, List, NamedTuple, Sequence, Tuple

from agent_tools import state_scan
from tasks import dispatch_paths, dispatch_scrub

SHAPES = (*state_scan.TOKENS, ("a GitHub token", dispatch_scrub.LOOSE_GITHUB))
KNOWN = "a value the job or the runner holds as a secret"
HUNK = re.compile(r"@@ -\S+ \+(\d+)(?:,\d+)? @@")
Git = Callable[..., object]


class Finding(NamedTuple):
    path: str
    line: int
    shape: str

    def said(self) -> str:
        return f"{self.path}:{self.line}: {self.shape}"


ESCAPES = {"a": 7, "b": 8, "f": 12, "n": 10, "r": 13, "t": 9, "v": 11, '"': 34, "\\": 92}


def _unquote(body: str) -> str:
    """A path git quotes C-style (a backslash, a quote, a control character, an octal byte) as the path in the tree."""
    out, i = bytearray(), 0
    while i < len(body):
        if body[i] != "\\" or i + 1 >= len(body):
            out += body[i].encode("utf-8")
            i += 1
        elif body[i + 1:i + 4].isdigit():
            out.append(int(body[i + 1:i + 4], 8) & 255)
            i += 4
        else:
            out.append(ESCAPES.get(body[i + 1], ord(body[i + 1]) & 255))
            i += 2
    return out.decode("utf-8", "replace")


def _path(header: str) -> str:
    """The path of a `+++ ` header line: git's quoted form is unquoted, a plain one loses the tab git adds after a space."""
    raw = header[4:]
    if raw.startswith('"') and raw.rstrip("\t").endswith('"') and len(raw.rstrip("\t")) > 1:
        raw = _unquote(raw.rstrip("\t")[1:-1])
    else:
        raw = raw.rstrip("\t")
    return raw.removeprefix("b/")


def added_lines(git: Git, base: str, tip: str) -> List[Tuple[str, int, str]]:
    """(path, line number in `tip`, text) of every line the branch adds, from git's diff with no context and no external
    diff, text conversion or rename pairing, and with a non-ASCII path left as it is; a path git still quotes (a quote, a
    tab, a newline or a backslash in it) is unquoted, so a finding names the path as the tree has it."""
    got = git("-c", "core.quotePath=false", "diff", "-U0", "--no-ext-diff", "--no-textconv", "--no-renames", "--no-color", base, tip)
    if got.returncode != 0:
        raise dispatch_paths.PathsError(f"git diff could not read the branch's added lines: {' '.join((got.stderr or '').split())[:200]}")
    out, path, number, header = [], "", 0, False
    for line in (got.stdout or "").split("\n"):
        if line.startswith("diff --git "):
            header = True
        elif header and line.startswith("+++ "):
            path = _path(line)
        elif (hunk := HUNK.match(line)):
            header, number = False, int(hunk.group(1))
        elif not header and line.startswith("+"):
            out.append((path, number, line[1:]))
            number += 1
    return out


def _shapes_in(line: bytes, known: Sequence[bytes]) -> List[str]:
    found = [KNOWN] if any(value in line for value in known) else []
    return list(dict.fromkeys(found + [label for label, pattern in SHAPES if pattern.search(line)]))


def scan(lines: Iterable[Tuple[str, int, str]], known: Sequence[bytes] = (), allow: Sequence[Tuple[str, str]] = ()) -> List[Finding]:
    """The findings in (path, line, text) triples. A token shape is passed when `allow` has a (path glob, shape) entry for the
    path and the shape; a known value is never passed."""
    out = []
    for path, number, text in lines:
        for shape in _shapes_in(text.encode("utf-8", "replace"), known):
            if shape != KNOWN and any(dispatch_paths.matcher(glob).fullmatch(path) and shape.lower() == name.lower() for glob, name in allow):
                continue
            out.append(Finding(path, number, shape))
    return out


def scan_text(where: str, text: str, known: Sequence[bytes] = ()) -> List[Finding]:
    """The findings in a title or a body, `where` naming it ("the title", "the body"); no allowance covers a pull request's text."""
    return scan([(where, n, line) for n, line in enumerate(text.splitlines() or [text], 1)], known)
