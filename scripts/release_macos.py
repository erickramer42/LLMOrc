"""The core-macos result the nightly release arm reads for dev's head (ADR-0190), standard library only: the newest one on a dev commit carries to the head when scripts/ci_changes.sh flags no portability path between them, else a macOS run on dev is asked for."""

import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Callable, List, Optional, Sequence, Tuple

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from tasks import github_host, stop_writes  # noqa: E402

RULE = ROOT / "scripts" / "ci_changes.sh"
DEPTH = 30
GH_TIMEOUT_S = 120
PENDING = frozenset({"queued", "in_progress", "pending", "waiting", "requested"})

Run = Callable[[List[str]], subprocess.CompletedProcess]


class Unknown(Exception):
    """A read failed, so the macOS result is unknown."""


def _gh(args: List[str]) -> subprocess.CompletedProcess:
    return subprocess.run(["gh", *args], capture_output=True, text=True, timeout=GH_TIMEOUT_S,
                          **github_host.server_gh_kwargs())


def _git(cwd: str, *args: str) -> str:
    out = subprocess.run(["git", "-C", cwd, *args], capture_output=True, text=True)
    if out.returncode != 0:
        raise Unknown(f"git {' '.join(args)} failed: {out.stderr.strip()[:300]}")
    return out.stdout


def macos_runs(run: Run, repo: str, sha: str) -> List[dict]:
    """The commit's core-macos check runs that were not skipped, newest first."""
    out = run(["api", "-X", "GET", f"repos/{repo}/commits/{sha}/check-runs?per_page=100"])
    if out.returncode != 0:
        raise Unknown(f"check runs of {sha[:12]}: {(out.stderr or '').strip()[:300]}")
    try:
        data = json.loads(out.stdout or "{}")
        runs = [r for r in data.get("check_runs") or [] if isinstance(r, dict)]
    except (ValueError, AttributeError) as exc:
        raise Unknown(f"check runs of {sha[:12]}: {exc}") from exc
    if int(data.get("total_count") or 0) > len(runs):
        raise Unknown(f"{sha[:12]} has more check runs than one page holds")
    mine = [r for r in runs if str(r.get("name") or "").endswith("core-macos") and r.get("conclusion") != "skipped"]
    return sorted(mine, key=lambda r: (str(r.get("started_at") or ""), int(r.get("id") or 0)), reverse=True)


def portability_changed(cwd: str, base: str, tip: str) -> bool:
    """True when scripts/ci_changes.sh flags a portability path from base to tip."""
    with tempfile.TemporaryDirectory() as tmp:
        flags = Path(tmp, "flags")
        env = {k: v for k, v in os.environ.items() if k not in ("EVENT", "REF")}
        env.update(BASE=base, TIP=tip, GITHUB_OUTPUT=str(flags))
        out = subprocess.run(["sh", str(RULE)], cwd=cwd, env=env, capture_output=True, text=True)
        text = flags.read_text(encoding="utf-8") if flags.exists() else ""
    values = [line.split("=", 1)[1].strip() for line in text.splitlines() if line.startswith("portability=")]
    if out.returncode != 0 or not values:
        raise Unknown(f"ci_changes.sh from {base[:12]} to {tip[:12]} gave no flag: {out.stderr.strip()[:300]}")
    return values[-1] != "false"


def dispatch(run: Run, repo: str, why: str) -> str:
    """Asks GitHub to run macos.yml on dev, unless the stop switch is on; says what it did after why."""
    try:
        stop_writes.check("release-pr macOS run", repo=repo)
    except stop_writes.WritesStopped as exc:
        return f"{why}; no macOS run asked for: {exc}"
    out = run(["workflow", "run", "macos.yml", "--repo", repo, "--ref", "dev"])
    if out.returncode != 0:
        return f"{why}; gh workflow run macos.yml --ref dev failed: {(out.stderr or '').strip()[:300]}"
    return f"{why}: macOS asked to run on dev, the next run arms"


def decide(repo: str, head: str, cwd: str = ".", run: Run = _gh, depth: int = DEPTH) -> Tuple[bool, str]:
    """Whether the arm may go on, and why, from the newest dev commit at or below head with a core-macos result."""
    commits = _git(cwd, "rev-list", f"--max-count={depth}", head).split()
    if not commits:
        raise Unknown(f"git rev-list {head} listed no commit")
    head = commits[0]
    for sha in commits:
        found = macos_runs(run, repo, sha)
        if not found:
            continue
        newest = found[0]
        state = str(newest.get("conclusion") if newest.get("status") == "completed" else newest.get("status"))
        at = "dev's head" if sha == head else sha[:12]
        if sha != head and portability_changed(cwd, sha, head):
            return False, dispatch(run, repo, f"core-macos is {state} at {at}, and a portability path changed since")
        if state == "success":
            carried = "" if sha == head else f", and no portability path changed up to {head[:12]}"
            return True, f"core-macos passed at {at}{carried}"
        if state == "cancelled":
            return False, dispatch(run, repo, f"core-macos was canceled at {at}")
        if state in PENDING:
            return False, f"core-macos is {state} at {at}: the next run arms"
        return False, f"core-macos is {state} at {at}: fix it or rerun it, then run this again"
    return False, dispatch(run, repo, f"no core-macos result on the last {len(commits)} dev commits")


def main(argv: Optional[Sequence[str]] = None, run: Run = _gh, cwd: str = ".") -> int:
    """Prints one line; 0 when the arm may go on (core-macos passed at dev's head or carries to it), else 1: macOS
    red, running, canceled, unknown, or a run asked for."""
    args = list(sys.argv[1:] if argv is None else argv)
    if len(args) != 2:
        print("usage: python scripts/release_macos.py <owner/repo> <dev head sha>")
        return 2
    try:
        ok, line = decide(args[0], args[1], cwd, run)
    except (Unknown, OSError, subprocess.SubprocessError) as exc:
        ok, line = False, f"core-macos is unknown: {exc}"
    print(line)
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
