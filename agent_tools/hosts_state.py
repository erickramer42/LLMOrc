"""A host's drain and down marks and the runs holding its places on this machine, read with no network call (ADR-0242 step 3)."""

import re
import subprocess
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Callable

from agent_tools import test_lock
from agent_tools.hosts import Host, places_dir

DOWN_S = 600
PLACE = re.compile(r"^host-([a-z][a-z0-9-]*)(?:\.(\d+))?\.lock$")
NOBODY = test_lock.Who(0, 0, "")
HEAD_S = 10


def alive(folder: Path, now: float) -> bool:
    """Whether the run that took the place still runs, judged as a waiter in the host's line judges it."""
    return test_lock.holder_alive(folder, NOBODY, now)


@dataclass(frozen=True)
class Run:
    """One run holding a place on a host: what the place was taken for (`havne parity 6d4ac2d`) and since when."""
    host: str
    what: str
    since: float | None

    def age(self, now: float) -> str:
        return "" if self.since is None else f" {max(0, int((now - self.since) // 60))} min"

    def line(self, now: float) -> str:
        """`on linux1: havne parity 6d4ac2d 12 min`, one of `dispatch status`."""
        return f"on {self.host}: {self.what or 'a run'}{self.age(now)}"


def _since(folder: Path) -> float | None:
    for path in (folder / "tree", folder):
        try:
            return path.stat().st_mtime
        except OSError:
            continue
    return None


def runs(folder: Path | None = None, now: float | None = None, live: Callable[[Path, float], bool] = alive,
         name: str = "") -> list[Run]:
    """The runs holding a place now, by host and place (only `name`'s when given); a place whose run is gone holds
    nothing."""
    folder = folder or places_dir()
    now = time.time() if now is None else now
    try:
        found = [(m.group(1), int(m.group(2) or 1), p) for p in folder.iterdir()
                 if (m := PLACE.match(p.name)) and p.is_dir() and (not name or m.group(1) == name)]
    except OSError:
        return []
    return [Run(host, test_lock.file_text(p / "cmd"), _since(p)) for host, _, p in sorted(found) if live(p, now)]


def drain_path(name: str, folder: Path | None = None) -> Path:
    return (folder or places_dir()) / f"drain-{name}"


def down_path(name: str, folder: Path | None = None) -> Path:
    return (folder or places_dir()) / f"down-{name}"


def drained(name: str, folder: Path | None = None) -> bool:
    return drain_path(name, folder).exists()


def down_since(name: str, folder: Path | None = None, now: float | None = None) -> float | None:
    """When the host was marked down after a run lost there, None when it is not, or the mark is DOWN_S old."""
    try:
        since = float(down_path(name, folder).read_text(encoding="utf-8").strip())
    except (OSError, ValueError):
        return None
    return since if (time.time() if now is None else now) - since < DOWN_S else None


def down_text(since: float) -> str:
    return f"down since {datetime.fromtimestamp(since).strftime('%H:%M')}"


def mark_down(name: str, folder: Path | None = None, now: float | None = None) -> None:
    """The host skipped with no probe for DOWN_S seconds."""
    try:
        down_path(name, folder).parent.mkdir(parents=True, exist_ok=True)
        down_path(name, folder).write_text(f"{time.time() if now is None else now:.0f}\n", encoding="utf-8")
    except OSError:
        pass


def drain(name: str, folder: Path | None = None, now: float | None = None) -> bool:
    """Writes the host's drain mark, so no new step goes there; False when it was drained already."""
    path = drain_path(name, folder)
    if path.exists():
        return False
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"{time.time() if now is None else now:.0f}\n", encoding="utf-8")
    return True


def resume(name: str, folder: Path | None = None) -> bool:
    """Removes the host's drain mark; False when it was not drained."""
    path = drain_path(name, folder)
    if not path.exists():
        return False
    path.unlink()
    return True


def state(host: Host, folder: Path | None = None, now: float | None = None) -> str:
    """`off`, `drained` or `down` for a host the placer skips now, else empty."""
    if not host.on:
        return "off"
    if drained(host.name, folder):
        return "drained"
    return "down" if down_since(host.name, folder, now) is not None else ""


def capacity(filed: list[Host], folder: Path | None = None, now: float | None = None,
             live: Callable[[Path, float], bool] = alive) -> str:
    """`hosts desk 2/3, linux1 1/1, laptop1 drained, jobs-wsl down` for hosts.json's hosts in file order; empty with
    none, so the capacity line of a machine with no hosts.json reads as before."""
    if not filed:
        return ""
    held = runs(folder, now, live)
    parts = [f"{h.name} {state(h, folder, now) or f'{sum(r.host == h.name for r in held)}/{h.max_jobs}'}" for h in filed]
    return "hosts " + ", ".join(parts)


def run_lines(project: str, folder: Path | None = None, now: float | None = None,
              live: Callable[[Path, float], bool] = alive) -> list[str]:
    """`dispatch status`'s line per run of the project placed on a host: `on linux1: havne parity 6d4ac2d 12 min`."""
    now = time.time() if now is None else now
    return [r.line(now) for r in runs(folder, now, live) if r.what.split(" ", 1)[0] == project]


def tree_head(top: str) -> str:
    """The short head of the tree a step runs from, for its place's label; empty when git cannot tell."""
    try:
        done = subprocess.run(["git", "-C", top, "rev-parse", "--short=7", "HEAD"], capture_output=True, text=True,
                              timeout=HEAD_S, check=False)
    except (OSError, subprocess.SubprocessError):
        return ""
    return done.stdout.strip() if done.returncode == 0 else ""
