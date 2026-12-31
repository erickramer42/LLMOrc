"""The measurement playbook: the next M-NN and where it goes, and a registered entry checked against its registration commit; git read only."""

import codecs
import json
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path

from agent_tools import VERSION, lane_status, measure_cites
from agent_tools.doc_claims import count_claim

FOLDER = "docs/decisions"
MAX_LINES = 300
ENTRY_ROOM = 40
SAMPLE_WORDS = ("runs", "results", "hits", "scores", "verdicts", "answers")
SAMPLE_SUFFIXES = (".json", ".jsonl", ".csv")
ALLOWED_BESIDE = ("STATUS.md",)
HEADING = re.compile(r"^## (ADR-\d{4}|M-\d{2,}): (.+?)\s*$", re.M)
IDENT = re.compile(r"^M-(\d{2,})$")
REGISTERED = re.compile(r"^Registered: (\S+)\s*$", re.M)
STATUS = re.compile(r"^Status: (.+?)\s*$", re.M)
RESULT = re.compile(r"^Result\b", re.M)
DECISION = re.compile(r"^Decision:(.*)$", re.M)
BULLET = re.compile(r"^- .+ \((M-\d{2,})\)\s*$")
COUNT_LABEL = "registered measurements"
README_COUNT = count_claim(COUNT_LABEL)
GIT_LINE = re.compile(r'^diff --git .+ (?:"b/((?:[^"\\]|\\.)*)"|b/(.+))$')
HUNK = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,(\d+))? @@")
RANGE_NAME = re.compile(r"^measurements-(\d+)-(\d+|on)\.md$")
SHA = re.compile(r"[0-9a-f]{40}")
PENDING = "pending"
OLD_LAYOUT = re.compile(rf"^{FOLDER}/0002(?:-[^/]+\.md|/[^/]+)$")
FIX_SPLIT = "split it out into its own commit"


class MeasureError(Exception):
    """The request or the checkout cannot be used; the message names the fix."""


@dataclass
class Diff:
    status: str = "modified"
    added: list = field(default_factory=list)
    removed: list = field(default_factory=list)


def git(root: Path, *args: str, run=None) -> tuple[int, str]:
    return lane_status._git(root, list(args), run)


def entries(text: str) -> list[tuple[str, str, int, int]]:
    """Each ADR or measurement entry as (id, title, first line, last line), lines counted from 1."""
    lines = text.splitlines()
    marks = [(m.group(1), m.group(2), text.count("\n", 0, m.start()) + 1) for m in HEADING.finditer(text)]
    return [(ident, title, at, (marks[i + 1][2] - 1) if i + 1 < len(marks) else len(lines))
            for i, (ident, title, at) in enumerate(marks)]


def area_files(root: Path) -> list[Path]:
    folder = root / FOLDER
    return [p for p in sorted(folder.glob("*.md")) if p.name != "README.md" and not p.name[:4].isdigit()
            and not p.name.startswith("index-")]


def index_files(root: Path) -> list[Path]:
    folder = root / FOLDER
    return [folder / "README.md", *sorted(folder.glob("index-*.md"))]


def number(ident: str) -> int:
    return int(ident[2:])


def holders(root: Path) -> list[tuple[Path, str, list]]:
    out = []
    for path in area_files(root):
        text = path.read_text(encoding="utf-8")
        found = [e for e in entries(text) if e[0].startswith("M-")]
        if found:
            out.append((path, text, found))
    return out


def new_name(ids: list[str], first: int | None = None) -> str:
    return f"measurements-{first if first is not None else number(ids[0])}-{number(ids[-1])}.md"


def _top(items: list) -> int:
    return max(number(e[0]) for e in items)


def _took_stray(path: Path, items: list, found: list) -> bool:
    """A closed file with an entry past its name's end with a gap, while another file holds entries above that end.

    A name that merely lags its entries (nothing filed elsewhere above it) is not this: it gets the rename note."""
    ranged = RANGE_NAME.match(path.name)
    if not ranged or ranged.group(2) == "on":
        return False
    end = int(ranged.group(2))
    return _top(items) > end + 1 and any(number(e[0]) > end for h in found if h[0] != path for e in h[2])


def next_plan(root: Path) -> dict:
    """The next measurement number, the file for its entry and the index section to add to."""
    found = holders(root)
    if not found:
        raise MeasureError(f"no measurement entry under {FOLDER}: start measurements-01-on.md by hand")
    stray = {h[0] for h in found if _took_stray(h[0], h[2], found)}
    open_files = [h for h in found if h[0] not in stray] or found
    path, text, items = max(open_files, key=lambda h: _top(h[2]))
    ids = [e[0] for e in items]
    follow = f"M-{max(number(e[0]) for h in found for e in h[2]) + 1:02d}"
    used = len(text.splitlines())
    room = MAX_LINES - used
    plan = {"next": follow, "file": f"{FOLDER}/{path.name}", "lines": used, "room": room, "new_file": room < ENTRY_ROOM,
            "notes": []}
    ranged = None if path in stray else RANGE_NAME.match(path.name)
    if plan["new_file"]:
        plan["file"] = f"{FOLDER}/measurements-{number(follow)}-on.md"
        plan["notes"].append(f"{path.name} has {room} lines free, under the {ENTRY_ROOM} an entry needs: a new file adds "
                             f"a section to the index and a count in scripts/docs_size.py, and the owner approves it")
        if ranged and ranged.group(2) == "on":
            plan["notes"].append(f"retitle or rename the closed `-on` file {path.name} (to "
                                 f"{new_name(ids, int(ranged.group(1)))}, its last entry is {ids[-1]}) and its index "
                                 f"heading in a commit before the registration, and fix each link to it")
        elif ranged and ranged.group(2) != str(number(ids[-1])):
            plan["notes"].append(f"rename {path.name} to {new_name(ids, int(ranged.group(1)))} (its name ends at "
                                 f"{ranged.group(2)}, its last entry is {ids[-1]}), and fix each link to it")
    elif ranged and ranged.group(2) not in ("on", str(number(follow))):
        plan["notes"].append(f"{path.name} ends its name at {ranged.group(2)}: rename it to "
                             f"{new_name([*ids, follow], int(ranged.group(1)))} with the entry, and fix each link to it")
    plan["index"] = _index_place(root, Path(plan["file"]).name, plan["new_file"], follow)
    return plan


def _index_place(root: Path, name: str, new_file: bool, follow: str) -> str:
    bullet = f"`- <title> ({follow})`"
    if new_file:
        where = next((p.name for p in index_files(root) if "Measurement" in p.read_text(encoding="utf-8")), "README.md")
        return (f"{where}: after the last section add `## [Measurements {number(follow)} and after]({name})`, a scope line "
                f"and {bullet}")
    for path in index_files(root):
        text = path.read_text(encoding="utf-8")
        if f"]({name})" in text:
            heading = next(ln for ln in text.splitlines() if ln.startswith("## ") and f"]({name})" in ln)
            return f'{path.name}, section "{heading}": add {bullet} after its last bullet'
    return f"the index: no section links {name}; add one with {bullet}"


def describe_plan(plan: dict) -> list[str]:
    where = "a new file" if plan["new_file"] else "room"
    out = [f"next: {plan['next']}",
           f"file: {plan['file']} ({where}; the last file has {plan['lines']} of {MAX_LINES} lines, {plan['room']} free)",
           f"index: {plan['index']}"]
    out += [f"note: {note}" for note in plan["notes"]]
    out.append("commit alone: the entry (Status, `Registered: pending`, Question, Sample, Measures, Prediction, Ship rule), "
               "its index bullet and STATUS.md's In progress line (one bullet of at most 300 characters: the number "
               "linked to the entry, the question in a few words, the state, the next step), landed on the trunk by "
               "itself; a second commit then "
               "replaces pending with the 40-character sha of the trunk commit that holds the first (after a squash "
               "merge, its squash commit, in a follow-up). No sample before the first commit")
    return out


def unquote(name: str) -> str:
    """A path as git prints it, C-quoted with octal bytes when it holds a byte core.quotepath escapes, as its text."""
    if len(name) < 2 or name[0] != '"' or name[-1] != '"':
        return name
    return codecs.escape_decode(name[1:-1].encode("utf-8"))[0].decode("utf-8", "replace")


def _new_name(named: re.Match) -> str:
    return unquote(f'"{named.group(1)}"') if named.group(1) is not None else named.group(2)


def parse_diff(text: str) -> dict[str, Diff]:
    """A commit's unified diff (zero context, renames found) as the lines each file added and removed.

    Each file is keyed from its `diff --git` line, so a deleted file, a mode-only change and a binary file count too."""
    files: dict[str, Diff] = {}
    current, in_hunk, new_at = None, False, 0
    for raw in text.splitlines():
        if raw.startswith("@@") and current is not None:
            found = HUNK.match(raw)
            new_at, in_hunk = (int(found.group(1)) if found else 0), True
        elif in_hunk and raw.startswith("+"):
            current.added.append((new_at, raw[1:]))
            new_at += 1
        elif in_hunk and raw.startswith("-"):
            current.removed.append(raw[1:])
        elif raw.startswith("diff --git "):
            named = GIT_LINE.match(raw)
            current = files.setdefault(_new_name(named), Diff()) if named else None
            in_hunk = False
        elif current is not None and raw.startswith("new file mode"):
            current.status = "new"
        elif current is not None and raw.startswith("deleted file mode"):
            current.status = "deleted"
        elif current is not None and raw.startswith("rename to "):
            current.status = "renamed"
        elif current is None and raw.startswith("+++ ") and raw != "+++ /dev/null":
            current = files.setdefault(unquote(raw[4:]).removeprefix("b/"), Diff())
    return files


def _entry_at(root: Path, sha: str, path: str, ident: str):
    code, text = git(root, "show", f"{sha}:{path}")
    if code != 0:
        return None
    for found in entries(text):
        if found[0] == ident:
            return text, found
    return None


def _index_lines(diff: Diff, ident: str, new_files: list[str]) -> tuple[bool, list[int]]:
    """Whether an index diff adds the entry's bullet, and the added lines it may not: anything but that bullet, and,
    when the registration starts a measurements file, one section heading linking it and one scope line."""
    mine, heading, scope, other = False, False, False, []
    for n, t in diff.added:
        bullet = BULLET.match(t)
        if not t.strip():
            continue
        if bullet and bullet.group(1) == ident:
            mine = True
        elif new_files and not heading and t.startswith("## ") and any(f"]({name})" in t for name in new_files):
            heading = True
        elif heading and not scope and not t.startswith(("#", "- ")):
            scope = True
        else:
            other.append(n)
    return mine, other


def _readme_count_only(diff: Diff) -> bool:
    """Whether README.md's diff swaps one number in the line that says `N registered measurements` and nothing else: the
    count CI's doc-check reads (the same pattern), which has to move with each new M-NN heading."""
    if diff.status != "modified" or len(diff.removed) != 1 or len(diff.added) != 1:
        return False
    old, new = README_COUNT.search(diff.removed[0]), README_COUNT.search(diff.added[0][1])
    return bool(old and new and old.group(1) != new.group(1)
                and (old.string[:old.start(1)], old.string[old.end(1):]) == (new.string[:new.start(1)], new.string[new.end(1):]))


def _registration(root: Path, sha: str, ident: str) -> list[str]:
    short = sha[:10]
    code, parents = git(root, "rev-list", "--parents", "-n", "1", sha)
    if code == 0 and len(parents.split()) > 2:
        return [f"{short} is a merge: cite the commit that added {ident}'s entry, not the merge"]
    code, text = git(root, "show", "--format=", "--no-color", "-U0", "-M", sha)
    if code != 0:
        return [f"cannot read {short}'s diff: fetch full history (git fetch --unshallow)"]
    files = parse_diff(text)
    if any(OLD_LAYOUT.match(path) for path in files):
        return _old_registration(files, short, ident)
    out, touched, text_at_sha, bulleted = [], False, "", False
    new_files = [p.rsplit("/", 1)[-1] for p, d in files.items()
                 if p.startswith(f"{FOLDER}/measurements-") and d.status == "new"]
    for path, diff in sorted(files.items()):
        name = path.rsplit("/", 1)[-1]
        in_folder = path.startswith(f"{FOLDER}/")
        if in_folder and name.startswith("measurements-"):
            found = _entry_at(root, sha, path, ident)
            lo, hi = (found[1][2], found[1][3]) if found else (0, -1)
            touched = touched or any(lo <= n <= hi for n, _ in diff.added)
            text_at_sha = text_at_sha or ("\n".join(found[0].splitlines()[lo - 1:hi]) if found else "")
            header = lo - 1 if found and diff.status == "new" else 0
            outside = [n for n, t in diff.added if t.strip() and not lo <= n <= hi and n > header]
            if diff.removed:
                out.append(f"{short} rewrites {len(diff.removed)} line(s) of {path}: a registration only adds {ident}; "
                           f"{FIX_SPLIT}")
            if outside:
                out.append(f"{short} adds {len(outside)} line(s) of {path} outside {ident} (first at line {outside[0]}): "
                           f"{FIX_SPLIT}")
        elif in_folder and (name == "README.md" or name.startswith("index-")):
            mine, other = _index_lines(diff, ident, new_files)
            bulleted = bulleted or mine
            if diff.removed or other or diff.status == "deleted":
                out.append(f"{short} changes {path} beyond {ident}'s bullet: {FIX_SPLIT}")
        elif path == "README.md" and _readme_count_only(diff):
            continue
        elif path not in ALLOWED_BESIDE:
            out.append(f"{short} also changes {path}: a registration holds the entry, its index bullet, STATUS.md and "
                       f"README.md's measurements count only; {FIX_SPLIT}")
    if not touched:
        out.append(f"{short} did not add or change {ident}'s entry: cite the commit that put the entry in")
    if not bulleted:
        out.append(f"{short} adds no `- <title> ({ident})` bullet to the index: add it in the registration commit")
    if touched and not (re.search(r"^Prediction\b", text_at_sha, re.M) and re.search(r"^Ship rule\b", text_at_sha, re.M)):
        out.append(f"{ident} at {short} has no Prediction or no Ship rule line: a prediction and its ship rule are in the "
                   f"registration commit, before any sample")
    return out


def _old_registration(files: dict, short: str, ident: str) -> list[str]:
    """A registration made before the docs/decisions move, judged by the old layout: the entry sits in the old 0002
    files and there is no index bullet, so only a stray file (fixtures aside) or a missing prediction or ship rule fails."""
    out = [f"{short} also changes {path}: a registration holds the entry, its index bullet and STATUS.md only; {FIX_SPLIT}"
           for path in sorted(files) if not OLD_LAYOUT.match(path) and path not in ALLOWED_BESIDE
           and not path.startswith("docs/fixtures/")]
    added = "\n".join(t for path, d in files.items() if OLD_LAYOUT.match(path) for _, t in d.added)
    if not (re.search(r"^[#*\s]*Predictions?\b", added, re.M | re.I)
            and re.search(r"^[#*\s]*(?:(?:Ship|Decision) rules?|What it decides)\b", added, re.M | re.I)):
        out.append(f"{ident} at {short} adds no Prediction or no Ship rule line to the old 0002 files: a prediction and its "
                   f"ship rule are in the registration commit, before any sample")
    return out


def _samples(root: Path, ident: str, sha: str) -> list[str]:
    unread = "cannot read the sample history: git {} failed in {}; fix the checkout (or fetch full history) and check again"
    code, listing = git(root, "ls-files", "-s")
    if code != 0:
        return [unread.format("ls-files", root)]
    code, when = git(root, "show", "-s", "--format=%ct", sha)
    if code != 0 or not when.isdigit():
        return [unread.format(f"show {sha[:10]}", root)]
    key = re.compile(rf"(?:^|/)m0*{number(ident)}[_-]", re.I)
    out = []
    for row in listing.splitlines():
        meta, _, path = row.partition("\t")
        path, blob = unquote(path), (meta.split() + ["", ""])[1]
        base = path.rsplit("/", 1)[-1].lower()
        if not (key.search(path) and base.endswith(SAMPLE_SUFFIXES) and any(w in base for w in SAMPLE_WORDS)):
            continue
        code, added = git(root, "log", "--diff-filter=A", "--format=%H %ct", "--", path)
        if code != 0:
            out.append(unread.format(f"log {path}", root))
            continue
        rows = [r.split() for r in added.splitlines() if r.strip()]
        if not rows:
            continue
        newest_add, stamp = rows[0]
        before = git(root, "merge-base", "--is-ancestor", newest_add, sha)[0] == 0 or int(stamp) < int(when)
        if before:
            out.append(f"sample file {path} was added in {newest_add[:10]}, not after the registration commit {sha[:10]}: a run "
                       f"made before the registration does not count; run again after registering")
            continue
        out += _first_bytes(root, path, blob, sha, when, unread)
    return out


def _first_bytes(root: Path, path: str, blob: str, sha: str, when: str, unread: str) -> list[str]:
    """The sample's bytes judged by the first commit that held them under any name, so a file deleted or renamed away
    and added back, its bytes unchanged, still dates from that first commit."""
    code, held = git(root, "log", "--format=%H %ct", f"--find-object={blob}", "HEAD")
    if code != 0:
        return [unread.format(f"log --find-object for {path}", root)]
    rows = [r.split() for r in held.splitlines() if r.strip()]
    if not rows:
        return []
    first, stamp = rows[-1]
    if git(root, "merge-base", "--is-ancestor", first, sha)[0] == 0 or int(stamp) < int(when):
        return [f"sample file {path} holds the same bytes as {first[:10]}, not after the registration commit {sha[:10]}: "
                f"a run made before the registration does not count, even re-added; run again after registering"]
    return []


def _result(text: str, ident: str) -> list[str]:
    result, decision = RESULT.search(text), DECISION.search(text)
    stated = decision.group(1).strip() if decision else ""
    out = []
    if result and not decision:
        out.append(f"{ident} has a Result and no `Decision:` line: add `Decision:` saying what ships, holds or is rethought "
                   f"by the ship rule")
    elif decision and len(stated.split()) < 4:
        out.append(f"{ident}'s `Decision:` names no decision: say what ships, holds or is rethought by the ship rule")
    if decision and not result:
        out.append(f"{ident} has a Decision and no Result line: record the result the decision rests on")
    status = STATUS.search(text)
    if status and status.group(1).startswith("Run") and not result:
        out.append(f"{ident}'s Status says it ran but it has no Result line: add `Result (<date>, ...)`")
    return out


def check(root: Path, ident: str) -> dict:
    """The problems with one measurement entry and the commit that registered it."""
    if not IDENT.match(ident):
        raise MeasureError(f"{ident!r} is not a measurement id: use M-NN, such as M-58")
    found = next(((p, t, e) for p, t, items in holders(root) for e in items if e[0] == ident), None)
    if found is None:
        raise MeasureError(f"no entry {ident} under {FOLDER}: run `measure next` for the next number")
    path, text, (_, _, lo, hi) = found
    body = "\n".join(text.splitlines()[lo - 1:hi])
    sha = (REGISTERED.search(body) or [None, ""])[1]
    problems = _result(body, ident)
    if sha == PENDING:
        problems.append(f"{ident} is `Registered: {PENDING}`: land the entry alone on the trunk, then replace pending "
                        f"with the 40-character sha of the trunk commit that holds it (after a squash merge, its squash "
                        f"commit)")
    elif not SHA.fullmatch(sha):
        problems.append(f"{ident} has no `Registered: <full sha>` line: add the 40-character sha of the commit that put "
                        f"its prediction in")
    elif git(root, "cat-file", "-e", f"{sha}^{{commit}}")[0] != 0:
        problems.append(f"{ident} registers {sha[:10]}, which is not a commit here: fix the sha, or fetch full history")
    elif git(root, "merge-base", "--is-ancestor", sha, "HEAD")[0] != 0:
        problems.append(f"{ident} registers {sha[:10]}, which is not an ancestor of HEAD: register the prediction on this "
                        f"branch before its first sample")
    else:
        problems = _registration(root, sha, ident) + _samples(root, ident, sha) + problems
    return {"id": ident, "file": f"{FOLDER}/{path.name}", "registered": sha, "problems": problems,
            "warnings": cite_warnings(root, ident)}


def entry_texts(root: Path) -> dict[str, tuple[int, str]]:
    """Each measurement entry's first line and text, by id."""
    out = {}
    for _, text, items in holders(root):
        lines = text.splitlines()
        out.update({ident: (lo, "\n".join(lines[lo - 1:hi])) for ident, _, lo, hi in items})
    return out


def cite_warnings(root: Path, ident: str, lines: set[int] | None = None) -> list[str]:
    """The cited figures and SE sums of one entry that its linked entries or its counts do not bear out; with `lines`,
    only those on those file lines. A warning, never a failure."""
    found = entry_texts(root)
    if ident not in found:
        return []
    first, body = found[ident]
    warned = measure_cites.entry_warnings(body, ident, first, {i: t for i, (_, t) in found.items()})
    return [w for w in warned if lines is None or int(w.split(":", 1)[0][5:]) in lines]


def main(args) -> int:
    root = Path(args.root or ".").resolve()
    try:
        if args.action == "next":
            plan = next_plan(root)
            lines, payload = describe_plan(plan), plan
        else:
            if not args.id:
                raise MeasureError("measure check needs an id, such as M-58")
            payload = check(root, args.id)
            found = payload["problems"]
            lines = [f"WARN {w}" for w in payload["warnings"]] + [f"FAIL {p}" for p in found] + [
                f"{args.id}: {len(found)} problem(s)" if found else
                f"{args.id}: OK (registered {payload['registered'][:10]}, {payload['file']})"]
    except (MeasureError, lane_status.LaneStatusError) as exc:
        print(f"cannot {args.action}: {exc}", file=sys.stderr)
        return 2
    if args.json:
        print(json.dumps({"version": VERSION, "action": args.action, "result": payload}, indent=1))
    else:
        print("\n".join(lines))
    return 1 if args.action == "check" and payload["problems"] else 0
