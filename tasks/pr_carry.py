"""Whether an approval carries to a later head across merges of main (ADR-0095); git only through the project's clone, GitHub only through pr_github's client."""

from typing import List, NamedTuple, Optional

from tasks.board import Board, TaskError
from tasks.pr_github import GitHub
from tasks.pr_rules import matches, pr_records
from tasks.projects import Project, ProjectError

CLEAN, RESOLUTION = "clean", "resolution"
IDENTITY = ("-c", "user.name=carry", "-c", "user.email=carry@localhost")


class NoCarry(TaskError):
    """A head the approval does not carry to: it takes the normal read."""


class Carry(NamedTuple):
    rule: str
    merges: List[str]
    paths: List[str]
    resolved: List[str]
    sided: List[str] = []


def _one_side(proj: Project, merge: str, parents: List[str], files: List[str]) -> bool:
    """Whether every file's entry in the merge is byte for byte one parent's: a conflict resolved by taking a side."""
    def entry(rev: str, name: str) -> str:
        return proj.git("ls-tree", rev, "--", name).split("\t")[0].strip()
    return all(entry(merge, f) in (entry(parents[0], f), entry(parents[1], f)) for f in files)


def _names(text: str) -> List[str]:
    return sorted({n.strip("\n") for n in text.split("\0") if n.strip("\n")})


def plan(proj: Project, old: str, head: str, main: str) -> Carry:
    """How the approval at old carries to head, which descends from it: CLEAN
    when each commit since old that main lacks is a merge whose remerge-diff
    is empty, names only carry_paths files or only files resolved to one
    parent's side, or a commit changing only carry_paths files; RESOLUTION when the one merge whose remerge-diff names other files
    is the head; else NoCarry."""
    try:
        rows = [line.split() for line in
                proj.git("rev-list", "--parents", head, f"^{old}", f"^{main}").splitlines()]
        merges, paths, resolved, sided = [], set(), [], []
        for sha, *parents in rows:
            if len(parents) not in (1, 2):
                raise NoCarry(f"commit {sha[:12]} has {len(parents)} parents")
            files = _names(proj.git("show", "--remerge-diff", "--format=", "--name-only", "-z", sha)
                           if len(parents) == 2 else
                           proj.git("diff-tree", "--no-commit-id", "--name-only", "-r", "-z", sha))
            outside = [f for f in files if not matches(f, proj.carry_paths)]
            paths.update(f for f in files if f not in outside)
            if len(parents) == 1 and outside:
                raise NoCarry(f"commit {sha[:12]} changes {', '.join(outside)}")
            if len(parents) == 2:
                merges.append(sha)
            if outside and _one_side(proj, sha, parents, outside):
                sided.extend(outside)
            elif outside:
                resolved.append((sha, outside))
    except ProjectError as exc:
        raise NoCarry(str(exc)) from None
    if not rows:
        raise NoCarry(f"{head[:12]} adds no commit that main lacks")
    if not resolved:
        return Carry(CLEAN, merges, sorted(paths), [], sorted(set(sided)))
    if [sha for sha, _ in resolved] != [head]:
        raise NoCarry("a merge other than the head resolved conflicts in "
                      + ", ".join(sorted({f for _, files in resolved for f in files})))
    return Carry(RESOLUTION, merges, sorted(paths), resolved[0][1], sorted(set(sided)))


def merged(proj: Project, merge: str) -> str:
    """A commit of the tree git's own merge of the merge's two parents writes,
    conflict markers and all: the base whose diff to the merge is its
    resolution."""
    try:
        ours, theirs = proj.git("rev-list", "--parents", "-n", "1", merge).split()[1:]
    except (ProjectError, ValueError, IndexError) as exc:
        raise NoCarry(f"git's merge for {merge[:12]}: {exc}") from None
    return merged_with(proj, ours, theirs)


def merged_with(proj: Project, ours: str, theirs: str) -> str:
    """The commit of git's own merge of two commits, conflict markers and all."""
    try:
        tree = proj.git("merge-tree", "--write-tree", "--no-messages", ours, theirs,
                        ok=(1,)).split()[0]
        return proj.git(*IDENTITY, "commit-tree", tree, "-p", ours, "-p", theirs,
                        "-m", f"git's merge for {theirs[:12]}").strip()
    except (ProjectError, IndexError) as exc:
        raise NoCarry(f"git's merge of {ours[:12]} and {theirs[:12]}: {exc}") from None


def refusal(board: Board, gh: GitHub, repo: str, number: int, old: str) -> Optional[str]:
    """Why the reviews GitHub lists at old stop a carry, or None: one that
    requests changes there, or one dismissed there other than an approval a
    push made stale or a REQUEST_CHANGES this account dismissed (pr_dismiss)."""
    ours = {int(d["id"]) for _, r in pr_records(board, repo, number)
            for review in [r.get("review") or {}] + list(r.get("earlier") or [])
            for d in review.get("dismissed") or []}
    at = [r for r in gh.reviews(number) if r.get("commit_id") == old and r.get("id") not in ours]
    gone = gh.dismissals(number) if any(r.get("state") == "DISMISSED" for r in at) else {}
    for r in at:
        if r.get("state") == "CHANGES_REQUESTED":
            return f"review {r['id']} requests changes at {old[:12]}"
        entry = gone.get(r.get("id")) or {}
        if r.get("state") == "DISMISSED" and not (entry.get("dismissal_commit_id")
                                                  and entry.get("state") == "approved"):
            how = "by hand" if entry else "with no dismissal on the timeline"
            return f"review {r['id']} at {old[:12]} was dismissed {how}"
    return None


def approval(board: Board, gh: GitHub, number: int, record: dict) -> List[str]:
    """The line of the approval a resolution read carries, none for another
    read; NoCarry when the reviews at the approved head no longer allow it."""
    carry = record.get("carry")
    if not carry:
        return []
    why = refusal(board, gh, record["repo"], number, carry["from"])
    if why:
        raise NoCarry(f"the approval at {carry['from'][:12]} no longer carries: {why}")
    return [f"Carried from the approval at {carry['from'][:12]}: the merge at "
            f"{record['head'][:12]} resolved conflicts in {', '.join(carry['resolved'])}, and "
            "this read of only its resolution hunks holds no blocker."]
