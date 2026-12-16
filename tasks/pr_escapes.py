"""Candidate escaped bugs of merged pull requests the pool approved: later fix commits whose removed lines blame to the pull request (ADR-0068); local git and files, no model, no network."""

import json
import re
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Set, Tuple

from tasks.projects import Project, ProjectError

FIX = re.compile(r"fix(\([^)]*\))?!?:")
SQUASHED = re.compile(r".*\(#(\d+)\)$")
MERGED = re.compile(r"Merge pull request #(\d+)\b")
HUNK = re.compile(r"^@@ -(\d+)(?:,(\d+))? ")
BLAME_LINE = re.compile(r"^([0-9a-f]{40}) \d+ \d+")
SEP = "\x1f"
LABEL_KEYS = ("escaped", "not_escaped")


def approved_by_pool(records: List[dict], pool_tasks: Set[str]) -> Dict[int, str]:
    """Pull requests whose last posted review is an approval from a record the
    pool read, with that review's time."""
    last: Dict[int, Tuple[str, str, str]] = {}
    for rec in records:
        rv = rec.get("review")
        if isinstance(rv, dict) and rv.get("event"):
            now = (rv["posted_utc"], rv["event"], rec.get("task_id") or "")
            if rec["pr"] not in last or now > last[rec["pr"]]:
                last[rec["pr"]] = now
    return {pr: at for pr, (at, event, task) in last.items()
            if event == "APPROVE" and task in pool_tasks}


def merges(proj: Project, ref: str) -> Dict[int, str]:
    """Each pull request's merge commit on the ref's first-parent line, from a
    squash subject ending (#N) or a Merge pull request #N subject."""
    out: Dict[int, str] = {}
    for line in proj.git("log", "--first-parent", f"--format=%H{SEP}%s", ref).splitlines():
        sha, _, subject = line.partition(SEP)
        m = MERGED.match(subject) or SQUASHED.fullmatch(subject)
        if m:
            out.setdefault(int(m.group(1)), sha)
    return out


def pr_commits(proj: Project, merge: str) -> Set[str]:
    """The commits a merge brought in: its second parent's side for a merge
    commit, and the commit itself."""
    parents = proj.git("rev-list", "--parents", "-n", "1", merge).split()[1:]
    out = {merge}
    if len(parents) > 1:
        out.update(proj.git("rev-list", f"{parents[0]}..{parents[1]}").split())
    return out


def removed_ranges(diff: str) -> Dict[str, List[Tuple[int, int]]]:
    """Old-side line ranges a zero-context diff removes or changes, by path."""
    out: Dict[str, List[Tuple[int, int]]] = {}
    path = None
    header = False
    for line in diff.splitlines():
        if line.startswith("diff --git "):
            header, path = True, None
        elif header and line.startswith("--- "):
            path = line[6:] if line.startswith("--- a/") else None
        elif line.startswith("@@"):
            header = False
            m = HUNK.match(line)
            count = int(m.group(2)) if m and m.group(2) is not None else 1
            if m and path and count:
                out.setdefault(path, []).append((int(m.group(1)), int(m.group(1)) + count - 1))
    return out


def blamed_paths(proj: Project, fix: str) -> Dict[str, Set[str]]:
    """Each commit that last touched the lines a fix removed or changed, with the paths of those lines."""
    try:
        diff = proj.git("diff", "-U0", "--no-renames", "--no-color", "--no-ext-diff",
                        f"{fix}^", fix)
    except ProjectError:
        return {}
    out: Dict[str, Set[str]] = {}
    for path, spans in removed_ranges(diff).items():
        args = [x for a, b in spans for x in ("-L", f"{a},{b}")]
        try:
            text = proj.git("blame", "--porcelain", *args, f"{fix}^", "--", path)
        except ProjectError:
            continue
        for m in map(BLAME_LINE.match, text.splitlines()):
            if m:
                out.setdefault(m.group(1), set()).add(path)
    return out


def blamed(proj: Project, fix: str) -> Set[str]:
    """Commits that last touched the lines a fix removed or changed."""
    return set(blamed_paths(proj, fix))


def _is_ancestor(proj: Project, old: str, new: str) -> bool:
    try:
        proj.git("merge-base", "--is-ancestor", old, new)
        return True
    except ProjectError:
        return False


def candidate_paths(proj: Project, ref: str, approved: Iterable[int]) -> Dict[int, Dict[str, Set[str]]]:
    """For each approved, merged pull request, its later fix commits on the ref,
    oldest first, each with the paths whose removed lines blame to the pull request."""
    merged = {pr: m for pr, m in merges(proj, ref).items() if pr in set(approved)}
    owner: Dict[str, int] = {}
    for pr, merge in merged.items():
        for sha in pr_commits(proj, merge):
            owner[sha] = pr
    out: Dict[int, Dict[str, Set[str]]] = {pr: {} for pr in merged}
    if not merged:
        return out
    oldest = list(merged.values())[-1]
    rows = proj.git("log", "--no-merges", "--topo-order", "--reverse", f"--format=%H{SEP}%s",
                    f"{oldest}..{ref}").splitlines()
    for row in rows:
        sha, _, subject = row.partition(SEP)
        if not FIX.match(subject):
            continue
        hit: Dict[int, Set[str]] = {}
        for commit, paths in blamed_paths(proj, sha).items():
            if commit in owner:
                hit.setdefault(owner[commit], set()).update(paths)
        for pr in sorted(hit):
            if owner.get(sha) != pr and _is_ancestor(proj, merged[pr], sha):
                out[pr][sha] = hit[pr]
    return out


def candidates(proj: Project, ref: str, approved: Iterable[int]) -> Dict[int, List[str]]:
    """For each approved, merged pull request, the later fix commits on the ref
    whose removed lines blame to it, oldest fix first."""
    return {pr: list(fixes) for pr, fixes in candidate_paths(proj, ref, approved).items()}


Pair = Tuple[int, str]
LABELS_SHAPE = ('a labels file is {"escaped": [{"pr": 231, "fix": "89b7782"}], "not_escaped": [...]}: '
                "each label names a pull request and a fix sha of at least 7 characters")


def refresh(proj: Project, ref: str) -> Optional[str]:
    """Fetches a remote-tracking ref (origin/<branch>) from its remote, writing no
    other ref; None when it is fresh or the ref is a local name, else why not."""
    remote, _, branch = ref.partition("/")
    if not branch or remote != "origin":
        return None
    try:
        proj.git("fetch", "--quiet", "--no-tags", remote, branch)
    except ProjectError as exc:
        return str(exc).splitlines()[0]
    return None


def _label(entry: object) -> Pair:
    if (not isinstance(entry, dict) or set(entry) != {"pr", "fix"} or isinstance(entry["pr"], bool)
            or not isinstance(entry["pr"], int) or not isinstance(entry["fix"], str)
            or len(entry["fix"]) < 7):
        raise ProjectError(LABELS_SHAPE)
    return entry["pr"], entry["fix"]


def read_labels(path: Path) -> Dict[str, Set[Pair]]:
    """A labels file: {"escaped": [{"pr": N, "fix": sha}], "not_escaped": [...]}."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ProjectError(f"labels file {path} is not readable JSON: {exc}") from None
    if not isinstance(data, dict) or set(data) - set(LABEL_KEYS) or not all(
            isinstance(data.get(k, []), list) for k in LABEL_KEYS):
        raise ProjectError(LABELS_SHAPE)
    out = {k: {_label(e) for e in data.get(k, [])} for k in LABEL_KEYS}
    both = [(pr, fix) for pr, fix in out["escaped"] for pr2, fix2 in out["not_escaped"]
            if pr == pr2 and (fix.startswith(fix2) or fix2.startswith(fix))]
    if both:
        raise ProjectError(f"labels file marks pull request #{both[0][0]} and fix {both[0][1]} "
                           "both escaped and not escaped")
    return out


def _labeled(labels: Set[Pair], pr: int, sha: str) -> bool:
    return any(p == pr and sha.startswith(fix) for p, fix in labels)


def summarize(found: Dict[int, List[str]], labels: Optional[Dict[str, Set[Pair]]]) -> dict:
    """The candidates per pull request and over the window; an escape count,
    per pull request and fix pair, only from labels."""
    shas = sorted({s for v in found.values() for s in v})
    pairs = [(pr, s) for pr, v in sorted(found.items()) for s in v]
    out = {"prs_checked": len(found),
           "prs_with_candidates": sum(bool(v) for v in found.values()),
           "candidate_fixes": len(shas),
           "candidate_pairs": len(pairs),
           "per_pr": {str(pr): [s[:12] for s in v] for pr, v in sorted(found.items()) if v},
           "labels": None}
    if labels is not None:
        escaped = [x for x in pairs if _labeled(labels["escaped"], *x)]
        cleared = [x for x in pairs if _labeled(labels["not_escaped"], *x)]
        out["labels"] = {
            "escaped_pairs": len(escaped), "not_escaped_pairs": len(cleared),
            "unlabeled_pairs": len(pairs) - len(escaped) - len(cleared),
            "prs_with_an_escape": len({pr for pr, _ in escaped})}
    return out
