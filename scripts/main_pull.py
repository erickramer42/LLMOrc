"""Fast-forwards the main checkout to the newest origin/dev commit whose push CI run passed; runs git, gh and `python -m tasks list`, holds the worker pools' locks, and tells a session through pr_notify."""

import argparse
import contextlib
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Callable, ContextManager, List, Optional, Tuple

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tasks import dispatch_config, dispatch_state, pool_budget, pr_notify, pr_service  # noqa: E402
from tasks.board import Board  # noqa: E402
from tasks.projects import projects_path  # noqa: E402

BRANCH = "dev"
WORKFLOW = "ci.yml"
RUN_TIMEOUT_S = 300
WATCH = ["gh", "run", "watch"]
BOARD_CODE = ("tasks/board.py", "tasks/board_split.py", "tasks/board_records.py",
              "tasks/board_files.py", "tasks/board_context.py", "tasks/board_moves.py",
              "tasks/kinds.py",
              "tasks/projects.py", "tasks/quotes.py", "llmorch/adjudication.py", "llmorch/diff_reader.py")
RESTART_FILES = ("llmorch/__init__.py", "llmorch/adjudication.py", "llmorch/anchor.py", "llmorch/agent_client.py", "agent_tools/__init__.py",
                 "agent_tools/where.py", "llmorch/blocker_gates.py", "llmorch/config.py", "llmorch/data_fence.py", "llmorch/debate.py", "llmorch/decisions.py", "llmorch/diff_reader.py",
                 "llmorch/gpu_guard.py", "llmorch/hosted_check.py", "llmorch/index_symbols.py",
                 "mcp_server/__init__.py", "mcp_server/__main__.py", "mcp_server/board_code.py",
                 "mcp_server/guard.py", "mcp_server/health.py", "mcp_server/http_server.py",
                 "mcp_server/job_store.py", "mcp_server/jobs.py", "mcp_server/metrics.py",
                 "mcp_server/server.py", "mcp_server/task_tools.py", "mcp_server/tokens.py",
                 "mcp_server/tracing.py", "mcp_server/web.py", "llmorch/pack_arith.py", "llmorch/pack_facts.py", "llmorch/pack_flow.py",
                 "llmorch/pack_guards.py", "llmorch/profiles.py", "llmorch/retrieval.py", "llmorch/reviewer_prompt.py",
                 "scripts/token_burn.py", "llmorch/step_journal.py", "tasks/__init__.py", "tasks/board_worktrees.py",
                 "tasks/cost_view.py", "tasks/lane_docs.py", "tasks/pool_budget.py", "tasks/pool_live.py", "tasks/projects_ask.py", "tasks/projects_coordination.py", "tasks/route_rules.py", "tasks/router.py",
                 "tasks/skills_config.py", "tasks/stop_writes.py", "tasks/sweeps_rule.py",
                 "llmorch/local_reader.py", "llmorch/thread_roles.py", "llmorch/transcript_text.py",
                 "llmorch/ui_copy_prompt.py", "llmorch/diff_input.py", "tasks/profile_pin.py", "llmorch/job_guard.py")
Run = Callable[[List[str], Optional[dict]], subprocess.CompletedProcess]
Hold = Callable[[], ContextManager[None]]
Runners = Callable[[], List[str]]


class Refused(Exception):
    """A pull this script will not make; the message says why."""


def _run(args: List[str], env: Optional[dict] = None) -> subprocess.CompletedProcess:
    return subprocess.run(args, cwd=ROOT, env=env, capture_output=True, text=True,
                          encoding="utf-8", errors="replace",
                          timeout=None if args[:3] == WATCH else RUN_TIMEOUT_S)


def _name(args: List[str]) -> str:
    return " ".join(["python", *args[1:4]] if args[0] == sys.executable else args[:3])


def _call(run: Run, args: List[str], env: Optional[dict] = None) -> subprocess.CompletedProcess:
    try:
        return run(args, env)
    except OSError as exc:
        raise Refused(f"{_name(args)} could not run: {exc}") from None
    except subprocess.TimeoutExpired:
        raise Refused(f"{_name(args)} gave no answer in {RUN_TIMEOUT_S} s: check the network and gh auth "
                      "(gh auth status), then run it again") from None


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


def newest_run(run: Run, sha: str) -> Optional[dict]:
    """The commit's latest push run of CI on the branch, or None."""
    rows = _json(run, ["gh", "run", "list", "--commit", sha, "--branch", BRANCH,
                       "--event", "push", "--workflow", WORKFLOW,
                       "--json", "databaseId,status,conclusion,headSha", "--limit", "20"])
    rows = [r for r in rows if r.get("headSha") == sha]
    return max(rows, key=lambda r: r["databaseId"]) if rows else None


def ci_run(run: Run, sha: str) -> int:
    """The id of the commit's latest push run of CI, refused unless it succeeded."""
    latest = newest_run(run, sha)
    if latest is None:
        raise Refused(f"no push CI run for {sha[:12]}")
    if latest.get("status") != "completed" or latest.get("conclusion") != "success":
        state = latest.get("conclusion") or latest.get("status")
        raise Refused(f"CI run {latest['databaseId']} for {sha[:12]} is {state}")
    return latest["databaseId"]


def tested_code(run: Run, run_id: int) -> bool:
    """Whether the run's core job ran, so the run tested the tree and not only the docs."""
    view = _json(run, ["gh", "run", "view", str(run_id), "--json", "jobs"])
    jobs = view.get("jobs") if isinstance(view, dict) else None
    return any(str(j.get("name", "")).startswith("core") and j.get("conclusion") not in ("skipped", None, "")
               for j in jobs or [] if isinstance(j, dict))


def newest_green(run: Run, head: str, target: str) -> Tuple[str, int]:
    """The newest commit in head..target whose push run of CI passed, with that run's id.
    The walk starts at the oldest commit. A commit with no run, an unfinished run, a
    canceled run or a red run stays open until a later green run that tested the code
    (its core job ran) clears it, since that run tested the tree holding it. A green run
    that skipped the code jobs is chosen only with nothing open before it.
    Refused when no commit qualifies, naming the red run or the target's state."""
    shas = _out(run, ["git", "rev-list", "--reverse", "--topo-order", f"{head}..{target}"]).split()
    best, opened, red = None, [], None
    for sha in shas:
        latest = newest_run(run, sha)
        if latest is None:
            opened.append(f"no push CI run for {sha[:12]}")
        elif latest.get("status") != "completed":
            opened.append(f"CI run {latest['databaseId']} for {sha[:12]} is {latest.get('status')}")
        elif latest.get("conclusion") == "cancelled":
            opened.append(f"CI run {latest['databaseId']} for {sha[:12]} is cancelled")
        elif latest.get("conclusion") != "success":
            red = f"CI run {latest['databaseId']} for {sha[:12]} is {latest.get('conclusion')}"
            opened.append(red)
        elif not opened:
            best = (sha, latest["databaseId"])
        elif tested_code(run, latest["databaseId"]):
            best, opened, red = (sha, latest["databaseId"]), [], None
    if best is None:
        if not opened:
            ci_run(run, target)
        raise Refused(red or (opened[-1] if opened else f"no passed push CI run in {head[:12]}..{target[:12]}"))
    return best


def origin_state(run: Run, origin: str) -> str:
    """What stands between the newest commit and a pull to it."""
    latest = newest_run(run, origin)
    if latest is None:
        return "has no push CI run"
    if latest.get("status") != "completed":
        return f"has CI run {latest['databaseId']} {latest.get('status')}"
    if latest.get("conclusion") == "success":
        return f"has CI run {latest['databaseId']} passed, but an earlier commit's code is untested or red"
    return f"has CI run {latest['databaseId']} {latest.get('conclusion')}"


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


def live_runners() -> List[str]:
    """Each live dispatch job of every project with a dispatch block that runs from this checkout and not from a pinned
    snapshot (a runner started before snapshots, ADR-0143), as `item of project (runner pid N)`."""
    path = projects_path()
    try:
        projects = json.loads(path.read_text(encoding="utf-8"))["projects"] if path.is_file() else {}
        names = [n for n, entry in projects.items() if isinstance(entry, dict) and "dispatch" in entry]
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        raise Refused(f"{path.name} could not be read for its dispatch runners: {exc}") from None
    found = []
    for name in names:
        try:
            records = dispatch_state.read_all(dispatch_config.load(name, path).state_dir)
        except (dispatch_config.DispatchError, OSError) as exc:
            raise Refused(f"the dispatch records of {name} could not be read: {exc}") from None
        found += [f"{r['item']} of {name} (runner pid {r['runner_pid']})" for r in records
                  if not r.get("runtime") and dispatch_state.live(r)]
    return found


def _summary(head: str, target: str, run_id: int, changed: List[str],
             restart: List[str], board: List[str], held: List[str], origin: str = "", state: str = "") -> str:
    parts = [f"pulled {head[:12]}..{target[:12]} ({len(changed)} files, CI run {run_id} passed)",
             f"restart the MCP servers for {', '.join(restart)}" if restart
             else "no server restart"]
    if origin and origin != target:
        parts.append(f"origin/{BRANCH} is at {origin[:12]}, which {state}")
    if board:
        parts.append(f"board code changed ({', '.join(board)}): servers reload it")
    if held:
        then = [what for what, on in (
            ("each worker claims again to answer under the new board code", board),
            ("restart a server once its worker's claims end", restart)) if on]
        parts.append(f"claimed now: {', '.join(held)}: {' and '.join(then)}")
    return "; ".join(parts)


def pull(run: Run = _run, hold: Hold = hold_pools, idle: bool = False, runners: Optional[Runners] = None) -> str:
    """Pulls, or raises Refused; returns the summary line. The target is the
    newest commit up to origin/dev whose push CI run passed, with no earlier
    commit left red, canceled or untested (newest_green). A dispatch job
    runs from its own pinned snapshot, so a running one does not refuse it;
    one that runs from this checkout does, since the files under it change
    on the merge. With idle, any claimed task refuses it too."""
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
    origin = target
    target, run_id = newest_green(run, head, origin)
    changed = _out(run, ["git", "diff", "--no-renames", "--name-only", head, target]).splitlines()
    restart = [p for p in changed if p in RESTART_FILES]
    board = [p for p in changed if p in BOARD_CODE]
    running = (runners or live_runners)()
    if running:
        raise Refused(f"dispatch job {', '.join(running)} runs from this checkout, not a pinned snapshot, and its "
                      "runner and client read this checkout's files: pull once it ends")
    with hold() if board else contextlib.nullcontext():
        held = claimed(run) if idle or restart or board else []
        if idle and held:
            raise Refused(f"claims in flight: {', '.join(held)}")
        _out(run, ["git", "merge", "--ff-only", target], dict(os.environ, LLMORC_MAIN_PULL="1"))
    state = origin_state(run, origin) if origin != target else ""
    return _summary(head, target, run_id, changed, restart, board, held, origin, state)


def when_green(run: Run = _run, hold: Hold = hold_pools, runners: Optional[Runners] = None) -> str:
    """Waits once on origin/dev's newest push run of CI, then pulls when it
    passed and no task is claimed or dispatch job runs from this checkout; returns a line led by pulled, red or deferred."""
    if os.environ.get("LLMORC_MAIN_PULL") != "1":
        return "deferred: LLMORC_MAIN_PULL=1 is not set, so this run may not move the checkout"
    try:
        _out(run, ["git", "fetch", "origin", BRANCH])
        target = _out(run, ["git", "rev-parse", f"origin/{BRANCH}"])
        latest = newest_run(run, target)
        if latest is None:
            return f"deferred: no push CI run for {target[:12]} yet"
        if latest.get("status") != "completed":
            _call(run, ["gh", "run", "watch", str(latest["databaseId"]), "--interval", "30"])
            latest = newest_run(run, target)
        if latest is None or latest.get("status") != "completed":
            state = latest.get("status") if latest else "gone"
            return f"deferred: CI for {target[:12]} is {state} after the wait"
        if latest.get("conclusion") != "success":
            return (f"red: CI run {latest['databaseId']} for {target[:12]} "
                    f"concluded {latest.get('conclusion')}")
        return f"pulled: {pull(run, hold, idle=True, runners=runners)}"
    except Refused as exc:
        return f"deferred: {exc}"


def tell(inbox: Path, text: str) -> str:
    """Sends the text to the inbox file's session; returns why not, or ""."""
    box, why = pr_notify.read_inbox(inbox)
    if box is None:
        return why
    try:
        pr_notify.send(box["socket"], pr_notify.texts(box["token"], [f"main_pull: {text}"]))
    except OSError as exc:
        return f"pipe {box['socket']} closed ({type(exc).__name__})"
    return ""


def main(argv: Optional[List[str]] = None, run: Run = _run, hold: Hold = hold_pools,
         send: Callable[[Path, str], str] = tell, runners: Optional[Runners] = None) -> int:
    parser = argparse.ArgumentParser(
        description=f"Fast-forward this checkout's {BRANCH} to the newest origin/{BRANCH} "
                    "commit whose push CI run passed, with no earlier commit left red, canceled or untested; refuses while a dispatch job runs from this checkout "
                    "rather than its pinned snapshot, "
                    "refuses a change to the board's code while a worker-pool pass runs, and names "
                    "the tasks claimed through the MCP servers. Prints one line.")
    parser.add_argument("--when-green", action="store_true",
                        help="wait once on the newest CI run, pull only when it passed and no "
                             "task is claimed, and send the line to --session (ADR-0043)")
    parser.add_argument("--session", type=Path, metavar="INBOX_FILE",
                        help="the session's inbox file, as pr-notify-inbox --to saved it")
    args = parser.parse_args(argv)
    if args.when_green != (args.session is not None):
        parser.error("--when-green and --session go together")
    if args.when_green:
        line = when_green(run, hold, runners)
        print(line, flush=True)
        why = send(args.session, line)
        if why:
            print(f"not sent: {why}", flush=True)
        return 0 if line.startswith("pulled") and not why else 1
    try:
        print(pull(run, hold, runners=runners), flush=True)
    except Refused as exc:
        print(f"refused: {exc}", flush=True)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
