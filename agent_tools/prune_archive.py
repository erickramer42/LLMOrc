"""What prune saves before it removes a dirty worktree or an old branch with no pull request: a tar of its changes, a refs/archive ref (ADR-0104)."""

import io
import tarfile
import time
from pathlib import Path

from agent_tools import lane_config

REF_PREFIX = "refs/archive/"
BRANCH_DAYS = 14
ACTIVE_HOURS = 6.0


class ArchiveError(Exception):
    """The changes or the ref could not be saved, so the worktree or branch stays."""


def settings(proj) -> tuple[Path | None, float, float]:
    """The archive folder and the branch age in days and the active window in hours from lanes.json prune; a relative folder is read from the profile folder, none when unset."""
    section = lane_config.prune(proj)
    raw = section.get("archive_dir")
    folder = None
    if raw:
        folder = Path(raw).expanduser()
        base = getattr(proj, "live_profile", None) or proj.profile
        if not folder.is_absolute() and base is not None:
            folder = base / folder
    return folder, float(section.get("branch_days", BRANCH_DAYS)), float(section.get("active_hours", ACTIVE_HOURS))


def idle_hours(run, path: str, now: float) -> float | None:
    """Hours since the newest change among the tree's index, HEAD and each path git status lists; None when nothing can be read."""
    try:
        marks = [Path(path, _out(run, path, ["rev-parse", "--git-path", name]).decode("utf-8").strip()) for name in ("index", "HEAD")]
        for row in _out(run, path, ["status", "--porcelain", "--untracked-files=all"]).decode("utf-8", "replace").splitlines():
            marks.append(Path(path, row[3:].split(" -> ")[-1].strip('"')))
    except (ArchiveError, OSError):
        return None
    times = []
    for mark in marks:
        try:
            times.append(mark.stat().st_mtime)
        except OSError:
            continue
    return (now - max(times)) / 3600 if times else None


def _safe(label: str) -> str:
    return "".join(c if c.isalnum() or c in "._-" else "-" for c in label)


def ref_for(label: str, tip: str, exists, day: str) -> str:
    """refs/archive/<label>, or that name with the day when a ref of it already holds another commit; exists(ref) gives its commit or an empty string."""
    ref = f"{REF_PREFIX}{label}"
    held = exists(ref)
    return ref if not held or held == tip else f"{ref}-{day}"


def _out(run, path: str, args: list[str]) -> bytes:
    done = run(["git", "--no-optional-locks", "-C", path, *args], capture_output=True, check=False)
    if done.returncode != 0:
        raise ArchiveError(f"git {args[0]} failed: {(done.stderr or b'').decode('utf-8', 'replace').strip()[:200]}")
    return done.stdout or b""


def save_changes(run, folder: Path, label: str, path: str) -> Path:
    """Writes git diff HEAD (binary) and each untracked file of the tree at path into a tar.gz under folder; the file when it is whole."""
    stamp = time.strftime("%Y%m%d-%H%M%S")
    target = folder / f"{_safe(label)}-{stamp}.tar.gz"
    try:
        diff = _out(run, path, ["diff", "HEAD", "--binary"])
        names = [n for n in _out(run, path, ["ls-files", "--others", "--exclude-standard", "-z"]).split(b"\0") if n]
        folder.mkdir(parents=True, exist_ok=True)
        with tarfile.open(target, "w:gz") as bundle:
            info = tarfile.TarInfo("changes.diff")
            info.size = len(diff)
            info.mtime = time.time()
            bundle.addfile(info, io.BytesIO(diff))
            for raw in names:
                name = raw.decode("utf-8", "surrogateescape")
                bundle.add(Path(path) / name, arcname=f"untracked/{name}", recursive=False)
        with tarfile.open(target) as check:
            if len(check.getnames()) != 1 + len(names):
                raise ArchiveError(f"{target} lacks a file it should hold")
    except (OSError, tarfile.TarError, ArchiveError) as exc:
        try:
            target.unlink(missing_ok=True)
        except OSError:
            pass
        raise ArchiveError(str(exc) if isinstance(exc, ArchiveError) else f"cannot save the changes to {folder}: {exc}") from None
    return target
