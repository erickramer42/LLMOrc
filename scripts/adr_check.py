#!/usr/bin/env python3
"""ADR files under docs/decisions: a size cap, a ratchet on the files already over it, and supersede links."""
import re
import sys
from pathlib import Path

CAP = 200
FOLDER = "docs/decisions"
RATCHET = {
    "docs/decisions/0002/m04-context-pack-injection.md": 291,
    "docs/decisions/0002/m06-v6-baseline.md": 204,
    "docs/decisions/0002/m11-transcript-protocol-v10.md": 204,
    "docs/decisions/0002/m12-feedback-section-v11.md": 239,
    "docs/decisions/0002/m14-corpus-baseline.md": 235,
    "docs/decisions/0002/m15-corpus-replay.md": 263,
    "docs/decisions/0002/m17-repair-pass.md": 276,
    "docs/decisions/0002/m18-repair-successor.md": 514,
    "docs/decisions/0002/m19-removal-defects-round-1.md": 418,
    "docs/decisions/0002/m20-field-writers.md": 474,
    "docs/decisions/0002/m21-per-file-layer-notes.md": 339,
    "docs/decisions/0002/m22-reviewer-bake-off.md": 217,
    "docs/decisions/0002/m26-other-reviewers-findings.md": 221,
    "docs/decisions/0006-task-board.md": 623,
    "docs/decisions/0013-pr-reviews.md": 1051,
}
ADVICE = ("move the new text into a section file of its own under the ADR's folder, "
          "or write a new short ADR that supersedes this one (ADR-0018)")
HEAD_LINES = 12
SUPERSEDES = re.compile(r"^Supersedes: (ADR-\d{4}(?:, ADR-\d{4})*)\s*$", re.MULTILINE)
SUPERSEDED = re.compile(r"^Status: Superseded by (ADR-\d{4}\b.*)$", re.MULTILINE)


def line_count(path: Path) -> int:
    return len(path.read_text(encoding="utf-8").splitlines())


def size_problems(root: Path, ratchet=RATCHET, cap=CAP) -> list:
    out, seen = [], set()
    for path in sorted((root / FOLDER).rglob("*.md")):
        rel = path.relative_to(root).as_posix()
        n = line_count(path)
        limit = ratchet.get(rel)
        if limit is None:
            if n > cap:
                out.append(f"{rel}: {n} lines, over the {cap}-line cap: {ADVICE}")
            continue
        seen.add(rel)
        if n > limit:
            out.append(f"{rel}: {n} lines, over its ratchet of {limit}: it can't grow; {ADVICE}")
        elif n <= cap:
            out.append(f"{rel}: {n} lines, within the cap: remove its RATCHET entry in scripts/adr_check.py")
        elif n < limit:
            out.append(f"{rel}: {n} lines, under its ratchet of {limit}: set its RATCHET entry "
                       f"in scripts/adr_check.py to {n}")
    for rel in sorted(set(ratchet) - seen):
        out.append(f"{rel}: in RATCHET but not an ADR file: remove its entry in scripts/adr_check.py")
    return out


def heads(root: Path) -> dict:
    out = {}
    for path in sorted((root / FOLDER).glob("[0-9][0-9][0-9][0-9]-*.md")):
        lines = path.read_text(encoding="utf-8").splitlines()[:HEAD_LINES]
        out[path.name[:4]] = "\n".join(lines)
    return out


def superseded_ones(head: str) -> list:
    return [n for m in SUPERSEDES.finditer(head) for n in re.findall(r"ADR-(\d{4})", m.group(1))]


def superseders(head: str) -> list:
    status = SUPERSEDED.search(head)
    return re.findall(r"ADR-(\d{4})", status.group(1)) if status else []


def supersede_problems(root: Path) -> list:
    found, out = heads(root), []
    for num, head in sorted(found.items()):
        for old in superseded_ones(head):
            if old not in found:
                out.append(f"ADR-{num} supersedes ADR-{old}, which doesn't exist: fix its `Supersedes:` line")
            elif num not in superseders(found[old]):
                out.append(f"ADR-{num} supersedes ADR-{old}: set ADR-{old}'s Status to "
                           f"`Superseded by ADR-{num}`")
        for new in superseders(head):
            if num not in superseded_ones(found.get(new, "")):
                out.append(f"ADR-{num} is superseded by ADR-{new}: give ADR-{new} "
                           f"a `Supersedes: ADR-{num}` line under its Status")
    return out


def main(argv=None) -> int:
    args = sys.argv[1:] if argv is None else argv
    root = Path(args[0]) if args else Path(__file__).resolve().parent.parent
    problems = size_problems(root) + supersede_problems(root)
    for problem in problems:
        print(problem)
    if problems:
        return 1
    print(f"adr: every ADR file within the {CAP}-line cap or its ratchet; supersede links agree")
    return 0


if __name__ == "__main__":
    sys.exit(main())
