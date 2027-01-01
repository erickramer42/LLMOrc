"""Whether a turn's diff needs a local build: lanes.json's turn.build_paths names the files whose change does, and a diff that changes none of them skips the build and its slot (ADR-0168); no model."""

import re
import subprocess

from agent_tools import doc_claims, precheck, trunk

KEY = "turn.build_paths"
STEP = "build skipped: no changed file matches turn.build_paths"
TOTAL = re.compile(r"Total Tests:\s*(\d+)")


class PathsError(ValueError):
    """A turn.build_paths value that cannot be used; the message names the fix."""


def parse(value) -> tuple | None:
    """turn.build_paths checked, as a tuple of globs; None when the key is absent, so every build runs."""
    if value is None:
        return None
    if not isinstance(value, list) or not value or not all(isinstance(g, str) and g.strip() for g in value):
        raise PathsError(f"{KEY} is a non-empty list of path globs (`**` spans folders): the files whose change "
                         f"needs a local build")
    return tuple(value)


def _git(top: str, *args: str) -> str | None:
    done = subprocess.run(["git", "--no-optional-locks", "-c", "core.quotepath=off", "-C", top, *args],
                          capture_output=True, check=False)
    return done.stdout.decode("utf-8", "replace") if done.returncode == 0 else None


def changed(top: str, base: str) -> list | None:
    """The paths changed since the merge base with `base`, uncommitted and untracked ones included; None when git cannot say."""
    fork = _git(top, "merge-base", "HEAD", base)
    tracked = _git(top, "diff", "--name-only", "--no-renames", fork.strip(), "--") if fork and fork.strip() else None
    untracked = _git(top, "ls-files", "--others", "--exclude-standard")
    if tracked is None or untracked is None:
        return None
    return [p for p in (tracked + untracked).splitlines() if p.strip()]


def named_regex(extra: list) -> str:
    """The test regex a turn's arguments name with `-R <regex>`, empty when they name none."""
    given = [extra[i + 1] for i, word in enumerate(extra[:-1]) if word == "-R"]
    return given[-1] if given else ""


def holds(top: str, listing: list, extra: list, run=precheck.run_process) -> str:
    """Why the tree's build cannot run the tests a skipped build leaves to it: empty when `listing` (the queue's `list`
    command, which prints ctest's `Total Tests: N`, given the turn's own `-R` regex) finds a case, else the line
    saying the build runs after all. A tree with no build, or one that does not hold the named case yet, lists none;
    a case that exists nowhere is still listed as none after the build, and the tests step fails on it."""
    regex = named_regex(extra)
    code, out = run(list(listing) + (["-R", regex] if regex else []), top, None)
    found = TOTAL.search(out or "")
    if code == 0 and found and int(found.group(1)) > 0:
        return ""
    what = f"holds no case matching {regex}" if regex else "holds no test"
    return f"turn: build runs after all: the tree's build {what}, so the tests half has nothing to run"


def skip_line(top: str, globs: tuple | None, paths=changed, run=precheck.run_process) -> str:
    """The line saying the build is skipped when the branch's diff against its merge base with the trunk changes no
    file the globs name; empty when the build runs: no globs, no trunk, a diff git cannot give, or a path that
    matches."""
    if not globs:
        return ""
    try:
        base, _ = trunk.base(run, top)
    except precheck.PrecheckError:
        return ""
    files = paths(top, base)
    if files is None or any(doc_claims.matches(p, globs) for p in files):
        return ""
    count = f"{len(files)} changed file{'' if len(files) == 1 else 's'}"
    return (f"turn: build skipped: none of the {count} since {base} matches {KEY}, so the build slot is not taken "
            f"and the pull request's CI builds")
