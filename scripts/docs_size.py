#!/usr/bin/env python3
"""Committed Markdown: a file-count cap, a line cap per file and a ratchet on the files already over it."""
import subprocess
import sys
from pathlib import Path

FILES = 40
LINES = 300
EXEMPT = ("docs/fixtures/", "plugin/skills/", "plugin/output-styles/", "third_party/", "vendor/")
RATCHET = {}
ADVICE = "split by purpose, trim, or fold it into the owning doc"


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
    found = problems(sizes) + conflict_markers(root)
    for line in found:
        print(line)
    print(f"docs size: {summary(sizes)}, {len(found)} problem(s)")
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main())
