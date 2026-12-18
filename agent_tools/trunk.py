"""The ref a branch is read against: origin's trunk when the repository has a remote, else its local main or master."""

from typing import List, Optional, Tuple

from agent_tools import precheck

NAMES = ("main", "master")
REMOTE = "origin"


def _out(run: precheck.Runner, repo: str, args: List[str]) -> Optional[str]:
    code, out = run(["git", "--no-optional-locks", "-C", repo, *args], repo, None)
    return out.strip() if code == 0 else None


def has_remote(run: precheck.Runner, repo: str) -> bool:
    return REMOTE in (_out(run, repo, ["remote"]) or "").split()


def _exists(run: precheck.Runner, repo: str, ref: str) -> bool:
    return _out(run, repo, ["rev-parse", "--verify", "--quiet", ref]) is not None


def base(run: precheck.Runner, repo: str) -> Tuple[str, List[str]]:
    """(the trunk ref, notes): origin's main or master; origin/main when origin has neither; with no origin the local one."""
    if has_remote(run, repo):
        found = next((f"{REMOTE}/{n}" for n in NAMES if _exists(run, repo, f"refs/remotes/{REMOTE}/{n}")), None)
        return found or f"{REMOTE}/{NAMES[0]}", []
    found = next((n for n in NAMES if _exists(run, repo, f"refs/heads/{n}")), None)
    if not found:
        raise precheck.PrecheckError(f"{repo} has no origin remote and no local main or master: pass the range, base..HEAD")
    return found, [f"no origin remote: the trunk is the local {found}; the pull request checks are unavailable"]


def range_spec(run: precheck.Runner, repo: str, given: Optional[str]) -> Tuple[str, List[str]]:
    """(base..head, notes): the given range, else the trunk's to HEAD."""
    if given:
        return given, []
    ref, notes = base(run, repo)
    return f"{ref}..HEAD", notes
