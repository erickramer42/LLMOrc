"""Fast-forwards the main checkout to origin/dev once that commit's push CI run passed; runs git, gh and `python -m tasks list`, and holds the worker pools' locks."""

import argparse
import contextlib
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Callable, ContextManager, List, Optional

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tasks import pool_budget, pr_service  # noqa: E402
from tasks.board import Board  # noqa: E402
from tasks.projects import projects_path  # noqa: E402

BRANCH = "dev"
WORKFLOW = "ci.yml"
BOARD_CODE = ("tasks/board.py", "tasks/board_split.py", "tasks/board_records.py",
              "tasks/board_files.py", "tasks/kinds.py", "tasks/projects.py",
              "tasks/quotes.py", "adjudication.py", "diff_reader.py")
RESTART_FILES = ("adjudication.py", "agent_client.py", "config.py", "debate.py", "diff_reader.py",
                 "mcp_server/__init__.py", "mcp_server/__main__.py", "mcp_server/board_code.py",
                 "mcp_server/guard.py", "mcp_server/health.py", "mcp_server/http_server.py",
                 "mcp_server/job_store.py", "mcp_server/jobs.py", "mcp_server/metrics.py",
                 "mcp_server/server.py", "mcp_server/task_tools.py", "mcp_server/tokens.py",
                 "mcp_server/tracing.py", "mcp_server/web.py", "profiles.py", "retrieval.py",
                 "reviewer_prompt.py", "scripts/token_burn.py", "tasks/__init__.py",
                 "tasks/cost_view.py", "tasks/pool_budget.py")
Run = Callable[[List[str], Optional[dict]], subprocess.CompletedProcess]
Hold = Callable[[], ContextManager[None]]


class Refused(Exception):
    """A pull this script will not make; the message says why."""


def _run(args: List[str], env: Optional[dict] = None) -> subprocess.CompletedProcess:
    return subprocess.run(args, cwd=ROOT, env=env, capture_output=True, text=True,
                          encoding="utf-8", errors="replace")


def _name(args: List[str]) -> str:
    return " ".join(["python", *args[1:4]] if args[0] == sys.executable else args[:3])


def _call(run: Run, args: List[str], env: Optional[dict] = None) -> subprocess.CompletedProcess:
    try:
        return run(args, env)
    except OSError as exc:
        raise Refused(f"{_name(args)} could not run: {exc}") from None


def _out(run: Run, args: List[str], env: Optional[dict] = None) -> str:
    done = _call(run, args, env)
    if done.returncode != 0:
        lines = (done.stderr or done.stdout or "").strip().splitlines()
        raise Refused(f"{_name(args)} failed: "
                      f"{lines[-1] if lines else f'exit {done.returncode}'}")
    return done.stdout.strip()


def _json(run: Run, args: List[str]):
    text = _out(run, args)
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        raise Refused(f"{_name(args)} printed no JSON") from None


def ci_run(run: Run, sha: str) -> int:
    """The id of the commit's latest push run of CI, refused unless it succeeded."""
    rows = _json(run, ["gh", "run", "list", "--commit", sha, "--branch", BRANCH,
                       "--event", "push", "--workflow", WORKFLOW,
                       "--json", "databaseId,status,conclusion,headSha", "--limit", "20"])
    rows = [r for r in rows if r.get("headSha") == sha]
    if not rows:
        raise Refused(f"no push CI run for {sha[:12]}")
    latest = max(rows, key=lambda r: r["databaseId"])
    if latest.get("status") != "completed" or latest.get("conclusion") != "success":
        state = latest.get("conclusion") or latest.get("status")
        raise Refused(f"CI run {latest['databaseId']} for {sha[:12]} is {state}")
    return latest["databaseId"]


def claimed(run: Run) -> List[str]:
    """Each claimed task as `id (worker)`."""
    out = _json(run, [sys.executable, "-m", "tasks", "list", "--state", "claimed",
                      "--limit", "100000"])
    try:
        return [f"{r['task_id']} ({r.get('worker', '?')})" for r in out["tasks"]]
    except (KeyError, TypeError):
        raise Refused("the board's claim list has no tasks field") from None


@contextlib.contextmanager
def hold_pools():
    """Holds the pass lock of every project with a pool in projects.json, so
    no pass starts on the old board code; Refused while a pass runs."""
    path = projects_path()
    try:
        projects = json.loads(path.read_text(encoding="utf-8"))["projects"] if path.is_file() else {}
        names = [n for n, entry in projects.items() if isinstance(entry, dict) and entry.get("pool")]
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        raise Refused(f"{path.name} could not be read for its worker pools: {exc}") from None
    folder = pool_budget.folder(Board())
    with contextlib.ExitStack() as stack:
        for name in names:
            try:
                stack.enter_context(pr_service.lock(folder / f"{name}.lock"))
            except pr_service.Busy:
                raise Refused(f"a worker-pool pass for {name} is running, and its claims answer "
                              "under the board code it started on: pull once it ends") from None
        yield


def _summary(head: str, target: str, run_id: int, changed: List[str],
             restart: List[str], board: List[str], held: List[str]) -> str:
    parts = [f"pulled {head[:12]}..{target[:12]} ({len(changed)} files, CI run {run_id} passed)",
             f"restart the MCP servers for {', '.join(restart)}" if restart
             else "no server restart"]
    if board:
        parts.append(f"board code changed ({', '.join(board)}): servers reload it")
    if held:
        then = [what for what, on in (
            ("each worker claims again to answer under the new board code", board),
            ("restart a server once its worker's claims end", restart)) if on]
        parts.append(f"claimed now: {', '.join(held)}: {' and '.join(then)}")
    return "; ".join(parts)


def pull(run: Run = _run, hold: Hold = hold_pools) -> str:
    """Pulls, or raises Refused; returns the summary line."""
    branch = _out(run, ["git", "symbolic-ref", "--short", "HEAD"])
    if branch != BRANCH:
        raise Refused(f"the checkout is on {branch}, not {BRANCH}")
    _out(run, ["git", "fetch", "origin", BRANCH])
    head = _out(run, ["git", "rev-parse", "HEAD"])
    target = _out(run, ["git", "rev-parse", f"origin/{BRANCH}"])
    if head == target:
        return f"up to date at {head[:12]}"
    ancestor = _call(run, ["git", "merge-base", "--is-ancestor", head, target])
    if ancestor.returncode == 1:
        raise Refused(f"origin/{BRANCH} {target[:12]} is not a fast-forward of {head[:12]}")
    if ancestor.returncode != 0:
        raise Refused(f"git merge-base failed: exit {ancestor.returncode}")
    run_id = ci_run(run, target)
    changed = _out(run, ["git", "diff", "--no-renames", "--name-only", head, target]).splitlines()
    restart = [p for p in changed if p in RESTART_FILES]
    board = [p for p in changed if p in BOARD_CODE]
    with hold() if board else contextlib.nullcontext():
        held = claimed(run) if restart or board else []
        _out(run, ["git", "merge", "--ff-only", target], dict(os.environ, LLMORC_MAIN_PULL="1"))
    return _summary(head, target, run_id, changed, restart, board, held)


def main(argv: Optional[List[str]] = None, run: Run = _run, hold: Hold = hold_pools) -> int:
    argparse.ArgumentParser(
        description=f"Fast-forward this checkout's {BRANCH} to origin/{BRANCH} once that "
                    "commit's push CI run passed; refuses a change to the board's code while "
                    "a worker-pool pass runs, and names the tasks claimed through the MCP "
                    "servers. Prints one line.").parse_args(argv)
    try:
        print(pull(run, hold), flush=True)
    except Refused as exc:
        print(f"refused: {exc}", flush=True)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
