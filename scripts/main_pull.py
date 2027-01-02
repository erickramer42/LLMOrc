"""Fast-forwards the main checkout to the newest origin/dev commit whose push CI run passed, or moves it back to an earlier commit of its pull log and holds later pulls; runs git, gh and `python -m tasks list`, holds the worker pools' locks, and tells a session through pr_notify."""

import argparse
import contextlib
import functools
import json
import os
import subprocess
import sys
from datetime import datetime
from pathlib import Path
from typing import Callable, ContextManager, List, Optional, Tuple

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from agent_tools import review  # noqa: E402
from tasks import dispatch_config, dispatch_state, github_host, pool_budget, pr_notify, pr_service  # noqa: E402
from tasks.board import Board, records_dir  # noqa: E402
from tasks.projects import projects_path  # noqa: E402

BRANCH = "dev"
WORKFLOW = "ci.yml"
RUN_TIMEOUT_S = 300
WATCH = ["gh", "run", "watch"]
BOARD_CODE = ("tasks/board.py", "tasks/board_split.py", "tasks/board_records.py",
              "tasks/board_files.py", "tasks/board_context.py", "tasks/board_moves.py",
              "tasks/kinds.py",
              "tasks/projects.py", "tasks/quotes.py", "tasks/routes.py", "llmorch/adjudication.py", "llmorch/diff_reader.py")
RESTART_FILES = ("llmorch/__init__.py", "llmorch/adjudication.py", "llmorch/anchor.py", "llmorch/agent_client.py", "agent_tools/__init__.py",
                 "agent_tools/where.py", "llmorch/blocker_gates.py", "llmorch/config.py", "llmorch/data_fence.py", "llmorch/debate.py", "llmorch/decisions.py", "llmorch/diff_reader.py",
                 "llmorch/gpu_guard.py", "llmorch/hosted_check.py", "llmorch/index_symbols.py",
                 "mcp_server/__init__.py", "mcp_server/__main__.py", "mcp_server/board_code.py",
                 "mcp_server/guard.py", "mcp_server/health.py", "mcp_server/http_server.py",
                 "mcp_server/job_store.py", "mcp_server/jobs.py", "mcp_server/metrics.py",
                 "mcp_server/server.py", "mcp_server/task_tools.py", "mcp_server/tokens.py",
                 "mcp_server/tracing.py", "mcp_server/web.py", "llmorch/pack_arith.py", "llmorch/pack_facts.py", "llmorch/pack_flow.py",
                 "llmorch/pack_guards.py", "llmorch/profiles.py", "llmorch/retrieval.py", "llmorch/reviewer_prompt.py",
                 "scripts/token_burn.py", "llmorch/step_journal.py", "tasks/__init__.py", "tasks/board_numbers.py", "tasks/board_worktrees.py",
                 "tasks/code_host.py", "tasks/coord_restart_config.py", "tasks/cost_view.py", "tasks/dispatch_ledger.py", "tasks/github_host.py", "tasks/lane_docs.py", "tasks/pool_budget.py", "tasks/pool_live.py", "tasks/projects_ask.py", "tasks/projects_coordination.py", "tasks/projects_local.py", "tasks/route_rules.py", "tasks/router.py", "tasks/routes.py",
                 "tasks/skills_config.py", "tasks/stop_writes.py", "tasks/sweeps_rule.py",
                 "llmorch/local_reader.py", "llmorch/thread_roles.py", "llmorch/transcript_text.py",
                 "llmorch/ui_copy_prompt.py", "llmorch/ui_copy_read.py", "llmorch/diff_input.py", "tasks/profile_pin.py", "llmorch/job_guard.py")
Run = Callable[[List[str], Optional[dict]], subprocess.CompletedProcess]
Hold = Callable[[], ContextManager[None]]
Runners = Callable[[], List[str]]


class Refused(Exception):
    """A pull this script will not make; the message says why."""


@functools.lru_cache(maxsize=None)
def _host(root: str) -> str:
    """The github_host of the project whose repository holds root; the default host when none does."""
    return review.checkout_host(root)


def _run(args: List[str], env: Optional[dict] = None, cwd: Path = ROOT) -> subprocess.CompletedProcess:
    """git, gh and python in cwd; a gh call with no environment of its own gets the host of the project the checkout
    belongs to (the default host: gh's own environment, as before), so run, watch and view read that server."""
    if env is None and args[:1] == ["gh"]:
        env = github_host.gh_env(_host(str(cwd)))
    return subprocess.run(args, cwd=cwd, env=env, capture_output=True, text=True,
                          encoding="utf-8", errors="replace",
                          timeout=None if args[:3] == WATCH else RUN_TIMEOUT_S)


def at(root: Path) -> Run:
    """The runner of _run in another checkout (a fixture repository in the tests)."""
    return lambda args, env=None: _run(args, env, root)


def log_path() -> Path:
    """The pull log: one JSON line per move of the checkout, `pull` or `back`, naming the head it came from."""
    return records_dir() / "main_pull" / "pulls.jsonl"


def hold_path() -> Path:
    """The hold a move back writes, naming the commits and the checkout (root): pulls refuse while it is there, the land
    command's pull of that checkout too, until a person runs --clear-hold."""
    return records_dir() / "main_pull" / "hold.json"


def _stamp() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def log_move(kind: str, head: str, target: str, run_id: Optional[int] = None) -> str:
    """Appends the move to the pull log; returns why it could not, or ""."""
    path = log_path()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as out:
            out.write(json.dumps({"at": _stamp(), "kind": kind, "from": head, "to": target, "run": run_id}) + "\n")
    except OSError as exc:
        return f"the pull log {path} could not be written ({exc})"
    return ""


def pull_log() -> List[dict]:
    """The pull log's lines, oldest first; a line that does not parse is skipped."""
    try:
        text = log_path().read_text(encoding="utf-8")
    except FileNotFoundError:
        return []
    except OSError as exc:
        raise Refused(f"the pull log {log_path()} could not be read: {exc}") from None
    rows = []
    for line in text.splitlines():
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if isinstance(row, dict):
            rows.append(row)
    return rows


def held() -> Optional[dict]:
    """The hold a move back left, or None. One that cannot be read holds too (fail closed)."""
    path = hold_path()
    try:
        row = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except (OSError, ValueError) as exc:
        return {"why": f"{path} cannot be read ({type(exc).__name__})"}
    return row if isinstance(row, dict) else {"why": f"{path} is not a hold"}


def _went(row: dict) -> str:
    if row.get("to"):
        return f"the checkout went back to {str(row['to'])[:12]} from {str(row.get('from', ''))[:12]} at {row.get('at')}"
    return str(row.get("why") or "a hold is set")


def hold_line(row: dict) -> str:
    return (f"pulls are held: {_went(row)}; once origin/{BRANCH} is fixed, a person runs "
            "python scripts/main_pull.py --clear-hold")


def clear_hold() -> str:
    """Removes the hold; returns the line saying what it held."""
    row = held()
    if row is None:
        return "no hold: pulls run"
    try:
        hold_path().unlink()
    except OSError as exc:
        raise Refused(f"the hold {hold_path()} could not be removed: {exc}") from None
    return f"hold cleared ({_went(row)}): pulls run again"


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
    on the merge. With idle, any claimed task refuses it too. A hold that a
    move back left (back) refuses it until a person clears it. Each pull
    is logged with the head it came from."""
    hold_row = held()
    if hold_row is not None:
        raise Refused(hold_line(hold_row))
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
    restart, board = _servers(changed)
    running = (runners or live_runners)()
    if running:
        raise Refused(f"dispatch job {', '.join(running)} runs from this checkout, not a pinned snapshot, and its "
                      "runner and client read this checkout's files: pull once it ends")
    with hold() if board else contextlib.nullcontext():
        claims = claimed(run) if idle or restart or board else []
        if idle and claims:
            raise Refused(f"claims in flight: {', '.join(claims)}")
        _out(run, ["git", "merge", "--ff-only", target], dict(os.environ, LLMORC_MAIN_PULL="1"))
    unlogged = log_move("pull", head, target, run_id)
    state = origin_state(run, origin) if origin != target else ""
    line = _summary(head, target, run_id, changed, restart, board, claims, origin, state)
    return f"{line}; {unlogged}, so --to cannot go back from it" if unlogged else line


def _servers(changed: List[str]) -> Tuple[List[str], List[str]]:
    return [p for p in changed if p in RESTART_FILES], [p for p in changed if p in BOARD_CODE]


def _undo_hold(path: Path, earlier: Optional[bytes]) -> str:
    """Puts back the hold a failed move found (None: there was none); returns the line saying which hold is left."""
    try:
        if earlier is None:
            path.unlink(missing_ok=True)
            return "nothing moved and no hold is set"
        path.write_bytes(earlier)
    except OSError as exc:
        return f"nothing moved, and the hold {path} could not be put back ({exc}): check it before a pull"
    return "nothing moved and the earlier hold stays"


def back(run: Run = _run, to: str = "", apply: bool = False, hold: Hold = hold_pools,
         runners: Optional[Runners] = None) -> str:
    """Moves the checkout back to an earlier commit it was at (a `from` or `to` of its pull log), or with apply False says
    what that would do; raises Refused. The checks and locks of pull apply: the checkout on dev, no dispatch job running
    from it, the pool locks on a board-code change, the claims named. It refuses when a tracked file with uncommitted
    changes differs between the two commits (git reset --keep refuses that too, so nothing is lost), names the servers to
    restart, logs the move and writes the hold that keeps later pulls back until a person runs --clear-hold."""
    branch = _out(run, ["git", "symbolic-ref", "--short", "HEAD"])
    if branch != BRANCH:
        raise Refused(f"the checkout is on {branch}, not {BRANCH}")
    head = _out(run, ["git", "rev-parse", "HEAD"])
    done = _call(run, ["git", "rev-parse", "-q", "--verify", f"{to}^{{commit}}"])
    target = done.stdout.strip()
    if done.returncode != 0 or not target:
        raise Refused(f"no commit {to} in this checkout")
    if target == head:
        raise Refused(f"the checkout is at {head[:12]} already")
    log = pull_log()
    if target not in {row.get(key) for row in log for key in ("from", "to")}:
        seen = list(dict.fromkeys(str(row.get("from", ""))[:12] for row in reversed(log)))[:5]
        raise Refused(f"{target[:12]} is not a commit this checkout was at by its pull log {log_path()}"
                      + (f" (it came from {', '.join(seen)}, newest first)" if seen else ", which has no pull yet"))
    if _call(run, ["git", "merge-base", "--is-ancestor", target, head]).returncode != 0:
        raise Refused(f"{target[:12]} is not an earlier commit of {head[:12]}")
    changed = _out(run, ["git", "diff", "--no-renames", "--name-only", target, head]).splitlines()
    dirty = _out(run, ["git", "diff", "--no-renames", "--name-only", "HEAD"]).splitlines()
    lost = [p for p in dirty if p in changed]
    if lost:
        raise Refused(f"uncommitted changes to {', '.join(lost)}, which differ between {target[:12]} and {head[:12]}, "
                      "would be lost: commit or move them first")
    restart, board = _servers(changed)
    running = (runners or live_runners)()
    if running:
        raise Refused(f"dispatch job {', '.join(running)} runs from this checkout, not a pinned snapshot, and its "
                      "runner and client read this checkout's files: go back once it ends")
    then = [f"restart the MCP servers for {', '.join(restart)}" if restart else "no server restart"]
    if board:
        then.append(f"board code changed ({', '.join(board)}): servers reload it")
    if not apply:
        return (f"dry run: would move {head[:12]} back to {target[:12]} ({len(changed)} files); {'; '.join(then)}; "
                f"later pulls held until python scripts/main_pull.py --clear-hold; run again with --apply")
    top = _out(run, ["git", "rev-parse", "--show-toplevel"])
    with hold() if board else contextlib.nullcontext():
        claims = claimed(run) if restart or board else []
        path = hold_path()
        try:
            earlier = path.read_bytes()
        except FileNotFoundError:
            earlier = None
        except OSError as exc:
            raise Refused(f"the hold {path} set before could not be read, so nothing moved: {exc}") from None
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps({"at": _stamp(), "from": head, "to": target, "root": top}), encoding="utf-8")
        except OSError as exc:
            raise Refused(f"the hold {path} could not be written, so nothing moved: {exc}") from None
        try:
            _out(run, ["git", "reset", "--keep", target], dict(os.environ, LLMORC_MAIN_PULL="1"))
        except Refused as exc:
            raise Refused(f"{exc}; {_undo_hold(path, earlier)}") from None
    unlogged = log_move("back", head, target)
    if claims:
        then.append(f"claimed now: {', '.join(claims)}: each answers under the code it claimed on")
    then.append("later pulls held until python scripts/main_pull.py --clear-hold")
    if unlogged:
        then.append(unlogged)
    return f"moved back {head[:12]}..{target[:12]} ({len(changed)} files); {'; '.join(then)}"


def when_green(run: Run = _run, hold: Hold = hold_pools, runners: Optional[Runners] = None) -> str:
    """Waits once on origin/dev's newest push run of CI, then pulls when it
    passed and no task is claimed or dispatch job runs from this checkout; returns a line led by pulled, red or deferred."""
    if os.environ.get("LLMORC_MAIN_PULL") != "1":
        return "deferred: LLMORC_MAIN_PULL=1 is not set, so this run may not move the checkout"
    hold_row = held()
    if hold_row is not None:
        return f"deferred: {hold_line(hold_row)}"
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
    if pr_notify.pipe_inbox.held(inbox, [f"main_pull: {text}"]):
        return ""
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
                    "the tasks claimed through the MCP servers. Each move is logged with the head it came from; "
                    "--to moves back to an earlier logged commit and holds later pulls. Prints one line.")
    parser.add_argument("--when-green", action="store_true",
                        help="wait once on the newest CI run, pull only when it passed and no "
                             "task is claimed, and send the line to --session (ADR-0043)")
    parser.add_argument("--session", type=Path, metavar="INBOX_FILE",
                        help="the session's inbox file, as pr-notify-inbox --to saved it")
    parser.add_argument("--to", metavar="SHA",
                        help="move the checkout back to this earlier commit of its pull log, a dry run unless --apply; "
                             "refuses over uncommitted changes it would lose, names the servers to restart and holds "
                             "later pulls until --clear-hold")
    parser.add_argument("--apply", action="store_true", help="--to: make the move the dry run named")
    parser.add_argument("--clear-hold", action="store_true",
                        help="a person's step once origin/dev is fixed: remove the hold --to left, so pulls run again")
    args = parser.parse_args(argv)
    if args.when_green != (args.session is not None):
        parser.error("--when-green and --session go together")
    if sum((args.when_green, args.to is not None, args.clear_hold)) > 1:
        parser.error("--when-green, --to and --clear-hold go one at a time")
    if args.apply and args.to is None:
        parser.error("--apply goes with --to")
    if args.to is not None or args.clear_hold:
        try:
            print(back(run, args.to, args.apply, hold, runners) if args.to is not None else clear_hold(), flush=True)
        except Refused as exc:
            print(f"refused: {exc}", flush=True)
            return 1
        return 0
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
