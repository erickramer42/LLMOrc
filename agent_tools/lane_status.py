"""One lane's worktree, push state, verify slot and running precheck: git, the coordination table and local state files, read only but for a dead waiter's queue ticket."""

import ctypes
import json
import os
import re
import subprocess
import tempfile
import time
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from agent_tools import board_rows, bounded, build_slots, lane_config, owner
from tasks import github_host

MARKER = "agent_tools-precheck.json"
LANE_FILE = "agent_tools-lane"
BY_FILE = "lane file"
SHA_REF = re.compile(r"@([0-9a-f]{7,40})(?![0-9a-zA-Z])")
PR_REF = re.compile(r"(?<![\w#/.-])#(\d+)(?!\d)")
MSYS = re.compile(r"^/([a-zA-Z])(?=/|$)")
LABEL = re.compile(r"\s+\([^()]*\)\s*$")
TEST_PLACE = re.compile(r"^(.+)\.(\d+)\.lock$")
MAX_LOOKUPS = 3
STILL_ACTIVE = 259
ACCESS_DENIED = 5
TRUNKS = ("refs/remotes/origin/HEAD", "refs/remotes/origin/main", "refs/remotes/origin/master")
TRACK = re.compile(r"(ahead|behind) (\d+)")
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
    stacked: list = field(default_factory=list)


@dataclass
class Refs:
    """Every local branch's tip, commit time, upstream and its ahead and behind counts, from one for-each-ref."""
    tips: dict = field(default_factory=dict)
    upstream: dict = field(default_factory=dict)
    track: dict = field(default_factory=dict)
    remotes: set = field(default_factory=set)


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


def denied(pid: int) -> bool:
    """Whether Windows refuses this caller the pid's process (access denied), which says some process holds the pid even
    though `alive` reads it as gone; False elsewhere and for a pid that does not exist."""
    if os.name != "nt" or pid <= 0:
        return False
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    handle = kernel.OpenProcess(0x1000, False, pid)
    if handle:
        kernel.CloseHandle(handle)
        return False
    return ctypes.get_last_error() == ACCESS_DENIED


def start_time(pid: int) -> int | None:
    """The process's start time, or None when it cannot be read; a reused pid has another one. Windows: GetProcessTimes
    ticks; elsewhere `posix_start_time`."""
    if pid <= 0:
        return None
    if os.name != "nt":
        return posix_start_time(pid)
    kernel = ctypes.windll.kernel32
    handle = kernel.OpenProcess(0x1000, False, pid)
    if not handle:
        return None
    stamps = (ctypes.c_ulonglong * 4)()
    try:
        ok = kernel.GetProcessTimes(handle, *(ctypes.byref(stamps, 8 * i) for i in range(4)))
        return int(stamps[0]) if ok else None
    finally:
        kernel.CloseHandle(handle)


def posix_start_time(pid: int, run=subprocess.run, proc: Path = Path("/proc")) -> int | None:
    """Linux: /proc/<pid>/stat field 22, ticks since boot; with no /proc (macOS, the BSDs): ps lstart, read in the C
    locale, as epoch seconds; None when neither can be read."""
    if proc.is_dir():
        try:
            return int((proc / str(pid) / "stat").read_text(encoding="utf-8").rsplit(")", 1)[1].split()[19])
        except (OSError, IndexError, ValueError):
            return None
    try:
        out = run(["ps", "-o", "lstart=", "-p", str(pid)], capture_output=True, text=True, timeout=10, check=False,
                  env={**os.environ, "LC_ALL": "C"})
        return int(time.mktime(time.strptime(" ".join(out.stdout.split()), "%a %b %d %H:%M:%S %Y")))
    except (OSError, subprocess.SubprocessError, ValueError, OverflowError):
        return None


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
        done = (run or bounded.run)(["git", "--no-optional-locks", "-C", str(path), *args],
                                    capture_output=True, check=False, timeout=bounded.GIT_SECS)
    except subprocess.TimeoutExpired:
        raise LaneStatusError(bounded.gave_no_answer(f"git {args[0]} in {path}", bounded.GIT_SECS, "git")) from None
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
    except (OSError, LaneStatusError):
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


def table(proj) -> tuple[str, list[tuple[str, str]]]:
    """The Sessions heading and each row's key and its text after the key, in table order."""
    config = lane_config.board(lane_config.load(proj))
    try:
        lines = (proj.root / config["file"]).read_text(encoding="utf-8").splitlines()
    except OSError:
        raise lane_config.LaneConfigError(f"no such file: {config['file']}: set board.file in lanes.json") from None
    rows = board_rows.table_rows(lines, config["section"])
    return config["section"], [(key, " | ".join(board_rows.cells(lines[at[0] - 1])[1:])) for key, at in rows.items()]


def lane_row(proj, lane: str) -> tuple[str, str]:
    """The Sessions row's key and its text after the key; an unknown lane is refused with the keys."""
    section, rows = table(proj)
    texts = dict(rows)
    key = lane if lane in texts else next((k for k in texts if k.split(" [")[0] == lane), None)
    if key is None:
        raise LaneStatusError(f"no lane {lane!r} under {section}: the lanes are {', '.join(texts) or 'none'}")
    return key, texts[key]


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


def gh_branch(github: str, run=None, host: str = github_host.DEFAULT_HOST):
    """A pull request's head branch through gh pr view, None when gh cannot say."""
    def branch_of(number: int) -> str | None:
        try:
            return owner.pull(github, number, run, host)["headRefName"]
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


def waiting(verify_dir: Path | None, is_alive=alive, now: float | None = None) -> list[str]:
    """The queue's tickets in turn order (`test_lock.in_line`: a release run ahead of later work), each as the tree it names, empty for
    a ticket that names none. A ticket whose waiter is gone (the lock holder's liveness rule) is removed as it is read, so a killed waiter
    leaves no place."""
    from agent_tools import test_lock  # trap: test_lock imports this module at load
    now = time.time() if now is None else now
    try:
        names = test_lock.in_line([p.name for p in (verify_dir / "verify.queue").iterdir() if p.is_file()], now)
    except (OSError, TypeError):
        return []
    me = test_lock.Who(0, 0, "")
    kept = []
    for name in names:
        path = verify_dir / "verify.queue" / name
        if test_lock.ticket_alive(path, me, now, is_alive):
            kept.append(name)
        else:
            test_lock.discard(path)
    found = [_holder(verify_dir / "verify.queue" / name) for name in kept]
    return [native(f[0]) if f and f[0] else "" for f in found]


def place(verify_dir: Path | None, tree_path: str, is_alive=alive) -> int | None:
    """The worktree's 1-based place in the verify queue, None when no ticket names it."""
    line = waiting(verify_dir, is_alive)
    mine = native(tree_path)
    return line.index(mine) + 1 if mine in line else None


def lock_line(verify_dir: Path | None, now: float) -> str:
    """The test lock's holder once, for a view of every worktree."""
    if verify_dir is None:
        return "test lock not configured"
    locks = test_holders(verify_dir)
    shown = ", ".join(f"{Path(tree).name} {age(now - since)}" for tree, since in locks)
    return f"test lock: {shown}" if locks else "test lock free"


def test_holders(verify_dir: Path, line: str = "verify") -> list[tuple[str, float]]:
    """Each holder of the test line's places as (tree, since): `<line>.lock` first, then `<line>.2.lock` and on."""
    found = [(1, verify_dir / f"{line}.lock")]
    try:
        found += [(int(m.group(2)), p) for p in verify_dir.iterdir() if (m := TEST_PLACE.match(p.name)) and m.group(1) == line]
    except OSError:
        pass
    held = [_holder(folder / "tree") for _, folder in sorted(found)]
    return [h for h in held if h and h[0]]


def build_holder(verify_dir: Path | None, now: float, folder: str = "build.lock") -> str:
    """The tree that holds a build lock folder and for how long, empty when it is free or not configured."""
    build = _holder(verify_dir / folder / "tree") if verify_dir else None
    return f"{Path(build[0]).name or build[0]} {age(now - build[1])}" if build and build[0] else ""


def verify_line(verify_dir: Path | None, tree_path: str, now: float, name_lock: bool = True) -> str:
    """Which verify-turn slot the worktree holds or waits for, from the test lock's, the build lock's and the queue's files."""
    if verify_dir is None:
        return "verify: not configured (lanes.json status.verify_dir)"
    mine = native(tree_path)
    locks = test_holders(verify_dir)
    held = [f"test lock {age(now - since)}" for tree, since in locks if native(tree) == mine]
    for slot, _, folder in build_slots.lock_folders(verify_dir):
        build = _holder(folder / "tree")
        if build and native(build[0]) == mine:
            held.append(f"{build_slots.Rule(slot).label()} {age(now - build[1])}")
    queued = place(verify_dir, tree_path)
    if queued is not None:
        held.append(f"queued {queued} of {len(waiting(verify_dir))}")
    if held:
        return "verify: " + ", ".join(held)
    if locks and name_lock:
        return f"verify: none (test lock: {', '.join(Path(tree).name for tree, _ in locks)})"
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


def read_refs(root, run=None) -> Refs | None:
    code, out = _git(root, ["for-each-ref", "--format=%(refname)%09%(objectname)%09%(committerdate:unix)%09"
                            "%(upstream:short)%09%(upstream:track,nobracket)", "refs/heads", "refs/remotes/origin"], run)
    if code != 0:
        return None
    refs = Refs()
    for row in out.splitlines():
        name, sha, when, upstream, track = (row.split("\t") + [""] * 5)[:5]
        if name.startswith("refs/remotes/"):
            refs.remotes.add(name.removeprefix("refs/remotes/"))
            continue
        branch = name.removeprefix("refs/heads/")
        refs.tips[branch] = (sha, int(when) if when.isdigit() else None)
        if upstream and track != "gone":
            counts = dict(TRACK.findall(track))
            refs.upstream[branch] = upstream
            refs.track[branch] = (int(counts.get("ahead", 0)), int(counts.get("behind", 0)))
    return refs


def _upstream(tree: owner.Tree, path: str, run, refs: Refs | None) -> str:
    if refs is not None:
        if tree.branch in refs.upstream:
            return refs.upstream[tree.branch]
        return f"origin/{tree.branch}" if f"origin/{tree.branch}" in refs.remotes else ""
    code, out = _git(path, ["rev-parse", "--abbrev-ref", "--symbolic-full-name", "@{upstream}"], run)
    if code != 0 or not out:
        code, _ = _git(path, ["rev-parse", "--verify", "--quiet", f"refs/remotes/origin/{tree.branch}"], run)
        out = f"origin/{tree.branch}" if code == 0 else ""
    return out


def _push_state(status: Status, path: str, run, refs: Refs | None = None) -> None:
    tree = status.tree
    if tree.branch is None:
        return
    status.upstream = _upstream(tree, path, run, refs)
    if not status.upstream:
        return
    if refs is not None and refs.upstream.get(tree.branch) == status.upstream \
            and refs.tips.get(tree.branch, ("",))[0] == tree.head:
        status.ahead, status.behind = refs.track[tree.branch]
        return
    code, counts = _git(path, ["rev-list", "--left-right", "--count", f"{status.upstream}...HEAD"], run)
    parts = counts.split()
    if code == 0 and len(parts) == 2 and all(p.isdigit() for p in parts):
        status.behind, status.ahead = int(parts[0]), int(parts[1])


def dot_git(path: str) -> Path | None:
    """The worktree's git directory, read from its .git folder or file without running git."""
    where = Path(path) / ".git"
    if where.is_dir():
        return where
    try:
        text = where.read_text(encoding="utf-8").strip()
    except OSError:
        return None
    if not text.startswith("gitdir:"):
        return None
    found = Path(text.removeprefix("gitdir:").strip())
    return found if found.is_absolute() else Path(path) / found


def trunk(root, run=None) -> str | None:
    for ref in TRUNKS:
        if _git(root, ["rev-parse", "--verify", "--quiet", ref], run)[0] == 0:
            return ref
    return None


def trunk_name(root, run=None, top: str | None = None) -> str:
    """The trunk as an upstream reads, origin/HEAD resolved to the branch it points at; `top` is the trunk ref
    when the caller has read it."""
    top = top or trunk(root, run)
    if top is None:
        return ""
    code, out = _git(root, ["rev-parse", "--abbrev-ref", top], run)
    return out if code == 0 else ""


def stacked(root, base: owner.Tree, spare: list, run=None, top: str | None = None) -> list:
    """The spare worktrees on a branch stacked on the base's head or under it, none merged into the trunk."""
    top = top or trunk(root, run)
    if not any(t.branch and t.path != base.path for t in spare):
        return []
    if top is None or _git(root, ["merge-base", "--is-ancestor", base.head, top], run)[0] == 0:
        return []
    names = set()
    for relation in (f"--contains={base.head}", f"--merged={base.head}"):
        code, out = _git(root, ["for-each-ref", "--format=%(refname)", relation, f"--no-merged={top}",
                                "refs/heads"], run)
        if code == 0:
            names |= {line.removeprefix("refs/heads/") for line in out.splitlines()}
    return [t for t in spare if t.branch in names and t.path != base.path]


def configured_dir(proj, key: str, tree: str = "") -> Path | None:
    """A status folder from lanes.json: {tmp} the temp folder, {tree} the given name, relative from the project's root."""
    raw = lane_config.status(proj).get(key)
    if not raw:
        return None
    path = Path(raw.replace("{tmp}", tempfile.gettempdir()).replace("{tree}", tree)).expanduser()
    return path if path.is_absolute() else proj.root / path


def verify_dir(proj) -> Path | None:
    return configured_dir(proj, "verify_dir")


def lane_marks(trees: list) -> dict:
    """Each worktree's lane, from the agent_tools-lane file a lane writes in the worktree's git directory."""
    marks = {}
    for tree in trees[1:]:
        where = dot_git(tree.path)
        try:
            name = (where / LANE_FILE).read_text(encoding="utf-8").strip() if where else ""
        except OSError:
            continue
        if name:
            marks[tree.path] = name.splitlines()[0].strip()
    return marks


def names(key: str, lane: str) -> bool:
    return lane in (key, key.split(" [")[0])


def holdings(rows: list, trees: list, marks: dict, branch_of=None, only: str | None = None) -> dict:
    """Each row's worktrees: those whose lane file names it, then its row's match among the worktrees no lane
    file names; branch_of looks pull requests up for every row, or for the row `only` names."""
    held = {}
    for key, text in rows:
        own = [t for t in trees[1:] if not t.prunable and names(key, marks.get(t.path, ""))]
        free = trees[:1] + [t for t in trees[1:] if t.path not in marks]
        lookup = branch_of if only in (None, key) else None
        tree, how, more = choose(free, text, lookup)
        held[key] = [(t, BY_FILE, 0) for t in own] + ([(tree, how, more)] if tree else [])
    return held


def holding(key: str, text: str, held: list) -> Status:
    """The row's match as the lane's worktree, else its first lane file's; the others listed with it."""
    status = Status(key, text)
    if not held:
        return status
    first = next((h for h in held if h[1] != BY_FILE), held[0])
    status.tree, status.how, status.more = first
    status.stacked = [Status(key, text, tree=t, how=h, more=m) for t, h, m in held if t is not first[0]]
    return status


def find(proj, lane: str, run=None, branch_of=None, now: float | None = None, is_alive=alive) -> Status:
    """The lane's worktrees by lane file and by its row, then those stacked on its own that no lane holds."""
    key, text = lane_row(proj, lane)
    trees = owner.parse_trees(owner.git_read(proj.root, ("worktree", "list", "--porcelain"), run))
    marks = lane_marks(trees)
    held = holdings(table(proj)[1], trees, marks, branch_of, only=key)
    status = holding(key, text, held[key])
    if status.tree is None:
        return status
    taken = {t.path for got in held.values() for t, _, _ in got} | set(marks)
    spare = [t for t in trees[1:] if not t.prunable and t.path not in taken]
    status.stacked += [Status(key, text, tree=t, how=on(status.tree))
                       for t in stacked(proj.root, status.tree, spare, run)]
    for one in [status, *status.stacked]:
        fill(proj, one, run, now, is_alive)
    return status


def on(base: owner.Tree) -> str:
    return f"stacked on {base.branch or base.head[:8]}"


def fill(proj, status: Status, run=None, now: float | None = None, is_alive=alive, refs: Refs | None = None,
         name_lock: bool = True) -> Status:
    """The worktree's last commit, push state, verify slot and precheck, read into the status."""
    now = time.time() if now is None else now
    tree = status.tree
    status.shown_path = _shown(proj.root, tree.path)
    tip = refs.tips.get(tree.branch) if refs is not None and tree.branch else None
    if tip and tip[0] == tree.head:
        status.committed = tip[1]
    else:
        code, out = _git(tree.path, ["log", "-1", "--format=%ct"], run)
        status.committed = int(out) if code == 0 and out.isdigit() else None
    _push_state(status, tree.path, run, refs)
    status.verify = verify_line(verify_dir(proj), tree.path, now, name_lock)
    status.precheck = precheck_line(dot_git(tree.path), now, is_alive)
    return status


def newest_first(statuses: list) -> list:
    return sorted(statuses, key=lambda s: -(s.committed or 0))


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


def _line(status: Status, now: float) -> str:
    tree = status.tree
    branch = tree.branch or f"detached at {tree.head[:8]}"
    more = f", +{status.more} more" if status.more else ""
    how = status.how if status.how.startswith("stacked") else f"by {status.how}{more}"
    committed = f"last commit {age(now - status.committed)} ago" if status.committed is not None else "last commit unread"
    return (f"{status.lane}: {branch} in {status.shown_path} ({how}) | {committed} | "
            f"{pushed(status)} | {status.verify} | {status.precheck}")


def describe(status: Status, now: float | None = None) -> str:
    """One line per worktree the lane holds, newest commit first."""
    if status.tree is None:
        return f"{status.lane}: {NOT_FOUND}"
    now = time.time() if now is None else now
    return "\n".join(_line(s, now) for s in newest_first([status, *status.stacked]))


def as_json(status: Status, now: float | None = None) -> dict:
    tree = status.tree
    return {"lane": status.lane, "task": status.task, "worktree": tree.path if tree else None,
            "branch": tree.branch if tree else None, "head": tree.head if tree else None,
            "matched_by": status.how or None, "more_matches": status.more,
            "last_commit_unix": status.committed, "upstream": status.upstream or None,
            "ahead": status.ahead, "behind": status.behind, "verify": status.verify or None,
            "precheck": status.precheck or None, "stacked": [as_json(s, now) for s in status.stacked],
            "line": describe(status, now)}
