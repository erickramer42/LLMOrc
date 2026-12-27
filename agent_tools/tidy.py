"""The clutter agents leave behind: stale untracked files at a repository's root, idle worktrees and expired files in the project's out folders (ADR-0156)."""

import os
import re
import shutil
import stat
import subprocess
import tempfile
import time
from dataclasses import dataclass, field
from functools import partial
from pathlib import Path

from agent_tools import build_home, lane_config, lane_status, prune, tidy_builds, tidy_copies, tidy_orphans
from tasks import root_files, stop_writes

DAYS = 7
OUT_DAYS = 14
LIVE_SECONDS = 86400
WALK_LIMIT = 20000
CASE_BLIND = os.name == "nt"
KEPT_NAMES = 3
SCRATCH_FOLDER = re.compile(r"^(tmp|temp|scratch)([-_.]|$)", re.I)


class TidyError(Exception):
    """git, the lane config or an out folder could not answer; the message names the fix."""


@dataclass
class Item:
    kind: str
    name: str
    path: str
    act: bool
    reason: str
    source: str = ""
    forced: bool = False
    pruned: prune.Item | None = None
    old: list[str] = field(default_factory=list)


@dataclass
class Plan:
    project: str
    root: Path
    days: int
    out_days: int
    items: list[Item] = field(default_factory=list)
    note: str = ""
    copies: tidy_copies.Copies | None = None
    orphans: list[tidy_copies.Orphan] = field(default_factory=list)
    copy_notes: list[str] = field(default_factory=list)
    home: build_home.Home | None = None


def _age(now: float, stamp: float) -> float:
    return (now - stamp) / 86400


def _newest(path: Path) -> float:
    """The newest modification time in a file or, for a folder, anywhere under it (not following links)."""
    try:
        newest = path.lstat().st_mtime
    except OSError:
        return time.time()
    if not path.is_dir() or path.is_symlink():
        return newest
    seen = 0
    for base, folders, files in os.walk(path):
        for name in folders + files:
            seen += 1
            if seen > WALK_LIMIT:
                return time.time()
            try:
                newest = max(newest, os.lstat(os.path.join(base, name)).st_mtime)
            except OSError:
                continue
    return newest


def untracked_root(root: Path, run) -> list[str]:
    """Each untracked, non-ignored entry directly in the root; a folder ends with a slash."""
    done = run(["git", "--no-optional-locks", "-C", str(root), "ls-files", "--others", "--exclude-standard",
                "--directory", "-z"], capture_output=True, check=False)
    if done.returncode != 0:
        raise TidyError(f"git ls-files failed: {(done.stderr or b'').decode('utf-8', 'replace').strip()[:300]}")
    names = (done.stdout or b"").decode("utf-8", "replace").split("\0")
    return sorted(n for n in names if n and "/" not in n.rstrip("/"))


def _client_projects(client_dir: Path | None) -> Path:
    home = os.environ.get("CLAUDE_CONFIG_DIR")
    return client_dir or (Path(home) if home else Path.home() / ".claude") / "projects"


def _under(name: str, key: str) -> bool:
    """Whether a client project folder is the key's or one below it; the client names it from the session's own path, whose case Windows does not fix."""
    if CASE_BLIND:
        name, key = name.lower(), key.lower()
    return name == key or name.startswith(key + "-")


def live_session(path: str, now: float, client_dir: Path | None = None) -> str | None:
    """A reason when a coding-agent session wrote a transcript for this folder or one below it in the last day, else None."""
    key = re.sub(r"[^A-Za-z0-9]", "-", str(path).rstrip("/\\"))
    base = _client_projects(client_dir)
    try:
        folders = [f for f in base.iterdir() if _under(f.name, key)]
    except OSError:
        return None
    for folder in folders:
        try:
            newest = max((f.stat().st_mtime for f in folder.glob("*.jsonl")), default=0.0)
        except OSError:
            continue
        if now - newest < LIVE_SECONDS:
            return "a session wrote a transcript here in the last day"
    return None


def _root_item(folder: bool, name: str, path: str, act: bool, reason: str) -> Item:
    return Item("folder" if folder else "file", name, path, act, reason, "root")


def _tree_item(got: prune.Item, act: bool, reason: str, source: str = "prune", forced: bool = False) -> Item:
    return Item("worktree", got.name, got.path or "", act, reason, source, forced, got)


def _root_items(proj, days: int, rows, now: float, run) -> list[Item]:
    items = []
    for entry in untracked_root(proj.root, run):
        name = entry.rstrip("/")
        folder = entry.endswith("/")
        path = str(proj.root / name)

        verdict = partial(_root_item, folder, name, path)
        named = next((k for k, text in rows if lane_status._token(name).search(text)), None)
        if root_files.kept(name):
            items.append(verdict(False, "a dotfile or an all-caps project file stays"))
        elif named:
            items.append(verdict(False, f"the Sessions row {named} names it"))
        elif folder and not SCRATCH_FOLDER.match(name):
            items.append(verdict(False, "an untracked folder not named tmp, temp or scratch"))
        elif (age := _age(now, _newest(Path(path)))) < days:
            items.append(verdict(False, f"changed {age:.1f} days ago, under {days}"))
        else:
            items.append(verdict(True, f"untracked, not ignored, unchanged for {age:.0f} days"))
    return items


def _commit_age(root, head: str, now: float, run) -> float:
    return (now - float(prune._git(root, ["log", "-1", "--format=%ct", head], run).strip() or 0)) / 86400


def _worktree_items(proj, days: int, force: bool, now: float, run, pulls, client_dir) -> tuple[list[Item], str]:
    base = prune.plan(proj, run, now, pulls=pulls, lane_days=days)
    items = []
    for got in (i for i in base.items if i.kind == "worktree"):
        verdict = partial(_tree_item, got)
        live = live_session(got.path, now, client_dir) if got.path else None
        if live and (got.act or got.dirty or got.reason == prune.NO_PULL):
            items.append(verdict(False, live))
        elif got.act:
            items.append(verdict(True, got.reason))
        elif got.dirty and force:
            items.append(verdict(True, f"{got.reason}, removed with --force; the branch stays", "idle", True))
        elif got.reason == prune.NO_PULL and got.path:
            age = _commit_age(proj.root, got.head, now, run)
            dirty = prune._dirty(got.path, run)
            if age < days:
                items.append(verdict(False, f"{got.reason}; a commit {age:.1f} days ago, under {days}"))
            elif dirty and not force:
                items.append(verdict(False, f"{got.reason}, no commit for {age:.0f} days; {dirty}: --force removes it"))
            else:
                text = f"{got.reason}, no commit for {age:.0f} days and no lane holds it; the branch stays"
                items.append(verdict(True, f"{text}, {dirty}" if dirty else text, "idle", bool(dirty)))
        else:
            items.append(verdict(False, got.reason))
    return items, base.note


def _orphan_items(proj, days: int, now: float, run) -> list[Item]:
    return [Item(kind, name, path, act, reason, "orphan", old=builds)
            for kind, name, path, act, reason, builds in tidy_orphans.scan(proj.root, days, now, run)]


def _build_items(proj, trees: list[Item], now: float, run) -> list[Item]:
    home = build_home.of(proj)
    if home is None:
        return []
    leaving = {i.path for i in trees if i.act and i.path}
    items = [Item("build", name, path, act, reason, "build") for name, path, act, reason, _ in tidy_builds.rows(home, leaving)]
    return items + [Item("build", name, path, act, reason, "oldbuild")
                    for name, path, act, reason, _ in tidy_builds.old_rows(home, proj.root, now, run)]


def out_folders(proj, tmp: str | None = None) -> list[Path]:
    """The project's out folders: tidy.out_dirs in lanes.json, else status.log_dir cut before {tree}; {tmp} is the temp folder."""
    section = lane_config.tidy(proj)
    raws = section.get("out_dirs") or [
        d.split("{tree}")[0].rstrip("/\\") for d in [lane_config.status(proj).get("log_dir", "")] if d]
    found = []
    for raw in raws:
        path = Path(raw.replace("{tmp}", tmp or tempfile.gettempdir())).expanduser()
        found.append(path if path.is_absolute() else proj.root / path)
    return found


def _expired(folder: Path, out_days: int, now: float) -> list[str]:
    old, seen = [], 0
    for base, _, files in os.walk(folder):
        for name in files:
            seen += 1
            if seen > WALK_LIMIT:
                raise TidyError(f"{folder} holds over {WALK_LIMIT} files: remove the old ones by hand, then rerun")
            full = os.path.join(base, name)
            try:
                if _age(now, os.lstat(full).st_mtime) >= out_days:
                    old.append(full)
            except OSError:
                continue
    return old


def _out_items(proj, out_days: int, now: float, tmp: str | None) -> list[Item]:
    items = []
    for folder in out_folders(proj, tmp):
        try:
            inside = proj.root.resolve().is_relative_to(folder.resolve()) or folder.resolve() == proj.root.resolve()
        except OSError:
            inside = False
        if inside:
            raise TidyError(f"out folder {folder} holds the repository: fix tidy.out_dirs in lanes.json")
        if not folder.is_dir():
            continue
        children = [c for c in sorted(folder.iterdir()) if c.is_dir() and not c.is_symlink()]
        for child in children:
            old = _expired(child, out_days, now)
            size = sum(os.lstat(f).st_size for f in old if os.path.lexists(f))
            reason = f"{len(old)} files past {out_days} days ({size // 1024} KiB)"
            if old:
                items.append(Item("out", child.name, str(child), True, reason, "out", old=old))
    return items


def plan(proj, run=None, now: float | None = None, days: int | None = None, force: bool = False,
         pulls: list[dict] | None = None, client_dir: Path | None = None, tmp: str | None = None,
         purge: bool = False) -> Plan:
    """The root clutter, each worktree and each out folder as remove or keep with the reason; nothing is written."""
    run = run or subprocess.run
    now = time.time() if now is None else now
    try:
        section = lane_config.tidy(proj)
        answer = Plan(proj.name, proj.root, int(days or section.get("days", DAYS)), int(section.get("out_days", OUT_DAYS)))
        answer.items += _root_items(proj, answer.days, prune._rows(proj), now, run)
        trees, answer.note = _worktree_items(proj, answer.days, force, now, run, pulls, client_dir)
        answer.items += trees + _orphan_items(proj, answer.days, now, run) + _build_items(proj, trees, now, run) + _out_items(proj, answer.out_days, now, tmp)
        answer.home = build_home.of(proj)
        answer.copies = tidy_copies.of(proj)
        if answer.copies:
            found = tidy_copies.scan(answer.copies, proj.root, run, purge)
            answer.orphans, answer.copy_notes = found.orphans, found.notes
    except (prune.PruneError, lane_config.LaneConfigError) as exc:
        raise TidyError(str(exc)) from None
    answer.items.sort(key=lambda i: (not i.act, i.kind, i.name))
    return answer


def line(item: Item) -> str:
    where = f" ({item.path})" if item.path and item.kind != "out" else ""
    return f"{'remove' if item.act else 'keep'} {item.kind} {item.name}{where}: {item.reason}"


def _line(item: Item, answer: Plan) -> str:
    return line(item) + (tidy_copies.suffix(answer.copies, item.path) if item.act and item.kind == "worktree" else "")


def describe(answer: Plan, apply: bool = False, verbose: bool = False) -> list[str]:
    acts = sum(i.act for i in answer.items)
    kinds = {k: sum(1 for i in answer.items if i.act and i.kind == k) for k in ("file", "folder", "worktree", "out", "orphan", "loose", "build")}
    head = (f"tidy of {answer.project}: {acts} to remove ({kinds['file']} files, {kinds['folder']} folders, "
            f"{kinds['worktree']} worktrees, {kinds['out']} out folders with expired files, "
            f"{kinds['orphan']} orphan worktree folders, {kinds['loose']} loose worktree files, {kinds['build']} build folders), "
            f"{len(answer.items) - acts} kept; {answer.days} days, out folders {answer.out_days} days "
            f"({'applying' if apply else 'dry run, --apply acts'})")
    more = tidy_copies.lines(answer.copies, answer.orphans, answer.copy_notes)
    if not verbose:
        return [head] + ([answer.note] if answer.note else []) + [_line(i, answer) for i in answer.items if i.act] + more
    kept: dict[tuple[str, str], list[str]] = {}
    for item in (i for i in answer.items if not i.act):
        kept.setdefault((item.kind, re.sub(r"[#\d.]+", "N", item.reason)), []).append(item.name)
    rows = [f"keep {len(names)} {kind}{'s' * (len(names) != 1)}: {why} ({', '.join(names[:KEPT_NAMES])}{', ...' * (len(names) > KEPT_NAMES)})"
            for (kind, why), names in sorted(kept.items(), key=lambda kv: (-len(kv[1]), kv[0]))]
    return [head] + ([answer.note] if answer.note else []) + [_line(i, answer) for i in answer.items if i.act] + rows + more


def _writable(func, path, _):
    os.chmod(path, stat.S_IWRITE)
    func(path)


def _remove_root(item: Item, still: set[str]) -> str:
    target = Path(item.path)
    if item.name + ("/" if item.kind == "folder" else "") not in still:
        return f"skipped {item.kind} {item.name}: no longer untracked and not ignored"
    if target.is_symlink() or target.is_file():
        target.unlink()
    else:
        shutil.rmtree(target, onerror=_writable)
    return f"removed {item.kind} {item.name}"


def apply_root(answer: Plan, run=None) -> tuple[list[str], int]:
    """Removes each marked root entry that is still untracked and not ignored; never a tracked file."""
    stop_writes.check("tidy apply root", answer.project)
    run = run or subprocess.run
    still = set(untracked_root(answer.root, run))
    done, failed = [], 0
    for item in (i for i in answer.items if i.act and i.source == "root"):
        try:
            done.append(_remove_root(item, still))
        except OSError as exc:
            done.append(f"failed {item.kind} {item.name}: {exc}")
            failed += 1
    return done, failed


def apply_out(answer: Plan, now: float | None = None) -> tuple[list[str], int]:
    """Removes each file in a marked out folder that is still past its time, then the folders left empty."""
    stop_writes.check("tidy apply out", answer.project)
    now = time.time() if now is None else now
    done, failed = [], 0
    for item in (i for i in answer.items if i.act and i.source == "out"):
        count = 0
        for full in item.old:
            try:
                if _age(now, os.lstat(full).st_mtime) >= answer.out_days:
                    os.chmod(full, stat.S_IWRITE)
                    os.unlink(full)
                    count += 1
            except FileNotFoundError:
                continue
            except OSError as exc:
                done.append(f"failed out file {full}: {exc}")
                failed += 1
        for base, folders, files in os.walk(item.path, topdown=False):
            if not folders and not files and base != item.path:
                try:
                    os.rmdir(base)
                except OSError:
                    continue
        done.append(f"removed {count} expired files under {item.path}")
    return done, failed


def apply_worktrees(answer: Plan, run=None, now: float | None = None, client_dir: Path | None = None) -> tuple[list[str], int]:
    """Removes each marked worktree, a live session read again first; merged ones through prune, the rest keeping their branch; then git worktree prune."""
    stop_writes.check("tidy apply worktrees", answer.project)
    run = run or subprocess.run
    now = time.time() if now is None else now
    done, failed = [], 0
    marked = [i for i in answer.items if i.act and i.kind == "worktree"]
    for item in marked:
        live = live_session(item.path, now, client_dir)
        if live:
            done.append(f"skipped worktree {item.name}: {live}")
            failed += 1
        elif item.source == "prune":
            lines, bad = prune.apply(prune.Plan(answer.project, answer.root, items=[item.pruned], copies=answer.copies), run)
            done += lines
            failed += bad
        else:
            args = ["worktree", "remove", *(["--force"] if item.forced else []), item.path]
            try:
                prune._git(answer.root, args, run)
                done.append(f"removed worktree {item.path}; the branch stays")
                if answer.copies:
                    got, bad = tidy_copies.remove(answer.copies, answer.root, [Path(item.path).name], run)
                    done += got
                    failed += bad
            except prune.PruneError as exc:
                done.append(f"failed worktree {item.name}: {exc}")
                failed += 1
    if marked:
        try:
            prune._git(answer.root, ["worktree", "prune"], run)
            done.append("ran git worktree prune")
        except prune.PruneError as exc:
            done.append(f"failed git worktree prune: {exc}")
            failed += 1
    return done, failed


def apply_builds(answer: Plan) -> tuple[list[str], int]:
    """Removes each marked build folder whose worktree is gone by now (after the worktrees went)."""
    stop_writes.check("tidy apply builds", answer.project)
    done, failed = [], 0
    for item in (i for i in answer.items if i.act and i.source == "build"):
        try:
            done.append(tidy_builds.remove(item.path))
        except OSError as exc:
            done.append(f"failed build folder {item.name}: {exc}")
            failed += 1
    return done, failed


def apply_old_builds(answer: Plan, run=None, now: float | None = None) -> tuple[list[str], int]:
    """Removes each marked old-root folder that is still idle and not a live worktree's link target, read again first."""
    stop_writes.check("tidy apply old builds", answer.project)
    run = run or subprocess.run
    now = time.time() if now is None else now
    done, failed = [], 0
    for item in (i for i in answer.items if i.act and i.source == "oldbuild"):
        try:
            done.append(tidy_builds.remove_old(item.path, answer.home, answer.root, now, run))
        except OSError as exc:
            done.append(f"failed old build folder {item.name}: {exc}")
            failed += 1
    return done, failed


def apply_copies(answer: Plan, run=None) -> tuple[list[str], int]:
    """Removes each orphan synced copy the plan marked (--orphans), each read against the worktree table again."""
    stop_writes.check("tidy apply copies", answer.project)
    if not (answer.copies and answer.orphans):
        return [], 0
    return tidy_copies.purge(answer.copies, answer.root, answer.orphans, run or subprocess.run)


def apply(answer: Plan, run=None, now: float | None = None, client_dir: Path | None = None) -> tuple[list[str], int]:
    lines, failed = [], 0
    for got, bad in (apply_root(answer, run), apply_out(answer, now), apply_worktrees(answer, run, now, client_dir),
                     apply_copies(answer, run), tidy_orphans.apply(answer, run), apply_builds(answer),
                     apply_old_builds(answer, run, now)):
        lines += got
        failed += bad
    return lines, failed
