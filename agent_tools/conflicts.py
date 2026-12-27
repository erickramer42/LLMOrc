"""A merge's conflicts, dry-run with git merge-tree (no checkout, no ref written), and a CHANGELOG union."""

import re
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath

from agent_tools import changelog, where
from agent_tools.logtext import shorten

DEFAULT_DIR = Path(__file__).resolve().parent.parent / "logs" / "agent_tools_conflicts"
MARKDOWN = (".md", ".markdown")
MARKER = re.compile(rb"^<{7} ", re.M)
KIND = re.compile(r"^CONFLICT \((.+)\)$")


class ConflictsError(Exception):
    """A repository, pull request or commit that cannot be read; the message says why."""


@dataclass
class Side:
    label: str
    commit: str
    last: str = ""
    subject: str = ""
    commits: int = 0


@dataclass
class Conflict:
    path: str
    kinds: list
    stages: dict
    hunks: int | None = None
    head: Side | None = None
    onto: Side | None = None
    resolved: str | None = None
    resolution: changelog.Merged | None = None
    refused: str | None = None


@dataclass
class Answer:
    head: Side
    onto: Side
    base: str
    tree: str
    conflicts: list = field(default_factory=list)

    @property
    def markdown_only(self) -> bool:
        return bool(self.conflicts) and all(
            PurePosixPath(c.path).suffix.lower() in MARKDOWN for c in self.conflicts)


def _git(repo: str, args: list, ok=(0,)) -> bytes:
    out = where._git(repo, args)
    if out.returncode not in ok:
        detail = out.stderr.decode("utf-8", "replace").strip()
        raise ConflictsError(f"git {args[0]} failed" + (f": {shorten(detail, 300)}" if detail else ""))
    return out.stdout


def _has(repo: str, sha: str) -> bool:
    return where._git(repo, ["cat-file", "-e", f"{sha}^{{commit}}"]).returncode == 0


def fetch_pull(repo: str, number: int, onto: str, remote: str = "origin") -> tuple:
    """(head, onto) commit ids of a pull request and the remote's onto branch, fetched
    without writing FETCH_HEAD or any ref when the clone lacks them."""
    refs = [f"refs/pull/{number}/head", f"refs/heads/{onto}"]
    listed = _git(repo, ["ls-remote", remote, *refs]).decode("utf-8", "replace")
    found = dict(reversed(line.split("\t", 1)) for line in listed.splitlines() if "\t" in line)
    missing = [r for r in refs if r not in found]
    if missing:
        raise ConflictsError(f"{remote} has no {', '.join(missing)}")
    shas = [found[r] for r in refs]
    if not all(_has(repo, s) for s in shas):
        _git(repo, ["fetch", "--quiet", "--no-tags", "--no-write-fetch-head", remote, *refs])
    if not all(_has(repo, s) for s in shas):
        raise ConflictsError("a ref moved during the fetch; run it again")
    return shas[0], shas[1]


def resolve(repo: str, rev: str) -> str:
    try:
        return where.resolve(repo, rev)
    except where.WhereError as exc:
        raise ConflictsError(str(exc)) from None


def sides(repo: str, target: str, onto: str, remote: str = "origin") -> tuple:
    """The head and onto sides: a pull request number is fetched with the remote's onto
    branch; a local branch or commit merges with <remote>/<onto>, else <onto>."""
    if target.isdigit():
        head, base = fetch_pull(repo, int(target), onto, remote)
        return Side(f"#{target}", head), Side(onto, base)
    head = Side(target, resolve(repo, target))
    try:
        return head, Side(f"{remote}/{onto}", resolve(repo, f"{remote}/{onto}"))
    except ConflictsError:
        return head, Side(onto, resolve(repo, onto))


def _fields(raw: bytes) -> tuple:
    """The tree id, the conflicted-file entries and the messages of merge-tree -z output."""
    head, _, messages = raw.partition(b"\0\0")
    parts = head.split(b"\0")
    entries = [p.decode("utf-8", "replace") for p in parts[1:] if p]
    return parts[0].decode().strip(), entries, messages.split(b"\0")


def _kinds(messages: list) -> dict:
    out: dict = {}
    items = [m.decode("utf-8", "replace") for m in messages]
    i = 0
    while i < len(items) and items[i].strip().isdigit():
        count = int(items[i])
        paths, kind = items[i + 1:i + 1 + count], items[i + 1 + count]
        found = KIND.match(kind)
        if found:
            for path in paths:
                out.setdefault(path, []).append(found.group(1).replace("contents", "content"))
        i += count + 3
    return out


def _side(repo: str, side: Side, base: str, path: str) -> None:
    span = f"{base}..{side.commit}"
    count = _git(repo, ["rev-list", "--count", span, "--", path]).decode().strip()
    side.commits = int(count or 0)
    if side.commits:
        line = _git(repo, ["log", "-1", "--format=%h%x00%s", span, "--", path]).decode(
            "utf-8", "replace").strip()
        side.last, _, side.subject = line.partition("\0")


def dry_run(repo: str, head: Side, onto: Side) -> Answer:
    merge_base = _git(repo, ["merge-base", head.commit, onto.commit], ok=(0, 1)).decode().strip()
    raw = _git(repo, ["merge-tree", "--write-tree", "-z", "--messages", head.commit, onto.commit],
               ok=(0, 1))
    tree, entries, messages = _fields(raw)
    kinds, stages = _kinds(messages), {}
    for entry in entries:
        meta, _, path = entry.partition("\t")
        mode_obj_stage = meta.split()
        if len(mode_obj_stage) == 3:
            stages.setdefault(path, {})[int(mode_obj_stage[2])] = mode_obj_stage[1]
    answer = Answer(head, onto, merge_base, tree)
    for path in sorted(set(stages) | set(kinds)):
        item = Conflict(path, kinds.get(path, ["unknown"]), stages.get(path, {}))
        blob = where._git(repo, ["cat-file", "blob", f"{tree}:{path}"])
        if blob.returncode == 0 and "content" in item.kinds:
            item.hunks = len(MARKER.findall(blob.stdout))
        item.head, item.onto = Side(head.label, head.commit), Side(onto.label, onto.commit)
        if merge_base:
            _side(repo, item.head, merge_base, path)
            _side(repo, item.onto, merge_base, path)
        answer.conflicts.append(item)
    return answer


def _blob(repo: str, sha: str | None) -> str:
    return _git(repo, ["cat-file", "blob", sha]).decode("utf-8") if sha else ""


def is_changelog(path: str) -> bool:
    return PurePosixPath(path).name.lower() == "changelog.md"


def resolve_changelogs(repo: str, answer: Answer, out_dir: Path) -> None:
    """Writes each conflicted CHANGELOG's union under out_dir; a refusal names why."""
    for item in answer.conflicts:
        if not is_changelog(item.path):
            continue
        if item.kinds != ["content"] or not all(s in item.stages for s in (1, 2, 3)):
            item.refused = f"a {'/'.join(item.kinds)} conflict, not content on both sides"
            continue
        try:
            merged = changelog.merge(*(_blob(repo, item.stages[s]) for s in (1, 2, 3)),
                                     labels=(answer.head.label, answer.onto.label))
        except (changelog.ChangelogError, UnicodeDecodeError) as exc:
            item.refused = str(exc)
            continue
        out_dir.mkdir(parents=True, exist_ok=True)
        name = re.sub(r"[^\w.-]", "_", f"{answer.head.commit[:12]}-{item.path}")
        target = out_dir / name
        target.write_text(merged.text, encoding="utf-8", newline="")
        item.resolved, item.resolution = str(target), merged


def _who(side: Side) -> str:
    if not side.commits:
        return f"{side.label}: no commit since the base"
    more = f" (+{side.commits - 1})" if side.commits > 1 else ""
    return f"{side.label} {side.last} \"{shorten(side.subject, 60)}\"{more}"


def _changelog_lines(item: Conflict) -> list:
    if item.refused:
        return [f"    union refused: {item.refused}"]
    if not item.resolution:
        return []
    m = item.resolution
    out = [f"    union: {m.added} new head bullets, {m.exact} exact duplicates dropped, {m.dropped} removed by a side, "
           f"{len(m.near)} near pairs in markers; written to {item.resolved}"]
    for heading, head_bullet, _ in m.near[:5]:
        out.append(f"    pick: {heading or 'Unreleased'}: {shorten(head_bullet, 90)}")
    return out


def describe(answer: Answer) -> tuple:
    """The head lines and the per-file body lines of the digest."""
    n = len(answer.conflicts)
    top = (f"conflicts {answer.head.label} ({answer.head.commit[:10]}) onto {answer.onto.label} "
           f"({answer.onto.commit[:10]}): ")
    if not n:
        return [top + "merges cleanly"], []
    top += f"{n} files conflict, " + ("only Markdown" if answer.markdown_only else "not only Markdown")
    body = []
    for item in answer.conflicts:
        hunks = f", {item.hunks} hunks" if item.hunks is not None else ""
        missing = [label for stage, label in ((2, answer.head.label), (3, answer.onto.label))
                   if stage not in item.stages and "content" not in item.kinds]
        gone = f", deleted on {' and '.join(missing)}" if missing else ""
        body.append(f"  {'/'.join(item.kinds)} {item.path}{hunks}{gone}; "
                    f"{_who(item.head)}; {_who(item.onto)}")
        body += _changelog_lines(item)
    return [top], body


def as_json(answer: Answer) -> dict:
    def side(s: Side) -> dict:
        return vars(s)
    return {"head": side(answer.head), "onto": side(answer.onto), "base": answer.base,
            "tree": answer.tree, "markdown_only": answer.markdown_only,
            "conflicts": [{"path": c.path, "kinds": c.kinds, "hunks": c.hunks,
                           "stages": c.stages, "head": side(c.head), "onto": side(c.onto),
                           "resolved": c.resolved, "refused": c.refused,
                           "near": [{"group": g, "head": h, "onto": o}
                                    for g, h, o in (c.resolution.near if c.resolution else [])]}
                          for c in answer.conflicts]}
