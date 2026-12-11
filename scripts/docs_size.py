#!/usr/bin/env python3
"""Committed Markdown: a file-count cap, a line cap per file and a ratchet on the files already over it."""
import subprocess
import sys
from pathlib import Path

FILES = 144
LINES = 300
EXEMPT = ("docs/fixtures/", "third_party/", "vendor/")
RATCHET = {
    "docs/decisions/0002/m18-repair-successor.md": 514,
    "docs/decisions/0002/m19-removal-defects-round-1.md": 418,
    "docs/decisions/0002/m20-field-writers.md": 474,
    "docs/decisions/0002/m21-per-file-layer-notes.md": 339,
    "docs/decisions/0006-task-board.md": 623,
    "docs/decisions/0013-pr-reviews.md": 1051,
    "docs/history.md": 1505,
}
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
    found = problems(sizes)
    for line in found:
        print(line)
    print(f"docs size: {summary(sizes)}, {len(found)} problem(s)")
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main())
