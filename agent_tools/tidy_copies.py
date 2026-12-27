"""The synced build copies of worktrees on WSL and on the Linux host: removed with their worktree, orphans listed, a copy whose worktree exists never touched."""

import fnmatch
import os
import re
import subprocess
from dataclasses import dataclass, field
from pathlib import Path

from agent_tools import lane_config, owner

NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")
END = "::end"
SECS = 120
CONNECT_S = 10
WSL, HOST = "WSL", "host"


class CopiesError(Exception):
    """A listing or the worktree table could not be read; the message says what stays."""


@dataclass(frozen=True)
class Copies:
    dir: str
    wsl: tuple[str, ...]
    host_env: str = ""
    keep: tuple[str, ...] = ()

    def path(self, name: str) -> str:
        return f"{self.dir}/{name}"

    @property
    def targets(self) -> tuple[str, ...]:
        """The WSL copy folder only where lanes.json names a wsl command; the Linux host always."""
        return (WSL, HOST) if self.wsl else (HOST,)


@dataclass(frozen=True)
class Orphan:
    target: str
    name: str
    act: bool = False


@dataclass
class Scan:
    orphans: list[Orphan] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)


def of(proj) -> Copies | None:
    """The project's copies section, None when lanes.json has none; its keep globs are tidy.keep."""
    section = lane_config.copies(proj)
    if not section:
        return None
    return Copies(section["dir"], tuple(section["wsl"]), section.get("host_env", ""),
                  tuple(lane_config.tidy(proj).get("keep", [])))


def worktree_names(root, run) -> set[str]:
    """The folder name of every worktree git lists, the main checkout and a prunable one too; CopiesError when git cannot say."""
    try:
        done = run(["git", "--no-optional-locks", "-C", str(root), "worktree", "list", "--porcelain"],
                   capture_output=True, check=False)
    except OSError as exc:
        raise CopiesError(f"git worktree list could not run ({exc}): no copy is removed") from None
    if done.returncode != 0:
        raise CopiesError("git worktree list failed: no copy is removed")
    names = {Path(t.path).name for t in owner.parse_trees((done.stdout or b"").decode("utf-8", "replace"))}
    if not names:
        raise CopiesError("git worktree list gave no worktree: no copy is removed")
    return names


def _argv(copies: Copies, target: str, script: str, environ) -> list[str]:
    if target == WSL:
        return [*copies.wsl, script]
    host = (environ.get(copies.host_env) or "").strip() if copies.host_env else ""
    if not host:
        raise CopiesError(f"{copies.host_env or 'no host variable'} is not set")
    return ["ssh", "-n", "-o", "BatchMode=yes", "-o", f"ConnectTimeout={CONNECT_S}", host, script]


def _call(copies: Copies, target: str, script: str, run, environ) -> str:
    """The script's output on the target; CopiesError when it cannot run, times out or exits with anything but 0."""
    argv = _argv(copies, target, script, environ)
    try:
        done = run(argv, capture_output=True, check=False, timeout=SECS, stdin=subprocess.DEVNULL)
    except subprocess.TimeoutExpired:
        raise CopiesError(f"{target} gave no answer in {SECS} s") from None
    except OSError as exc:
        raise CopiesError(f"{target} could not run ({exc})") from None
    if done.returncode != 0:
        detail = (done.stderr or b"").decode("utf-8", "replace").strip()
        raise CopiesError(f"{target} exited {done.returncode}" + (f": {detail[:200]}" if detail else ""))
    return (done.stdout or b"").decode("utf-8", "replace")


def listing(copies: Copies, target: str, run, environ) -> list[str]:
    """The plain folder names under the copies folder on the target; CopiesError for a listing that is missing, fails or ends early."""
    script = (f'd="{copies.dir}"; [ -d "$d" ] || exit 3; '
              f"find \"$d\" -mindepth 1 -maxdepth 1 -type d -printf '%f\\n' || exit 4; echo {END}")
    lines = _call(copies, target, script, run, environ).splitlines()
    if not lines or lines[-1].strip() != END:
        raise CopiesError(f"{target} listing ended early")
    return sorted({n for n in (x.strip() for x in lines[:-1]) if NAME.fullmatch(n)})


def scan(copies: Copies, root, run, purge: bool = False, environ=None) -> Scan:
    """Each copy on WSL and the host that no worktree names, marked for removal only with purge; a target whose listing cannot be read lists nothing and says so."""
    environ = os.environ if environ is None else environ
    found = Scan()
    try:
        names = worktree_names(root, run)
    except CopiesError as exc:
        found.notes.append(f"copies: not listed, {exc}")
        return found
    for target in copies.targets:
        try:
            there = listing(copies, target, run, environ)
        except CopiesError as exc:
            found.notes.append(f"copies on {target}: not listed, {exc}; none removed there")
            continue
        found.orphans += [Orphan(target, n, purge) for n in there
                          if n not in names and not any(fnmatch.fnmatchcase(n, p) for p in copies.keep)]
    return found


def _remove_on(copies: Copies, target: str, name: str, run, environ) -> tuple[str, bool]:
    """(result line, failed): the copy removed when it is a real folder; a host that cannot be reached is left, not a failure."""
    script = (f'd="{copies.path(name)}"; if [ -d "$d" ] && [ ! -L "$d" ]; then rm -rf -- "$d" && echo removed '
              f"|| exit 5; else echo absent; fi")
    try:
        out = _call(copies, target, script, run, environ).strip()
    except CopiesError as exc:
        soft = target == HOST and not str(exc).startswith(f"{target} exited 5")
        return (f"left copy {name} on {target}: {exc}", not soft)
    return (f"removed copy {copies.path(name)} on {target}" if out == "removed"
            else f"no copy {copies.path(name)} on {target}", False)


def remove(copies: Copies, root, names: list[str], run, targets=None, environ=None) -> tuple[list[str], int]:
    """Removes the copy of each name on each target after the worktree table is read again: a name some worktree holds, or that is no plain folder name, is kept; an unreadable table removes nothing."""
    environ = os.environ if environ is None else environ
    try:
        held = worktree_names(root, run)
    except CopiesError as exc:
        return [f"kept copies of {', '.join(names)}: {exc}"], 1
    done, failed = [], 0
    for name in names:
        if not NAME.fullmatch(name):
            done.append(f"kept copy {name}: not a plain folder name")
        elif name in held:
            done.append(f"kept copy {name}: its worktree exists")
        else:
            for target in targets or copies.targets:
                text, bad = _remove_on(copies, target, name, run, environ)
                done.append(text)
                failed += bad
    return done, failed


def purge(copies: Copies, root, orphans: list[Orphan], run, environ=None) -> tuple[list[str], int]:
    """Removes each orphan marked for removal, each on its own target."""
    done, failed = [], 0
    for target in (WSL, HOST):
        marked = [o.name for o in orphans if o.act and o.target == target]
        if marked:
            got, bad = remove(copies, root, marked, run, (target,), environ)
            done += got
            failed += bad
    return done, failed


def suffix(copies: Copies | None, path: str | None) -> str:
    """The note a worktree's removal line carries when its copies go with it."""
    if copies is None or not path:
        return ""
    where = "WSL and the host" if copies.wsl else "the host"
    return f"; its copy {copies.path(Path(path).name)} on {where} goes with it"


def lines(copies: Copies | None, scanned: list[Orphan], notes: list[str]) -> list[str]:
    """The dry run's copy lines: each unreadable listing, then the orphans of each target on one line."""
    if copies is None:
        return []
    out = list(notes)
    for target in (WSL, HOST):
        mine = [o for o in scanned if o.target == target]
        if mine:
            verb = "remove" if any(o.act for o in mine) else "keep"
            how = "" if verb == "remove" else "; --orphans removes them"
            out.append(f"{verb} {len(mine)} orphan copies on {target} (no worktree names them{how}): "
                       + ", ".join(o.name for o in mine))
    return out
