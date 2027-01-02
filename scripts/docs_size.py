#!/usr/bin/env python3
"""Committed Markdown: a file-count cap, a line cap per file, a ratchet on the files over it, and the BUDGETS table."""
import re
import subprocess
import sys
from pathlib import Path
from typing import NamedTuple

FILES = 42
LINES = 300
EXEMPT = ("docs/fixtures/", "plugin/skills/", "plugin/marketplace/", "plugin/output-styles/", "third_party/", "vendor/")
RATCHET = {}
ADVICE = "split by purpose, trim, or fold it into the owning doc"


class Budget(NamedTuple):
    """A file's size budget: its bytes (LF line ends), and for one `## ` section the characters of each bullet and the
    words no bullet there may use."""
    bytes: int
    section: str = ""
    bullet: int = 0
    refused: tuple = ()


BUDGETS = {
    "STATUS.md": Budget(bytes=13_000, section="In progress", bullet=300, refused=("recorded",)),
}


def counted(path):
    return path.endswith(".md") and not path.startswith(EXEMPT)


def problems(sizes, files=FILES, lines=LINES, ratchet=RATCHET):
    paths = sorted(p for p in sizes if counted(p))
    out = []
    if len(paths) > files:
        out.append(f"{len(paths)} Markdown files, the cap is {files}: fold a file into the owning doc "
                   f"or delete a present-state doc that restates code")
    for path in paths:
        n, limit = sizes[path], ratchet.get(path)
        if limit is None:
            if n > lines:
                out.append(f"{path}: {n} lines, over the {lines}-line cap: {ADVICE}")
        elif n > limit:
            out.append(f"{path}: {n} lines, over its ratchet of {limit}: it can't grow; {ADVICE}")
        elif n <= lines:
            out.append(f"{path}: {n} lines, within the cap: lower the ratchet by removing its RATCHET "
                       f"entry in scripts/docs_size.py")
        elif n < limit:
            out.append(f"{path}: {n} lines, under its ratchet of {limit}: lower the ratchet, "
                       f"set its RATCHET entry in scripts/docs_size.py to {n}")
    for path in sorted(set(ratchet) - set(paths)):
        out.append(f"{path}: in RATCHET but not a committed Markdown file: remove its entry in scripts/docs_size.py")
    return out


def line_count(path):
    data = path.read_bytes()
    return data.count(b"\n") + (1 if data and not data.endswith(b"\n") else 0)


def tracked_sizes(root):
    listed = subprocess.run(["git", "-C", str(root), "ls-files", "-z", "--", "*.md"],
                            capture_output=True, check=True).stdout
    names = (n for n in listed.decode("utf-8", "surrogateescape").split("\0") if counted(n))
    return {n: line_count(root / n) for n in names if (root / n).is_file()}


MARKERS = ("<<<<<<<", ">>>>>>>")


def _labeled(line):
    return line.startswith(MARKERS) and len(line.rstrip()) > len(MARKERS[0]) and line[len(MARKERS[0])] == " "


def marker_lines(path, text):
    """Conflict marker lines; inside a fence only git's labeled markers count, so an example writes its markers bare and a
    real conflict in a fence, or after an unclosed one, is found."""
    out = []
    fence = ""
    inside = False
    hidden = 0
    for number, line in enumerate(text.splitlines(), 1):
        stripped = line.lstrip()
        if fence and stripped.startswith(fence):
            fence, hidden = "", 0
            continue
        if not fence and stripped.startswith(("```", "~~~")):
            fence = stripped[:3]
            continue
        if fence and not _labeled(line) and not (inside and line.rstrip() == "======="):
            if not hidden and line.startswith(MARKERS):
                hidden = number
            continue
        hit = False
        if line.startswith(MARKERS[0]):
            hit, inside = True, True
        elif line.startswith(MARKERS[1]):
            hit, inside = True, False
        elif inside and line.rstrip() == "=======":
            hit = True
        if hit:
            out.append(f"{path}:{number}: a merge conflict marker: delete the marker line and keep the side that is right")
    if fence and hidden:
        out.append(f"{path}:{hidden}: a conflict marker inside a fence that never closes: close the fence, or delete "
                   f"the marker line if it is a real conflict")
    return out


def conflict_markers(root):
    listed = subprocess.run(["git", "-C", str(root), "ls-files", "-z", "--", "*.md"],
                            capture_output=True, check=True).stdout
    out = []
    for name in listed.decode("utf-8", "surrogateescape").split("\0"):
        if counted(name) and (root / name).is_file():
            out += marker_lines(name, (root / name).read_text(encoding="utf-8", errors="replace"))
    return out


def section_bullets(text, section):
    """The `- ` bullets under `## <section>` up to the next `## ` heading, each as (line number, its text with indented
    continuation lines joined by a space)."""
    out, inside, open_bullet = [], False, False
    for number, line in enumerate(text.splitlines(), 1):
        if line.startswith("## "):
            inside, open_bullet = line[3:].strip() == section, False
        elif not inside:
            continue
        elif line.startswith("- "):
            out.append([number, line])
            open_bullet = True
        elif open_bullet and line[:1] in (" ", "\t") and line.strip():
            out[-1][1] += " " + line.strip()
        else:
            open_bullet = False
    return [(number, line) for number, line in out]


def budget_problems(path, text, budget):
    out = []
    size = len(text.replace("\r\n", "\n").encode("utf-8"))
    if size > budget.bytes:
        out.append(f"{path}: {size:,} bytes, over its {budget.bytes:,}-byte budget: cut what repeats the owning doc, "
                   f"or move the fact there and link it")
    if not budget.section:
        return out
    if not re.search(rf"^## {re.escape(budget.section)}\s*$", text, re.M):
        out.append(f"{path}: no `## {budget.section}` section, which BUDGETS caps: restore the heading or fix its "
                   f"BUDGETS entry in scripts/docs_size.py")
    for number, bullet in section_bullets(text, budget.section):
        if budget.bullet and len(bullet) > budget.bullet:
            out.append(f"{path}:{number}: {budget.section} bullet of {len(bullet)} characters, over {budget.bullet}: "
                       f"keep its number, the question in a few words, its state, the next step and the link to its "
                       f"entry; the rest belongs in the entry")
        for word in budget.refused:
            if re.search(rf"\b{re.escape(word)}\b", bullet, re.I):
                out.append(f"{path}:{number}: {budget.section} bullet says {word}: a {word} measurement leaves "
                           f"{budget.section}; check that its result is in its entry, then delete the bullet")
    return out


def budgets(root, table=None):
    out = []
    for path, budget in sorted((BUDGETS if table is None else table).items()):
        file = root / path
        if not file.is_file():
            out.append(f"{path}: in BUDGETS but not a file: remove its entry in scripts/docs_size.py")
            continue
        out += budget_problems(path, file.read_text(encoding="utf-8", errors="replace"), budget)
    return out


def summary(sizes):
    over = sum(1 for n in sizes.values() if n > LINES)
    return f"{len(sizes)} files, {sum(sizes.values())} lines, {over} over {LINES}"


def main(argv=None):
    args = sys.argv[1:] if argv is None else argv
    command = args[0] if args else ""
    root = Path(args[1]) if len(args) > 1 else Path(__file__).resolve().parent.parent
    if command not in ("check", "count"):
        print("usage: docs_size.py check|count [root]", file=sys.stderr)
        return 2
    sizes = tracked_sizes(root)
    if command == "count":
        print(summary(sizes))
        return 0
    found = problems(sizes) + conflict_markers(root) + budgets(root)
    for line in found:
        print(line)
    print(f"docs size: {summary(sizes)}, {len(found)} problem(s)")
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main())
