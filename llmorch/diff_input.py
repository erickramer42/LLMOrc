"""The diff's changed lines as the judge reads them for input (judge j30): the after-side lines, the changed lines and whether there is code to review."""

import re
import textwrap
from typing import List, Optional, Tuple

MIN_QUOTE_CHARS = 8

_DIFF_START = re.compile(r"^diff (--git|--cc|--combined) ")
_COUNTED_HUNK = re.compile(r"^@@ -\d+(?:,(\d+))? \+\d+(?:,(\d+))? @@")
_FILE_LINE = re.compile(r"^(?:---|\+\+\+) \S")
_SUBMODULE = re.compile(r"^Subproject commit [0-9a-f]{7,64}(?:-dirty)?$")
_LFS_POINTERS = ("version https://git-lfs.github.com/spec/", "version https://hawser.github.com/spec/")
_PROSE = re.compile(r"(?:\b[A-Za-z]+[ ,]+){3}[A-Za-z]+\b")
_CODE_SHAPE = re.compile(
    r"[;{}()\[\]]|\s=\s|^(?:import|from|return|if|else|elif|for|while|def|class|pass|raise|with|try|"
    r"except|finally|yield|del|assert|global|async|await|break|continue|lambda|const|let|var|int|"
    r"char|void|auto|static|struct|typedef|using|namespace|template|public|private|protected)\b")


def after_lines(code_diff: str) -> List[Tuple[int, str, str]]:
    """The diff's lines as they read after the change (context and added),
    each as (file section, tag, text): inside a hunk, counted by its
    header's lengths, or between a file header and the next other line (a
    hand-written diff with no hunk header), where only added lines are
    read. A line after a file's last hunk is no line of it (a format-patch
    signature, the next patch's message and stat lines), and neither is a
    combined diff's or one before the first file. In a diff that names no
    file at all, every context and added line is read, under section 0."""
    lines = [ln[:-1] if ln.endswith("\r") else ln for ln in code_diff.split("\n")]
    loose = "none" if any(_DIFF_START.match(ln) or _FILE_LINE.match(ln) for ln in lines) else "loose"
    out: List[Tuple[int, str, str]] = []
    section, mode, old_left, new_left = 0, loose, 0, 0
    for line in lines:
        tag = line[:1]
        if old_left > 0 or new_left > 0:
            if tag == "\\":
                continue
            if tag in (" ", "", "-", "+"):
                old_left -= tag != "+"
                new_left -= tag != "-"
                if tag != "-":
                    out.append((section, tag or " ", line[1:]))
                continue
            old_left = new_left = 0
            mode = loose
        start, hunk = _DIFF_START.match(line), _COUNTED_HUNK.match(line)
        if start:
            section, mode = section + 1, "none" if start.group(1) == "--git" else "combined"
        elif mode == "combined":
            continue
        elif line.startswith("@@@"):
            mode = "combined"
        elif hunk and (section or loose == "loose"):
            old_left, new_left, mode = int(hunk.group(1) or 1), int(hunk.group(2) or 1), loose
        elif _FILE_LINE.match(line):
            section, mode = section + 1, "headers"
        elif mode == "loose" and tag in (" ", "+") or mode == "headers" and tag == "+":
            out.append((section, tag, line[1:]))
        elif mode == "headers" and tag not in ("-", "\\"):
            mode = "none"
    return out


def _combined_line(line: str) -> Optional[str]:
    """A combined diff hunk line's tag, '+' or '-' for a changed line and ' '
    for a context one, else None: its two-column prefix is of ' ', '+' and '-'."""
    prefix = line[:2]
    if len(prefix) < 2 or any(c not in " +-" for c in prefix):
        return None
    return "+" if "+" in prefix else "-" if "-" in prefix else " "


def changed_lines(code_diff: str) -> List[Tuple[int, str, str]]:
    """The diff's changed lines and its after-side context, each as (file
    section, tag, text), tag '+', '-' or ' ' (judge j30): a hunk's lines as its
    header counts them, then, as in a file with no hunk header (a bare '@@',
    a hand-written diff), every line with a tag up to the next untagged line.
    A combined diff's lines are read by their two-column prefix. A diff that
    names no file is read under section 0; in one that does, a line before
    the first file is no line of it (a format-patch message). A pasted diff
    indented as a whole is read dedented."""
    text = textwrap.dedent("\n".join(ln[:-1] if ln.endswith("\r") else ln
                                     for ln in code_diff.lstrip("\ufeff").split("\n")))
    lines = text.split("\n")
    named = any(_DIFF_START.match(ln) or _FILE_LINE.match(ln) for ln in lines)
    out: List[Tuple[int, str, str]] = []
    section, mode, old_left, new_left = 0, "none" if named else "loose", 0, 0
    for line in lines:
        tag = line[:1]
        if old_left > 0 or new_left > 0:
            if tag in (" ", "", "-", "+", "\\"):
                if tag != "\\":
                    old_left -= tag != "+"
                    new_left -= tag != "-"
                    out.append((section, tag or " ", line[1:]))
                continue
            old_left = new_left = 0
            mode = "headers"
        start, hunk = _DIFF_START.match(line), _COUNTED_HUNK.match(line)
        if start or _FILE_LINE.match(line):
            section += 1
            mode = "combined" if start and start.group(1) != "--git" else "headers"
        elif line.startswith("@@@"):
            mode = "combined"
        elif mode == "combined" and _combined_line(line):
            out.append((section, _combined_line(line), line[2:]))
        elif hunk and mode != "none":
            old_left, new_left = int(hunk.group(1) or 1), int(hunk.group(2) or 1)
        elif line.startswith("@@") and mode != "none":
            mode = "loose" if not named else "headers"
        elif mode in ("loose", "headers") and (tag in (" ", "+", "-") or mode == "headers" and tag == "!"):
            out.append((section, "-" if tag == "!" else tag, line[1:]))
        elif mode == "headers" and not line.startswith(("***", "\\")):
            mode = "none"
    return out


def code_input(code_diff: str, code_context: str = "") -> bool:
    """Whether there is code to review (judge j30): a real changed line,
    whatever its size, or a code context with a line a quote could take.
    A changed line (changed_lines) holds a character other than whitespace
    (j32: an operator, a brace or a semicolon is a change; a whitespace
    line is none), is no submodule 'Subproject
    commit' line and is in no file holding an LFS pointer; in a diff that
    names no file it must not read as prose (a run of four plain words,
    _PROSE, and no code shape: no ;{}()[], no ' = ', no leading keyword). A
    context counts with a line of MIN_QUOTE_CHARS non-space characters and
    a letter, digit or underscore, as a command-line --context file has."""
    lines = changed_lines(code_diff)
    lfs = {s for s, tag, text in lines if tag != "-" and text.strip().startswith(_LFS_POINTERS)}
    for section, tag, text in lines:
        body = text.strip()
        if tag == " " or section in lfs or not body or _SUBMODULE.match(body):
            continue
        if section == 0 and _PROSE.search(body) and not _CODE_SHAPE.search(body):
            continue
        return True
    return any(len(re.sub(r"\s", "", ln)) >= MIN_QUOTE_CHARS and re.search(r"\w", ln)
               for ln in code_context.split("\n"))
