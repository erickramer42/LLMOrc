"""Starts approve_at_green detached from a fresh worktree of origin/main: python scripts/aag_launch.py <pr> <head> <body-file> <session-inbox> [--project P]."""

import argparse
import os
import re
import subprocess
import sys
import tempfile
import time
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
HEAD = re.compile(r"^[0-9a-f]{40}$")
MAX_AGE_S = 86400


class LaunchError(Exception):
    """A launch step failed; the message names it."""


def user_token(name: str) -> str:
    """The user-level environment variable on Windows, where a scheduled task may not carry it; empty elsewhere."""
    if os.name != "nt":
        return ""
    import winreg
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment") as key:
            return str(winreg.QueryValueEx(key, name)[0])
    except OSError:
        return ""


def git(repo: Path, *args: str, run=subprocess.run) -> str:
    done = run(["git", "-C", str(repo), *args], capture_output=True, text=True, check=False)
    if done.returncode:
        raise LaunchError(f"git {' '.join(args[:2])} failed: {(done.stderr or done.stdout).strip()}")
    return (done.stdout or "").strip()


def sweep(trees: Path, repo: Path, now: float, run=subprocess.run) -> None:
    """Removes the launch worktrees older than a day."""
    for tree in trees.iterdir():
        if tree.is_dir() and now - tree.stat().st_mtime > MAX_AGE_S:
            run(["git", "-C", str(repo), "worktree", "remove", "--force", str(tree)], capture_output=True, check=False)


def launch(pr: int, head: str, body: Path, session: str, project: str | None, python: str, repo: Path = REPO,
           env: dict | None = None, run=subprocess.run, popen=subprocess.Popen, now: float | None = None,
           trees: Path | None = None) -> str:
    """Fetches origin main, adds a detached worktree at it and starts approve_at_green there with its output in the
    records folder; the line naming the pid and the output file."""
    if not HEAD.match(head):
        raise LaunchError("the head takes a full 40-character commit id")
    if not body.is_file():
        raise LaunchError(f"the body file {body} does not exist")
    env = dict(os.environ if env is None else env)
    env.setdefault("LLMORCH_RECORDS_DIR", str(repo / "mcp_records"))
    env.setdefault("LLMORCH_PROJECTS_FILE", str(repo / "projects.json"))
    if not env.get("LLMORC_GH_TOKEN"):
        env["LLMORC_GH_TOKEN"] = user_token("LLMORC_GH_TOKEN")
    git(repo, "fetch", "--quiet", "--no-tags", "origin", "main", run=run)
    main = git(repo, "rev-parse", "origin/main^{commit}", run=run)
    stamp_now = time.time() if now is None else now
    trees = trees or Path(tempfile.gettempdir()) / "llmorch-aag"
    trees.mkdir(parents=True, exist_ok=True)
    sweep(trees, repo, stamp_now, run)
    stamp = time.strftime("%Y%m%d-%H%M%S", time.localtime(stamp_now))
    tree = trees / f"pr{pr}-{head[:12]}-{stamp}"
    git(repo, "worktree", "add", "--quiet", "--detach", str(tree), main, run=run)
    out = Path(env["LLMORCH_RECORDS_DIR"]) / "approve_at_green"
    out.mkdir(parents=True, exist_ok=True)
    log = out / f"pr{pr}-{head[:12]}-{stamp}"
    argv = [python, "scripts/approve_at_green.py", str(pr), "--head", head, "--body-file", str(body.resolve()),
            "--session", session] + (["--project", project] if project else [])
    flags = {"creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0)} if os.name == "nt" else {"start_new_session": True}
    with open(f"{log}.out", "wb") as stdout, open(f"{log}.err", "wb") as stderr:
        proc = popen(argv, cwd=str(tree), env=env, stdin=subprocess.DEVNULL, stdout=stdout, stderr=stderr, **flags)
    return f"approve_at_green pid {proc.pid} at origin/main {main[:12]}; output {log}.out"


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("pr", type=int)
    p.add_argument("head")
    p.add_argument("body_file", type=Path)
    p.add_argument("session")
    p.add_argument("--project")
    p.add_argument("--python", default=sys.executable)
    ns = p.parse_args(argv)
    try:
        print(launch(ns.pr, ns.head, ns.body_file, ns.session, ns.project, ns.python))
    except LaunchError as exc:
        print(f"aag_launch: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
