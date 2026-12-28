#!/usr/bin/env python3
"""ADRs under docs/decisions, as numbered files and as area-file entries: unique numbers, Status lines, supersede links, measurement shas and the README index."""
import re
import subprocess
import sys
from pathlib import Path

FOLDER = "docs/decisions"
INDEX = f"{FOLDER}/README.md"
INDEX_PARTS = "index-*.md"
HEAD_LINES = 12
SUPERSEDES = re.compile(r"^Supersedes: (ADR-\d{4}(?:, ADR-\d{4})*)\s*$", re.MULTILINE)
SUPERSEDED = re.compile(r"^Status: Superseded by (ADR-\d{4}\b.*)$", re.MULTILINE)
STATUS = re.compile(r"^Status: (.+?)\s*$", re.MULTILINE)
CITED = re.compile(r"^(Registered|Amended):[ \t]*(.*?)[ \t]*$", re.MULTILINE)
LEADING_SHA = re.compile(r"[0-9a-f]{40}(?![0-9a-f])")
NOUN = {"Registered": ("registration", "registers"), "Amended": ("amending", "cites the amendment")}
SHA = re.compile(r"[0-9a-f]{40}")
PENDING = "pending"
ENTRY = re.compile(r"^## (ADR-\d{4}|M-\d{2,}): .+$", re.MULTILINE)
ROW = re.compile(r"^\| \[(\d{4})\]\(([^)]*)\) \|.*\| ([^|]*?) \|$", re.MULTILINE)
SECTION = re.compile(r"^## \[[^\]]+\]\(([^)]*)\)\s*$")
BULLET = re.compile(r"^- .+ \((\d{4}|M-\d{2,})\)\s*$")


def read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def numbered_files(root: Path) -> list:
    return sorted((root / FOLDER).glob("[0-9][0-9][0-9][0-9]-*.md"))


def area_files(root: Path) -> list:
    return [p for p in sorted((root / FOLDER).glob("*.md"))
            if p.name != "README.md" and not p.name[:4].isdigit() and not p.match(INDEX_PARTS)]


def entries(root: Path) -> list:
    out = []
    for path in area_files(root):
        text = read(path)
        marks = list(ENTRY.finditer(text))
        for i, mark in enumerate(marks):
            end = marks[i + 1].start() if i + 1 < len(marks) else len(text)
            out.append((mark.group(1), path.name, text[mark.start():end]))
    return out


def adrs(root: Path) -> list:
    out = [(f"ADR-{p.name[:4]}", p.name, "\n".join(read(p).splitlines()[:HEAD_LINES]))
           for p in numbered_files(root)]
    return out + [e for e in entries(root) if e[0].startswith("ADR-")]


def measurements(root: Path) -> list:
    return [e for e in entries(root) if e[0].startswith("M-")]


def unique(root: Path) -> dict:
    found = {}
    for ident, name, text in adrs(root):
        found.setdefault(ident[4:], []).append((name, text))
    return found


def superseded_ones(head: str) -> list:
    return [n for m in SUPERSEDES.finditer(head) for n in re.findall(r"ADR-(\d{4})", m.group(1))]


def superseders(head: str) -> list:
    status = SUPERSEDED.search(head)
    if not status:
        return []
    return re.findall(r"(?:^|,|\band|\band by)\s*ADR-(\d{4})", status.group(1).split(";")[0])


def number_problems(root: Path) -> list:
    out, seen = [], {}
    for ident, name, _ in adrs(root) + measurements(root):
        seen.setdefault(ident, []).append(name)
    for ident, names in sorted(seen.items()):
        if len(names) > 1:
            out.append(f"{ident} appears {len(names)} times, in {', '.join(names)}: keep one, "
                       f"and renumber the other to the next free number")
    return out


def status_problems(root: Path) -> list:
    out = []
    for ident, name, text in adrs(root) + measurements(root):
        if not STATUS.search(text):
            out.append(f"{ident} in {name} has no Status line: add `Status: Accepted` under its title")
    return out


def supersede_problems(root: Path) -> list:
    found = {num: places[0][1] for num, places in unique(root).items()}
    out = []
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


def git_status(root: Path, *args) -> int:
    try:
        return subprocess.run(["git", "-C", str(root), *args], capture_output=True).returncode
    except OSError:
        return 128


def tips(root: Path) -> list:
    merging = git_status(root, "rev-parse", "-q", "--verify", "MERGE_HEAD") == 0
    return ["HEAD", "MERGE_HEAD"] if merging else ["HEAD"]


def cited(text: str) -> list:
    found = [(m.group(1), m.group(2)) for m in CITED.finditer(text)]
    return found if any(kind == "Registered" for kind, _ in found) else [("Registered", ""), *found]


def is_ancestor(root: Path, sha: str, tip: str) -> bool:
    return git_status(root, "merge-base", "--is-ancestor", sha, tip) == 0


def sha_problem(root: Path, where: str, kind: str, sha: str, pending_ok: bool, trunk) -> str:
    noun, verb = NOUN[kind]
    if sha == PENDING:
        return "" if pending_ok else f"{where} is `{kind}: {PENDING}`: fill in the {noun} commit's full sha before pushing"
    if not SHA.fullmatch(sha):
        if LEADING_SHA.match(sha):
            return (f"{where} has `{kind}: {sha}`, words after the sha: a cite line holds the bare sha alone, so write "
                    f"`{kind}: {sha[:40]}` and move the note into the Status paragraph")
        if kind == "Amended":
            return (f"{where} has `Amended: {sha}`, not a full sha: write the 40-character sha of the commit that "
                    f"amended it, or `Amended: {PENDING}` until that commit lands")
        if sha:
            return (f"{where} has `Registered: {sha}`, not a full sha: write the 40-character sha of the commit "
                    f"that put its prediction in before the first sample, or `Registered: {PENDING}` until it lands")
        return (f"{where} has no `Registered: <full sha>` line: add the 40-character "
                f"sha of the commit that put its prediction in before the first sample")
    if git_status(root, "cat-file", "-e", f"{sha}^{{commit}}") != 0:
        return f"{where} {verb} {sha[:12]}, which isn't a commit here: fix the sha, or fetch full history (git fetch --unshallow)"
    if not any(is_ancestor(root, sha, tip) for tip in tips(root)):
        return (f"{where} {verb} {sha[:12]}, which isn't an ancestor of HEAD: "
                f"register the prediction on this branch before its first sample")
    if trunk and not is_ancestor(root, sha, trunk):
        return (f"{where} {verb} {sha[:12]}, which isn't on {trunk}: a squash merge drops this branch's commits, so "
                f"write `{kind}: {PENDING}` here and, once the pull request lands, cite its squash commit on {trunk} "
                f"in a follow-up")
    return ""


def measurement_problems(root: Path, staged: bool = False, trunk=None) -> list:
    out = []
    if trunk is not None and git_status(root, "rev-parse", "-q", "--verify", f"{trunk}^{{commit}}") != 0:
        out.append(f"the trunk {trunk or '(empty)'} isn't a commit here: fetch it (git fetch origin), or drop --trunk")
        trunk = None
    for ident, name, text in measurements(root):
        for kind, sha in cited(text):
            problem = sha_problem(root, f"{ident} in {name}", kind, sha, staged or trunk is not None, trunk)
            if problem:
                out.append(problem)
    return out


def short_status(head: str):
    found = STATUS.search(head)
    if not found:
        return None
    text = found.group(1)
    if text.startswith("Superseded by"):
        return "Superseded by " + ", ".join(f"ADR-{n}" for n in re.findall(r"ADR-(\d{4})", text))
    return re.split(r"[.;(]", text)[0].strip()


def parse_index(text: str):
    rows = {num: (link, status) for num, link, status in ROW.findall(text)}
    sections, current = {}, None
    for line in text.splitlines():
        head = SECTION.match(line)
        if head:
            current = sections.setdefault(head.group(1), [])
        elif line.startswith("#"):
            current = None
        elif current is not None and BULLET.match(line):
            current.append(BULLET.match(line).group(1))
    return rows, sections


def numbered_index_problems(root: Path, rows: dict) -> list:
    out = []
    found = {f"{p.name[:4]}": "\n".join(read(p).splitlines()[:HEAD_LINES]) for p in numbered_files(root)}
    for num, head in sorted(found.items()):
        want = short_status(head)
        if num not in rows:
            out.append(f"ADR-{num} is not in {INDEX}: add a row `| [{num}](<file>) | <title> | {want or 'Accepted'} |`")
            continue
        link, status = rows[num]
        if not (root / FOLDER / link).is_file() or not link.startswith(num):
            out.append(f"{INDEX}: row {num} links {link}, which isn't ADR-{num}'s file: fix the link")
        if want is not None and status != want:
            out.append(f"{INDEX}: row {num} says `{status}` but ADR-{num}'s Status is `{want}`: set the row's Status to match")
    for num in sorted(set(rows) - set(found)):
        out.append(f"{INDEX}: row {num} has no ADR file: remove the row, or restore the file")
    return out


def area_index_problems(root: Path, sections: dict) -> list:
    out = []
    files = {p.name: [i[4:] if i.startswith("ADR-") else i for i, n, _ in entries(root) if n == p.name]
             for p in area_files(root)}
    for name, ids in sorted(files.items()):
        if name not in sections:
            out.append(f"{name} is not in {INDEX}: add `## [<Area>]({name})`, its scope line, "
                       f"and a bullet `- <title> (<id>)` per entry")
            continue
        for ident in ids:
            if ident not in sections[name]:
                out.append(f"{name} entry {ident} is not in {INDEX}: add `- <title> ({ident})` under its section")
        for ident in sorted(set(sections[name]) - set(ids)):
            out.append(f"{INDEX}: {name} lists {ident}, which has no entry there: remove the bullet, or restore the entry")
    for name in sorted(set(sections) - set(files)):
        out.append(f"{INDEX}: section links {name}, which isn't an area file: fix the link, or restore the file")
    return out


def index_problems(root: Path) -> list:
    index = root / INDEX
    if not index.is_file():
        return [f"{INDEX}: missing: add the index, one row per numbered ADR file: | [0001](0001-name.md) | Title | Accepted |"]
    parts = [index, *sorted((root / FOLDER).glob(INDEX_PARTS))]
    rows, sections = parse_index("\n".join(read(p) for p in parts))
    return numbered_index_problems(root, rows) + area_index_problems(root, sections)


CHECKS = (number_problems, status_problems, supersede_problems, index_problems)


def cite_warnings(root: Path) -> list:
    """Warnings for the staged lines of the measurement files: a cited figure its linked entry does not state, an SE sum
    that its counts do not give. Printed, never a failure."""
    if str(root) not in sys.path:
        sys.path.insert(0, str(root))
    from agent_tools import measure
    try:
        diff = subprocess.run(["git", "-C", str(root), "diff", "--cached", "-U0", "--no-color", "-M", "--", FOLDER],
                              capture_output=True, text=True, encoding="utf-8").stdout
    except OSError:
        return []
    out = []
    for path, found in sorted(measure.parse_diff(diff).items()):
        name = path.rsplit("/", 1)[-1]
        target = root / path
        if not (path.startswith(f"{FOLDER}/measurements-") and name.endswith(".md") and target.is_file()):
            continue
        added = {n for n, _ in found.added}
        for ident, _, lo, hi in measure.entries(read(target)):
            if ident.startswith("M-") and any(lo <= n <= hi for n in added):
                out += [f"{path} {w}" for w in measure.cite_warnings(root, ident, added)]
    return out


def main(argv=None) -> int:
    args = sys.argv[1:] if argv is None else argv
    staged = "--staged" in args
    args = [a for a in args if a != "--staged"]
    trunk = None
    if "--trunk" in args:
        at = args.index("--trunk")
        trunk = args[at + 1] if at + 1 < len(args) else ""
        del args[at:at + 2]
    root = Path(args[0]) if args else Path(__file__).resolve().parent.parent
    problems = [p for check in CHECKS for p in check(root)] + measurement_problems(root, staged, trunk)
    for problem in problems:
        print(problem)
    if staged:
        for warning in cite_warnings(root):
            print(f"warning: {warning}")
    if problems:
        return 1
    print("adr: every number once, a Status on each, supersede links agree, measurements registered, the index matches")
    return 0


if __name__ == "__main__":
    sys.exit(main())
