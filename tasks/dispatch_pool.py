"""dispatch.warm_pool: fixed worktree paths whose build folders outlive each job, one job to a slot, each folder under its key (ADR-0172)."""

import contextlib
import hashlib
import json
import os
import shutil
import stat
import subprocess
import sys
import time
from pathlib import Path
from typing import Callable, Dict, Iterator, List, Optional

from tasks import dispatch_state, replace_retry
from tasks.dispatch_config import Config
from tasks.dispatch_env import main_root, process_env

CACHE = "CMakeCache.txt"
CACHE_KEYS = ("CMAKE_HOME_DIRECTORY", "CMAKE_CACHEFILE_DIR")
KEY_TIMEOUT_S = 120
ABSENT = b"<absent>"
CLAIM_WAIT_S = 10.0
UNREAD_GRACE_S = 10.0


def slot_path(cfg: Config, n: int) -> Path:
    """The fixed path of pool slot n; the dot, which no item id holds, keeps it apart from every job's own and from an area's."""
    return cfg.worktree_root / f"{cfg.lane_name}-pool.{n}"


def slot_of(cfg: Config, tree) -> Optional[int]:
    """The slot number of a pool worktree, or None for any other folder (a job's own, an area's or a lane's)."""
    if not cfg.warm_pool or not tree:
        return None
    path = Path(tree)
    head, _, number = path.name.rpartition(".")
    if head != f"{cfg.lane_name}-pool" or not number.isdigit() or path.parent.resolve() != cfg.worktree_root.resolve():
        return None
    return int(number)


def _dir(cfg: Config) -> Path:
    return cfg.state_dir / "pool"


def _lock(cfg: Config, n: int) -> Path:
    return _dir(cfg) / f"{n}.lock"


def _read(path: Path) -> Optional[dict]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def holder(cfg: Config, n: int) -> Optional[dict]:
    """The lock of slot n (item, round, pid, at), an empty dict for one that cannot be read, None when the slot has no lock."""
    return _read(_lock(cfg, n))


def live(cfg: Config, n: int, lock: dict, alive: Callable[[int], bool] = dispatch_state.alive_pid) -> bool:
    """Whether a slot's lock still holds: its item's newest record is not settled and names the slot, or its taker's process is
    alive while that record has not settled (the start before the record names the tree); a lock of a crashed start or of an
    item that merged, closed or was dropped holds nothing."""
    rec = dispatch_state.latest(dispatch_state.read_all(cfg.state_dir), str(lock.get("item") or ""))
    if rec is not None and rec["state"] in dispatch_state.SETTLED:
        return False
    if rec is not None and rec.get("worktree") and Path(rec["worktree"]).resolve() == slot_path(cfg, n).resolve():
        return True
    pid = lock.get("pid")
    return isinstance(pid, int) and not isinstance(pid, bool) and alive(pid)


def _break(cfg: Config, n: int) -> None:
    aside = _lock(cfg, n).with_name(f"{n}.lock.{os.getpid()}.stale")
    try:
        os.replace(_lock(cfg, n), aside)
    except FileNotFoundError:
        return
    aside.unlink(missing_ok=True)


@contextlib.contextmanager
def _guard(cfg: Config) -> Iterator[bool]:
    """The pool's claim lock, an operating-system lock the system frees when its holder ends, held while a slot lock is
    judged, broken, written or removed: True once held, False when another claim held it past CLAIM_WAIT_S."""
    with contextlib.ExitStack() as stack:
        try:
            stack.enter_context(dispatch_state.os_lock(_dir(cfg) / "claim.lock", CLAIM_WAIT_S, "another pool claim is running"))
        except TimeoutError:
            yield False
            return
        yield True


def _held(cfg: Config, n: int, lock: dict, alive: Callable[[int], bool]) -> bool:
    """Whether a slot lock found under the claim lock holds: an unreadable one (empty or garbled) holds until
    UNREAD_GRACE_S after it last changed, so a taker an earlier version runs is never taken over mid-write."""
    if not lock:
        try:
            return time.time() - _lock(cfg, n).stat().st_mtime < UNREAD_GRACE_S
        except OSError:
            return False
    return live(cfg, n, lock, alive)


def claim(cfg: Config, n: int, rec: dict, alive: Callable[[int], bool] = dispatch_state.alive_pid) -> bool:
    """Slot n locked for the job, by a file only one taker can create, under the pool's claim lock (`_guard`) so no claim
    reads a lock another is still writing; a lock that no longer holds is broken first. False when another job holds the
    slot or the claim lock cannot be had."""
    path = _lock(cfg, n)
    body = json.dumps({"item": rec["item"], "round": rec["round"], "pid": os.getpid(), "at": dispatch_state.stamp()})
    with _guard(cfg) as guarded:
        if not guarded:
            return False
        for _ in range(2):
            try:
                fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            except FileExistsError:
                lock = holder(cfg, n)
                if lock is not None and _held(cfg, n, lock, alive):
                    return False
                _break(cfg, n)
                continue
            with os.fdopen(fd, "w", encoding="utf-8") as out:
                out.write(body)
            return True
    return False


def owned(cfg: Config, rec: dict, n: int) -> bool:
    """Whether the job may give slot n back: its lock names the job's item, or the slot has no lock."""
    lock = holder(cfg, n)
    return lock is None or lock.get("item") == rec["item"]


def release(cfg: Config, rec: dict, n: int) -> bool:
    """Slot n's lock removed when it names the job's item, under the pool's claim lock; a lock a later job took stays, as
    does every lock while the claim lock cannot be had (it then frees once the job's record settles). Whether the slot was
    the job's and is given back."""
    with _guard(cfg) as guarded:
        if not guarded or not owned(cfg, rec, n):
            return False
        _lock(cfg, n).unlink(missing_ok=True)
        return True


def _key_output(cfg: Config, run: Callable) -> Optional[bytes]:
    words = cfg.warm_pool.key_command
    if not words:
        return b""
    main = main_root(cfg.repo, run).as_posix()
    try:
        out = run([w.replace("{main}", main) for w in words], cwd=str(cfg.repo), capture_output=True, timeout=KEY_TIMEOUT_S,
                  env=process_env(cfg), check=False)
    except (OSError, subprocess.SubprocessError):
        return None
    if out.returncode != 0 or not (out.stdout or b"").strip():
        return None
    return out.stdout


def keys(cfg: Config, start: str, run: Callable = subprocess.run) -> Optional[Dict[str, str]]:
    """Each build folder's key for a tree at `start`: a hash of the prepare command, the folder's name, each key file's contents at
    `start` and the key command's output; None when the key command fails or prints nothing, so no slot is used."""
    said = _key_output(cfg, run)
    if said is None:
        return None
    digest = hashlib.sha256(json.dumps(list(cfg.prepare.command) if cfg.prepare else []).encode("utf-8"))
    for name in cfg.warm_pool.key_files:
        out = run(["git", "-C", str(cfg.repo), "show", f"{start}:{name}"], capture_output=True, check=False)
        digest.update(name.encode("utf-8") + b"\0" + (out.stdout if out.returncode == 0 else ABSENT) + b"\0")
    digest.update(said)
    base = digest.hexdigest()
    return {d: hashlib.sha256(f"{base}\0{d}".encode("utf-8")).hexdigest()[:16] for d in cfg.warm_pool.build_dirs}


def _keys_path(cfg: Config, n: int) -> Path:
    return _dir(cfg) / f"{n}.keys.json"


def _same(one: str, other: Path) -> bool:
    return os.path.normcase(os.path.abspath(one)) == os.path.normcase(os.path.abspath(str(other)))


def _cache_places(folder: Path) -> Dict[str, str]:
    try:
        lines = (folder / CACHE).read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return {}
    out = {}
    for line in lines:
        name, _, value = line.partition("=")
        if name.split(":", 1)[0] in CACHE_KEYS:
            out[name.split(":", 1)[0]] = value.strip()
    return out


def stale(tree: Path, folder: Path, key: str, had: Optional[str]) -> str:
    """Why a build folder must go before a job uses it, or an empty string: its CMakeCache.txt names another source or build path,
    no key is recorded for it, or its recorded key is not this tree's."""
    if not folder.exists():
        return ""
    places = _cache_places(folder)
    for name, want in (("CMAKE_HOME_DIRECTORY", tree), ("CMAKE_CACHEFILE_DIR", folder)):
        if places.get(name) and not _same(places[name], want):
            return f"its {CACHE} is from {places[name]}"
    if not had:
        return "no key is recorded for it"
    return "" if had == key else "its key changed (the configure command, a key file or the key command's output)"


def _writable(func, path, _exc) -> None:
    os.chmod(path, stat.S_IWRITE)
    func(path)


def wipe(folder: Path) -> None:
    """The folder removed whole, read-only files included; an OSError when a file stays held."""
    if sys.version_info >= (3, 12):
        shutil.rmtree(folder, onexc=_writable)
    else:
        shutil.rmtree(folder, onerror=_writable)


def freshen(cfg: Config, n: int, found: Dict[str, str]) -> List[str]:
    """Each build folder of slot n whose key or cache does not match wiped, one line each saying why, and the keys recorded."""
    tree = slot_path(cfg, n)
    had = _read(_keys_path(cfg, n)) or {}
    said = []
    for name, key in found.items():
        folder = tree / name
        why = stale(tree, folder, key, had.get(name))
        if why:
            wipe(folder)
            said.append(f"wiped {folder}: {why}")
    target = _keys_path(cfg, n)
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_suffix(f".{os.getpid()}.tmp")
    tmp.write_text(json.dumps(found, indent=1, sort_keys=True), encoding="utf-8")
    replace_retry.replace(tmp, target)
    return said


def clean_args(cfg: Config) -> List[str]:
    """git clean's arguments for a slot: untracked and ignored files go, the build folders stay."""
    out = ["clean", "-ffdx"]
    for name in cfg.warm_pool.build_dirs:
        out += ["-e", f"/{name.strip('/')}/"]
    return out
