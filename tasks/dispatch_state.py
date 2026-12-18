"""One JSON record per dispatcher job, written whole, and the lock that guards a start."""

import contextlib
import hashlib
import json
import os
import time
from datetime import datetime
from pathlib import Path
from typing import Callable, Iterator, List, Optional

from agent_tools import lane_status

STATES = ("running", "draft", "ready", "held", "armed", "merge-ready", "blocked", "stopped", "lost", "failed",
          "unverified", "merged", "closed")
LOCK_WAIT_S = 30.0
LOCK_STALE_S = 120.0


def alive_pid(pid: int) -> bool:
    return lane_status.alive(pid)


def stamp() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def jobs_dir(state_dir: Path) -> Path:
    return state_dir / "jobs"


def record_path(state_dir: Path, rec: dict) -> Path:
    return jobs_dir(state_dir) / f"{rec['item']}-{rec['round']}.json"


def new_record(item_id: str, kind: str, text: str, model: str, effort: str, safety: bool, area: Optional[str],
               rnd: int = 0) -> dict:
    return {"item": item_id, "kind": kind, "text": text, "hash": hashlib.sha256(text.encode("utf-8")).hexdigest()[:12],
            "model": model, "effort": effort, "safety": safety, "area": area, "round": rnd,
            "branch": f"dispatch/{item_id}", "worktree": None, "runner_pid": None, "client_pid": None,
            "started": stamp(), "ended": None, "state": "running", "tokens": 0, "cost": 0.0, "wall_min": 0.0,
            "pr": None, "head": None, "lane": None, "log": None, "reported": None, "note": None}


def write(state_dir: Path, rec: dict) -> None:
    """The record moved into place whole, through a temp file in the same folder."""
    path = record_path(state_dir, rec)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(f".{os.getpid()}.tmp")
    tmp.write_text(json.dumps(rec, indent=1, sort_keys=True), encoding="utf-8")
    os.replace(tmp, path)


def read_all(state_dir: Path) -> List[dict]:
    """Every job record, oldest start first; a file that does not parse is skipped."""
    out = []
    for path in sorted(jobs_dir(state_dir).glob("*.json")):
        with contextlib.suppress(OSError, ValueError):
            rec = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(rec, dict) and {"item", "round", "state"} <= set(rec):
                out.append(rec)
    return sorted(out, key=lambda r: (r.get("started") or "", r["round"]))


def latest(records: List[dict], item_id: str) -> Optional[dict]:
    found = [r for r in records if r["item"] == item_id]
    return max(found, key=lambda r: r["round"]) if found else None


def for_pr(records: List[dict], number: int) -> Optional[dict]:
    found = [r for r in records if r.get("pr") == number]
    return max(found, key=lambda r: r["round"]) if found else None


def live(rec: dict, alive: Callable[[int], bool] = alive_pid) -> bool:
    return rec["state"] == "running" and bool(rec.get("runner_pid")) and alive(rec["runner_pid"])


def reap_lost(state_dir: Path, records: List[dict], alive: Callable[[int], bool] = alive_pid) -> List[dict]:
    """Records that say running with a dead runner become lost (read once, through the OS); returns those."""
    lost = []
    for rec in records:
        if rec["state"] == "running" and rec.get("runner_pid") and not alive(rec["runner_pid"]):
            rec.update(state="lost", ended=stamp())
            write(state_dir, rec)
            lost.append(rec)
    return lost


@contextlib.contextmanager
def start_lock(state_dir: Path, wait_s: float = LOCK_WAIT_S, alive: Callable[[int], bool] = alive_pid) -> Iterator[None]:
    """The lock file held only for the write of a start; a lock whose owner is dead or old is taken over."""
    path = state_dir / "start.lock"
    path.parent.mkdir(parents=True, exist_ok=True)
    deadline = time.monotonic() + wait_s
    while True:
        try:
            fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            os.write(fd, str(os.getpid()).encode())
            os.close(fd)
            break
        except FileExistsError:
            if _stale(path, alive):
                with contextlib.suppress(OSError):
                    path.unlink()
                continue
            if time.monotonic() > deadline:
                raise TimeoutError(f"{path} is held: another start is running; run again in a minute") from None
            time.sleep(0.2)
    try:
        yield
    finally:
        with contextlib.suppress(OSError):
            path.unlink()


def _stale(path: Path, alive: Callable[[int], bool]) -> bool:
    try:
        pid = int(path.read_text(encoding="utf-8").strip() or 0)
        old = time.time() - path.stat().st_mtime > LOCK_STALE_S
    except (OSError, ValueError):
        return True
    return old or not alive(pid)
