"""Whether the commits since the mutation gate last judged a head change no code: listed no-code paths and comment-only C and C++ changes (parity.mutate_reuse); no model."""

import difflib
import re
from typing import List, Optional, Set, Tuple

from agent_tools import precheck

SUPPRESSION = re.compile(r"NOLINT|NOSONAR|clang-format|clang-tidy|LCOV_EXCL|GCOVR_EXCL|IWYU\s+pragma|cppcheck-suppress"
                         r"|coverity\[", re.I)
COMMENT_START = ("//", "/*", "*")
WORD = re.compile(r"[A-Za-z_]\w*")
RAW = ("R", "u8R", "uR", "UR", "LR")
PREFIX = ("u8", "u", "U", "L")
RAW_OPEN = re.compile(r'"([^()\\\s]{0,16})\(')


def _literal_end(text: str, i: int) -> Optional[int]:
    quote, j = text[i], i + 1
    while j < len(text):
        if text[j] == "\\":
            j += 2
        elif text[j] == quote:
            return j + 1
        elif text[j] == "\n":
            return None
        else:
            j += 1
    return None


def _number_end(text: str, i: int) -> int:
    j = i + 1
    while j < len(text):
        c, nxt = text[j], text[j + 1:j + 2]
        if c in "eEpP" and nxt in ("+", "-"):
            j += 2
        elif c.isalnum() or c in "_.":
            j += 1
        elif c == "'" and nxt.isalnum():
            j += 2
        else:
            break
    return j


def code_mask(text: str) -> Optional[Tuple[str, Set[int]]]:
    """(The text with each comment character a space, newlines kept, and the 0-based lines a literal running past a
    line end covers), or None when a comment, string or character literal does not end, so nothing about the file is
    read as known. A // comment runs on past a line ending in a backslash, as C's line splice makes it."""
    out: List[str] = []
    inside: Set[int] = set()
    i, n = 0, len(text)
    while i < n:
        c = text[i]
        if text.startswith("//", i):
            j = i
            while True:
                j = text.find("\n", j)
                if j < 0 or text[j - 1] != "\\":
                    break
                j += 1
            j = n if j < 0 else j
            out.append(re.sub(r"[^\n]", " ", text[i:j]))
        elif text.startswith("/*", i):
            j = text.find("*/", i + 2)
            if j < 0:
                return None
            j += 2
            out.append(re.sub(r"[^\n]", " ", text[i:j]))
        elif c in "\"'":
            j = _literal_end(text, i)
            if j is None:
                return None
            _cover(inside, text, i, j)
            out.append(text[i:j])
        elif c.isdigit() or (c == "." and text[i + 1:i + 2].isdigit()):
            j = _number_end(text, i)
            out.append(text[i:j])
        elif c.isalpha() or c == "_":
            j = WORD.match(text, i).end()
            word, nxt = text[i:j], text[j:j + 1]
            if word in RAW and nxt == '"':
                opened = RAW_OPEN.match(text, j)
                close = text.find(")" + opened.group(1) + '"', opened.end()) if opened else -1
                if close < 0:
                    return None
                j = close + len(opened.group(1)) + 2
            elif word in PREFIX and nxt in ("\"", "'"):
                j = _literal_end(text, j)
                if j is None:
                    return None
            _cover(inside, text, i, j)
            out.append(text[i:j])
        else:
            j = i + 1
            out.append(c)
        i = j
    return "".join(out), inside


def _cover(inside: Set[int], text: str, i: int, j: int) -> None:
    if "\n" in text[i:j]:
        first = text.count("\n", 0, i)
        inside.update(range(first, first + text.count("\n", i, j) + 1))


def comment_only(old: str, new: str, markers: List[re.Pattern]) -> str:
    """Why the change from `old` to `new` is code, or "" when every changed line on both sides is a comment line (it
    starts with //, /* or *) or blank and outside every literal, the code left without comments is the same, no changed
    line holds a suppression,
    and the lines holding a marker are the same lines at the same places."""
    old, new = old.replace("\r\n", "\n"), new.replace("\r\n", "\n")
    masks = code_mask(old), code_mask(new)
    if masks[0] is None or masks[1] is None:
        return "a comment or literal does not end"
    if _code(masks[0][0]) != _code(masks[1][0]):
        return "code outside comments changed"
    sides = old.split("\n"), new.split("\n")
    shown = masks[0][0].split("\n"), masks[1][0].split("\n")
    for tag, a0, a1, b0, b1 in difflib.SequenceMatcher(None, sides[0], sides[1], autojunk=False).get_opcodes():
        if tag == "equal":
            continue
        for side, lo, hi in ((0, a0, a1), (1, b0, b1)):
            for k in range(lo, hi):
                line = sides[side][k]
                if k in masks[side][1]:
                    return f"line {k + 1} is inside a literal"
                if shown[side][k].strip() or (line.strip() and not line.strip().startswith(COMMENT_START)):
                    return f"line {k + 1} is not a comment line"
                if SUPPRESSION.search(line):
                    return f"line {k + 1} holds a suppression"
                if line.rstrip().endswith("\\") or (k and sides[side][k - 1].rstrip().endswith("\\")):
                    return f"line {k + 1} is spliced to another"
    placed = [[(k, line) for k, line in enumerate(side) if any(m.search(line) for m in markers)] for side in sides]
    return "" if placed[0] == placed[1] else "a line the mutation scripts read changed or moved"


def _code(mask: str) -> List[str]:
    return [line.rstrip() for line in mask.split("\n") if line.strip()]


def _git(run: precheck.Runner, repo: str, args: List[str]) -> Optional[str]:
    code, out = run(["git", "--no-optional-locks", "-C", repo, *args], repo, None)
    return out if code == 0 else None


def code_change(run: precheck.Runner, repo: str, judged: str, head: str, setting: dict) -> Tuple[str, str]:
    """(the first path the commits from `judged` to `head` change as code, and why), or ("", "") when every changed
    path is one `setting` lists as no code or a comment-only change to a C or C++ file its comment paths list. A diff
    or a file that cannot be read, an added or removed one among them, is code."""
    listed = _git(run, repo, ["diff", "--name-status", "--no-renames", "-z", judged, head])
    if listed is None:
        return judged, "the change since it cannot be read"
    parts = [p for p in listed.split("\0") if p]
    if len(parts) % 2:
        return judged, "the change since it cannot be read"
    no_code = [re.compile(p) for p in setting["no_code"]]
    comments = [re.compile(p) for p in setting.get("comments", [])]
    markers = [re.compile(p) for p in setting.get("markers", [])]
    for path in parts[1::2]:
        if any(p.search(path) for p in no_code):
            continue
        if not any(p.search(path) for p in comments):
            return path, "code"
        old, new = (_git(run, repo, ["cat-file", "blob", f"{rev}:{path}"]) for rev in (judged, head))
        if old is None or new is None:
            return path, "cannot be read"
        why = comment_only(old, new, markers)
        if why:
            return path, why
    return "", ""
