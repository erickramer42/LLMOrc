"""What a job's branch changes, read from git and checked with no model: the paths, modes and sizes the relay refuses, and the paths it holds from the auto-arm (ADR-0225)."""

import re
from typing import Callable, Iterable, List, NamedTuple, Tuple

from tasks.projects import _glob

WORKFLOWS = (".github/**",)
GITMODULES = ".gitmodules"
CLAUDE_DIR = ".claude"
HELD_DEFAULT = (".githooks/**", f"{CLAUDE_DIR}/**", "plugin/hooks/**", "deploy/**", ".gitattributes")
SYMLINK, SUBMODULE = "120000", "160000"
CHUNK = 40
Git = Callable[..., object]


class PathsError(RuntimeError):
    """The branch's changes could not be read; nothing is taken on a branch that cannot be checked."""


class Policy(NamedTuple):
    """The owner's `dispatch.checked_writes` block as the checks read it. `refuse_paths` and `held_paths` add to the built-in
    lists; `workflows_allow` names roadmap items whose job may change `.github/**`; `secrets_allow` is (path glob, token shape)."""
    refuse_paths: Tuple[str, ...] = ()
    held_paths: Tuple[str, ...] = ()
    max_files: int = 300
    max_lines: int = 20000
    max_blob_kb: int = 1024
    binary_allow: Tuple[str, ...] = ()
    secrets_allow: Tuple[Tuple[str, str], ...] = ()
    workflows_allow: Tuple[str, ...] = ()


PROBLEM = ("dispatch.checked_writes takes refuse_paths, held_paths, binary_allow and workflows_allow as lists of strings (path globs, "
           "and for workflows_allow roadmap item ids), max_files, max_lines and max_blob_kb as whole numbers above 0, and "
           "secrets_allow as a list of {\"path\": <glob>, \"shape\": <token shape>}")
LISTS = ("refuse_paths", "held_paths", "binary_allow", "workflows_allow")
COUNTS = (("max_files", 300), ("max_lines", 20000), ("max_blob_kb", 1024))


def parse(value) -> Policy:
    """The `dispatch.checked_writes` block checked, the defaults when it is absent; a ValueError names the shape. The checks run
    on every job under run_in, so the block sets only what they allow and add."""
    if value is None:
        return Policy()
    if not isinstance(value, dict) or set(value) - {*LISTS, *(k for k, _ in COUNTS), "secrets_allow"}:
        raise ValueError(PROBLEM)
    out = {}
    for key in LISTS:
        items = value.get(key, [])
        if not isinstance(items, list) or not all(isinstance(i, str) and i.strip() and not i.startswith("/") for i in items):
            raise ValueError(PROBLEM)
        out[key] = tuple(items)
    for key, default in COUNTS:
        number = value.get(key, default)
        if isinstance(number, bool) or not isinstance(number, int) or number < 1:
            raise ValueError(PROBLEM)
        out[key] = number
    allow = value.get("secrets_allow", [])
    named = (lambda a: isinstance(a, dict) and set(a) == {"path", "shape"} and all(isinstance(v, str) and v.strip() for v in a.values()))
    if not isinstance(allow, list) or not all(named(a) for a in allow):
        raise ValueError(PROBLEM)
    return Policy(**out, secrets_allow=tuple((a["path"], a["shape"]) for a in allow))


class Change(NamedTuple):
    """One file of the branch's diff: git's status letter, its new mode (its old one for a delete), the lines added and
    deleted, whether git calls it binary and its new size in bytes (0 for a delete)."""
    status: str
    mode: str
    path: str
    lines: int = 0
    binary: bool = False
    size: int = 0


def matcher(pattern: str) -> "re.Pattern":
    """The rules glob of tasks/projects, read without regard to case (the host is Windows), and with no `/` in it at any depth."""
    return re.compile(_glob(pattern if "/" in pattern else f"**/{pattern}").pattern, re.IGNORECASE)


def _hit(patterns: Iterable[str], path: str) -> bool:
    return any(matcher(p).fullmatch(path) for p in patterns)


def _out(git: Git, *args: str) -> str:
    got = git(*args)
    if got.returncode != 0:
        raise PathsError(f"git {args[0]} could not read the branch's changes: {' '.join((got.stderr or '').split())[:200]}")
    return got.stdout or ""


def _sizes(git: Git, tip: str, paths: List[str]) -> dict:
    sizes = {}
    for i in range(0, len(paths), CHUNK):
        for entry in _out(git, "ls-tree", "-r", "-l", "-z", tip, "--", *paths[i:i + CHUNK]).split("\0"):
            meta, _, path = entry.partition("\t")
            parts = meta.split()
            if path and len(parts) == 4 and parts[3].isdigit():
                sizes[path] = int(parts[3])
    return sizes


def changes(git: Git, base: str, tip: str, max_files: int = 300) -> List[Change]:
    """Each file `tip` changes from `base`, by git's own diff with no external diff, text conversion or rename pairing; past
    `max_files` the blob sizes are left unread, since the file count refuses the branch anyway."""
    flags = ("--no-ext-diff", "--no-textconv", "--no-renames", "-z")
    tokens = _out(git, "diff", "--raw", "--no-abbrev", *flags, base, tip).split("\0")
    counts = {}
    for entry in _out(git, "diff", "--numstat", *flags, base, tip).split("\0"):
        added, _, rest = entry.partition("\t")
        deleted, _, path = rest.partition("\t")
        if path:
            counts[path] = (0, True) if added == "-" else (int(added) + int(deleted), False)
    found, i = [], 0
    while i < len(tokens) - 1:
        meta = tokens[i].split()
        if len(meta) != 5 or not meta[0].startswith(":"):
            raise PathsError(f"git diff gave a line the runner cannot read: {tokens[i][:80]!r}")
        old_mode, new_mode, status, path = meta[0][1:], meta[1], meta[4][:1], tokens[i + 1]
        lines, binary = counts.get(path, (0, False))
        found.append(Change(status, old_mode if status == "D" else new_mode, path, lines, binary))
        i += 2
    if len(found) > max_files:
        return found
    sizes = _sizes(git, tip, [c.path for c in found if c.status != "D" and c.mode != SUBMODULE])
    return [c._replace(size=sizes.get(c.path, 0)) for c in found]


def _unsafe(path: str) -> str:
    parts = path.split("/")
    if path.startswith("/") or ".." in parts or "\\" in path:
        return "a path that leaves the repository (a leading /, a .. part or a backslash)"
    if any(part.casefold() == ".git" for part in parts):
        return "a path with a .git part"
    return ""


def tree_names(git: Git, tip: str) -> List[str]:
    """Every path in `tip`'s tree, for the letter-case check of the paths the branch adds against the files it leaves alone."""
    return [name for name in _out(git, "ls-tree", "-r", "--name-only", "-z", tip).split("\0") if name]


def refusals(found: List[Change], policy: Policy, item: str = "", tree: Iterable[str] = ()) -> List[str]:
    """Why the branch is refused, one line per cause, each naming the path and never its content; empty when it passes. `tree`
    is every path at the branch's tip (tree_names): an added path that differs only in letter case from one there is refused."""
    out = []
    workflows_ok = item in policy.workflows_allow
    for c in found:
        why = ""
        if c.status != "D":
            why = _unsafe(c.path)
            if not why and c.mode == SUBMODULE:
                why = "a submodule entry"
            elif not why and c.mode == SYMLINK:
                why = "a symbolic link"
        if not why and matcher(GITMODULES).fullmatch(c.path):
            why = "a .gitmodules change"
        if not why and not workflows_ok and _hit(WORKFLOWS, c.path):
            why = "a workflow file: a branch's workflow runs with the repository's secrets"
        if not why and _hit(policy.refuse_paths, c.path):
            why = "a path the project's checked_writes.refuse_paths names"
        if not why and c.status != "D" and c.binary and not _hit(policy.binary_allow, c.path):
            why = "a binary file outside checked_writes.binary_allow"
        if not why and c.status != "D" and c.size > policy.max_blob_kb * 1024:
            why = f"a file over {policy.max_blob_kb} KB"
        if why:
            out.append(f"{c.path}: {why}")
    added = {c.path for c in found if c.status == "A"}
    untouched = {}
    for name in tree:
        if name not in added:
            untouched.setdefault(name.casefold(), name)
    seen = {}
    for c in found:
        if c.status == "D":
            continue
        other = seen.setdefault(c.path.casefold(), c.path)
        if c.status == "A" and other == c.path and c.path.casefold() in untouched and untouched[c.path.casefold()] != c.path:
            other = untouched[c.path.casefold()]
        if other != c.path:
            out.append(f"{c.path}: a path that differs from {other} only in letter case")
    if len(found) > policy.max_files:
        out.append(f"the branch changes {len(found)} files, over the {policy.max_files} the project allows (checked_writes.max_files)")
    total = sum(c.lines for c in found)
    if total > policy.max_lines:
        out.append(f"the branch changes {total} lines, over the {policy.max_lines} the project allows (checked_writes.max_lines)")
    return out


def held(found: List[Change], policy: Policy) -> List[str]:
    """The paths whose change keeps the pull request out of the auto-arm: code that runs as the owner once merged."""
    return [c.path for c in found if _hit((*HELD_DEFAULT, *policy.held_paths), c.path)]
