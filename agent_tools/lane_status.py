"""One lane's worktree, push state, verify slot and running precheck: git, the coordination table and local state files, read only."""

import ctypes
import json
import os
import re
import subprocess
import tempfile
import time
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from agent_tools import board_rows, lane_config, owner

MARKER = "agent_tools-precheck.json"
SHA_REF = re.compile(r"@([0-9a-f]{7,40})(?![0-9a-zA-Z])")
PR_REF = re.compile(r"(?<![\w#/.-])#(\d+)(?!\d)")
MSYS = re.compile(r"^/([a-zA-Z])(?=/|$)")
LABEL = re.compile(r"\s+\([^()]*\)\s*$")
MAX_LOOKUPS = 3
STILL_ACTIVE = 259
NOT_FOUND = "no worktree: its row names no branch, worktree folder, @sha or pull request a worktree holds"


class LaneStatusError(Exception):
    """The lane or the project cannot be read; the message names the fix."""


@dataclass
class Status:
    lane: str
    task: str
    tree: owner.Tree | None = None
    how: str = ""
    more: int = 0
    committed: int | None = None
    upstream: str = ""
    ahead: int | None = None
    behind: int | None = None
    verify: str = ""
    precheck: str = ""
    shown_path: str = ""


def alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if os.name == "nt":
        kernel = ctypes.windll.kernel32
        handle = kernel.OpenProcess(0x1000, False, pid)
        if not handle:
            return False
        code = ctypes.c_ulong()
        try:
            return bool(kernel.GetExitCodeProcess(handle, ctypes.byref(code))) and code.value == STILL_ACTIVE
        finally:
            kernel.CloseHandle(handle)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def age(secs: float) -> str:
    secs = max(0, int(secs))
    if secs < 60:
        return "<1m"
    minutes = secs // 60
    if minutes < 60:
        return f"{minutes}m"
    hours = minutes // 60
    if hours < 24:
        return f"{hours}h{minutes % 60:02d}m"
    return f"{hours // 24}d{hours % 24:02d}h"


def _git(path, args: list[str], run=None) -> tuple[int, str]:
    try:
        done = (run or subprocess.run)(["git", "--no-optional-locks", "-C", str(path), *args],
                                       capture_output=True, check=False)
    except OSError:
        return 1, ""
    return done.returncode, (done.stdout or b"").decode("utf-8", "replace").strip()


def git_dir(path, run=None) -> Path | None:
    code, out = _git(path, ["rev-parse", "--absolute-git-dir"], run)
    return Path(out) if code == 0 and out else None


@contextmanager
def marked(repo, kind: str, spec: str, run=None):
    """Keeps a marker in the checkout's git directory while a precheck runs; a marker that cannot be written is skipped."""
    path = None
    try:
        where = git_dir(repo, run)
        if where is not None:
            path = where / MARKER
            path.write_text(json.dumps({"pid": os.getpid(), "kind": kind, "range": spec,
                                        "started": datetime.now(timezone.utc).isoformat(timespec="seconds")}),
                            encoding="utf-8")
    except OSError:
        path = None
    try:
        yield
    finally:
        _unmark(path)


def _unmark(path: Path | None) -> None:
    if path is None:
        return
    try:
        if json.loads(path.read_text(encoding="utf-8")).get("pid") == os.getpid():
            path.unlink()
    except (OSError, ValueError, AttributeError):
        pass


def lane_row(proj, lane: str) -> tuple[str, str]:
    """The Sessions row's key and its text after the key; an unknown lane is refused with the keys."""
    config = lane_config.board(lane_config.load(proj))
    try:
        lines = (proj.root / config["file"]).read_text(encoding="utf-8").splitlines()
    except OSError:
        raise lane_config.LaneConfigError(f"no such file: {config['file']}: set board.file in lanes.json") from None
    rows = board_rows.table_rows(lines, config["section"])
    key = lane if lane in rows else next((k for k in rows if k.split(" [")[0] == lane), None)
    if key is None:
        raise LaneStatusError(f"no lane {lane!r} under {config['section']}: the lanes are {', '.join(rows) or 'none'}")
    return key, " | ".join(board_rows.cells(lines[rows[key][0] - 1])[1:])


def _token(name: str) -> re.Pattern:
    return re.compile(rf"(?<![\w/.-]){re.escape(name)}(?![\w/.-])")


def _first(*groups: tuple[str, list]) -> tuple[str, list]:
    for how, found in groups:
        if found:
            return how, _unique(found)
    return "", []


def _unique(trees: list) -> list:
    seen, kept = set(), []
    for tree in trees:
        if tree.path not in seen:
            seen.add(tree.path)
            kept.append(tree)
    return kept


def choose(trees: list[owner.Tree], text: str, branch_of=None) -> tuple[owner.Tree | None, str, int]:
    """The worktree the row names: by branch, folder name or @sha, then by a pull request's branch through branch_of."""
    lanes = [t for t in trees[1:] if not t.prunable]
    shas = SHA_REF.findall(text)
    how, found = _first(
        ("branch", [t for t in lanes if t.branch and _token(t.branch).search(text)]),
        ("folder", [t for t in lanes if _token(Path(t.path).name).search(text)]),
        ("@sha", [t for t in lanes if any(t.head.startswith(s) for s in shas)]))
    if not found and branch_of is not None:
        for number in list(dict.fromkeys(PR_REF.findall(text)))[:MAX_LOOKUPS]:
            branch = branch_of(int(number))
            found = [t for t in lanes if branch and t.branch == branch]
            if found:
                how = f"#{number}"
                break
    return (found[0], how, len(found) - 1) if found else (None, "", 0)


def gh_branch(github: str, run=None):
    """A pull request's head branch through gh pr view, None when gh cannot say."""
    def branch_of(number: int) -> str | None:
        try:
            return owner.pull(github, number, run)["headRefName"]
        except (owner.OwnerError, ValueError, KeyError, TypeError):
            return None
    return branch_of


def native(path: str, windows: bool = os.name == "nt") -> str:
    """A path as this machine compares it: an MSYS /e/ path as E:/ on Windows, case and separators folded."""
    if windows:
        path = MSYS.sub(lambda m: m.group(1).upper() + ":", path)
    return os.path.normcase(os.path.normpath(path))


def _holder(path: Path) -> tuple[str, float] | None:
    try:
        text = path.read_text(encoding="utf-8").strip()
        return LABEL.sub("", text).strip(), path.stat().st_mtime
    except OSError:
        return None


def verify_line(verify_dir: Path | None, tree_path: str, now: float) -> str:
    """Which verify-turn slot the worktree holds, from the lock's and the build slots' tree files."""
    if verify_dir is None:
        return "verify: not configured (lanes.json status.verify_dir)"
    mine = native(tree_path)
    lock = _holder(verify_dir / "verify.lock" / "tree")
    held = []
    if lock and native(lock[0]) == mine:
        held.append(f"test lock {age(now - lock[1])}")
    for slot in sorted((verify_dir / "verify.build").glob("*/tree")):
        found = _holder(slot)
        if found and native(found[0]) == mine:
            held.append(f"build slot {slot.parent.name} {age(now - found[1])}")
    if held:
        return "verify: " + ", ".join(held)
    if lock and lock[0]:
        return f"verify: none (test lock: {Path(lock[0]).name})"
    return "verify: none"


def precheck_line(where: Path | None, now: float, is_alive=alive) -> str:
    """Whether a precheck, the pre-push hook's included, runs in the worktree, from its marker."""
    if where is None:
        return "precheck: not read (no git directory)"
    try:
        marker = json.loads((where / MARKER).read_text(encoding="utf-8"))
        pid, kind = int(marker["pid"]), str(marker.get("kind", ""))
        started = datetime.fromisoformat(marker["started"]).timestamp()
    except FileNotFoundError:
        return "precheck: none"
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return f"precheck: marker unreadable ({MARKER})"
    if not is_alive(pid):
        return f"precheck: none (pid {pid} left its marker)"
    what = "for a push" if kind == "push" else f"on {marker.get('range') or 'a range'}"
    return f"precheck: running {what} {age(now - started)}"


def _push_state(status: Status, path: str, run) -> None:
    tree = status.tree
    if tree.branch is None:
        return
    code, out = _git(path, ["rev-parse", "--abbrev-ref", "--symbolic-full-name", "@{upstream}"], run)
    if code != 0 or not out:
        ref = f"refs/remotes/origin/{tree.branch}"
        code, _ = _git(path, ["rev-parse", "--verify", "--quiet", ref], run)
        out = f"origin/{tree.branch}" if code == 0 else ""
    if not out:
        return
    status.upstream = out
    code, counts = _git(path, ["rev-list", "--left-right", "--count", f"{out}...HEAD"], run)
    parts = counts.split()
    if code == 0 and len(parts) == 2 and all(p.isdigit() for p in parts):
        status.behind, status.ahead = int(parts[0]), int(parts[1])


def verify_dir(proj) -> Path | None:
    raw = lane_config.status(proj).get("verify_dir")
    if not raw:
        return None
    path = Path(raw.replace("{tmp}", tempfile.gettempdir())).expanduser()
    return path if path.is_absolute() else proj.root / path


def find(proj, lane: str, run=None, branch_of=None, now: float | None = None, is_alive=alive) -> Status:
    now = time.time() if now is None else now
    key, text = lane_row(proj, lane)
    status = Status(key, text)
    trees = owner.parse_trees(owner.git_read(proj.root, ("worktree", "list", "--porcelain"), run))
    status.tree, status.how, status.more = choose(trees, text, branch_of)
    if status.tree is None:
        return status
    path = status.tree.path
    status.shown_path = _shown(proj.root, path)
    code, out = _git(path, ["log", "-1", "--format=%ct"], run)
    status.committed = int(out) if code == 0 and out.isdigit() else None
    _push_state(status, path, run)
    status.verify = verify_line(verify_dir(proj), path, now)
    status.precheck = precheck_line(git_dir(path, run), now, is_alive)
    return status


def _shown(root: Path, path: str) -> str:
    try:
        return Path(path).resolve().relative_to(Path(root).resolve()).as_posix()
    except ValueError:
        return Path(path).as_posix()


def pushed(status: Status) -> str:
    if status.tree.branch is None:
        return "no upstream (detached)"
    if not status.upstream:
        return "no upstream"
    if status.ahead is None:
        return f"{status.upstream} not compared"
    if not (status.ahead or status.behind):
        return f"pushed ({status.upstream})"
    parts = [f"ahead {status.ahead}"] * bool(status.ahead) + [f"behind {status.behind}"] * bool(status.behind)
    return f"{', '.join(parts)} of {status.upstream}"


def describe(status: Status, now: float | None = None) -> str:
    if status.tree is None:
        return f"{status.lane}: {NOT_FOUND}"
    now = time.time() if now is None else now
    tree = status.tree
    branch = tree.branch or f"detached at {tree.head[:8]}"
    more = f", +{status.more} more" if status.more else ""
    committed = f"last commit {age(now - status.committed)} ago" if status.committed is not None else "last commit unread"
    return (f"{status.lane}: {branch} in {status.shown_path} (by {status.how}{more}) | {committed} | "
            f"{pushed(status)} | {status.verify} | {status.precheck}")


def as_json(status: Status, now: float | None = None) -> dict:
    tree = status.tree
    return {"lane": status.lane, "task": status.task, "worktree": tree.path if tree else None,
            "branch": tree.branch if tree else None, "head": tree.head if tree else None,
            "matched_by": status.how or None, "more_matches": status.more,
            "last_commit_unix": status.committed, "upstream": status.upstream or None,
            "ahead": status.ahead, "behind": status.behind, "verify": status.verify or None,
            "precheck": status.precheck or None, "line": describe(status, now)}
