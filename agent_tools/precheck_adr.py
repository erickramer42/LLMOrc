"""A branch's new ADR number that the trunk already holds: precheck fails and names the command that gives a free one."""

from typing import List, Set

from agent_tools import adr_reserve, open_claims, precheck
from agent_tools.precheck import PrecheckError, Result, Runner, run_process


def added_numbers(run: Runner, repo: str, base: str, head: str) -> Set[int]:
    """The ADR numbers the range's diff adds as a heading and does not also remove (a move or a retitle)."""
    code, out = run(["git", "--no-optional-locks", "-C", repo, "diff", "--no-renames", "-U0", base, head, "--",
                     *open_claims.ADR_DIR], repo, None)
    if code != 0:
        raise PrecheckError(f"git diff failed in {repo}: {out.strip()[:200]}")
    added: Set[int] = set()
    removed: Set[int] = set()
    for line in out.splitlines():
        match = open_claims.CLAIM.match(line)
        if match:
            (added if match.group(1) == "+" else removed).add(int(match.group(2)))
    return added - removed


def trunk_ref(run: Runner, repo: str, left: str) -> str:
    """The range's trunk side: origin's copy of it when there is one, as the range itself reads it."""
    if not left.startswith("origin/"):
        code, _ = run(["git", "--no-optional-locks", "-C", repo, "rev-parse", "--verify", "--quiet",
                       f"refs/remotes/origin/{left}"], repo, None)
        if code == 0:
            return f"origin/{left}"
    return left


def fork_point(run: Runner, repo: str, ref: str, head: str) -> str:
    """Where `head` left the trunk `ref` (empty when git cannot say): the headings after it are the branch's own, and
    not those the trunk holds that a main-based range would count as added."""
    code, out = run(["git", "--no-optional-locks", "-C", repo, "merge-base", ref, head], repo, None)
    return out.strip() if code == 0 else ""


def results(repo: str, spec: str, run: Runner = run_process, trunk: str = "") -> List[Result]:
    """A failure naming each new ADR number the trunk holds, or a note when the range or the trunk cannot be read;
    nothing otherwise. The trunk is `trunk` (the project's dispatch trunk branch) when given, else the range's left side:
    a pushed range is built on main, so its left side is not the trunk a dev project's numbers are taken on; with `trunk`
    the headings added are those since the branch left it, not since the range's base."""
    try:
        base, head, _ = precheck.resolve_range(run, repo, spec)
        ref = trunk_ref(run, repo, trunk or spec.split("..")[0])
        if trunk:
            base = fork_point(run, repo, ref, head) or base
        added = added_numbers(run, repo, base, head)
        if not added:
            return []
        taken = sorted(added & adr_reserve.trunk_numbers(run, repo, ref))
    except (PrecheckError, adr_reserve.ReserveError) as exc:
        return [Result("adr-number", "note", [f"not read: {exc}"])]
    if not taken:
        return []
    return [Result("adr-number", "fail", [
        f"ADR-{n:04d} is already on {ref} and this branch adds it again: renumber the heading and each reference to a "
        f"free number from `{adr_reserve.COMMAND}`" for n in taken])]
