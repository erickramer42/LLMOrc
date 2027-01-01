"""A job's worktree, its prompt and headless client command line, and the run of its client with the stream log kept."""

import contextlib
import json
import os
import queue
import re
import shutil
import subprocess
import sys
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import BinaryIO, Callable, List, NamedTuple, Optional, Tuple

from agent_tools import brief, brief_deep, mutants, precheck_hook, test_lock, turn_route
from tasks import (
    client_adapter,
    dispatch_budget,
    dispatch_docs,
    dispatch_env,
    dispatch_git,
    dispatch_ledger,
    dispatch_pool,
    dispatch_push,
    dispatch_readback,
    dispatch_scrub,
    dispatch_state,
    dispatch_state_table,
    git_seal,
    job_guard,
    routes,
    scratch_run,
)
from tasks.dispatch_beat import Beat as Beat
from tasks.dispatch_beat import empty_log as empty_log
from tasks.dispatch_beat import touch as touch
from tasks.dispatch_config import Config
from tasks.dispatch_env import Files
from tasks.dispatch_memory import free_gb as free_gb
from tasks.dispatch_stream import capped as capped
from tasks.dispatch_stream import ended as ended
from tasks.dispatch_stream import outage as outage
from tasks.dispatch_stream import usage as usage
from tasks.dispatch_stream import wrong_model as wrong_model
from tasks.dispatch_unpushed import BODY_FILE, dirty
from tasks.pr_github import JOB_VAR, TOKEN_VAR

SILENT = ("Silent terminal: write to the terminal only what the owner must act on; idle notices, CI results, merges "
          "and nudges get no text. Act, record state, end the turn empty.")
LAND = ("Land step for this run, replacing any land step above: open the pull request as a draft and stop. Do not mark "
        "it ready, do not arm auto-merge, and do not wait for CI or review.")
SAFETY_LAND = ("Land step for this run, replacing any land step above: this is a safety change. Keep the Design intent "
               "above true and say in the body how the change keeps it. Push the branch, write the pull request body "
               "to {body} (untracked), and stop. The runner opens the draft pull request; do not open one, do not mark "
               "it ready, do not arm auto-merge, and do not wait for CI or review.")
REPORT_LAND = ("Land step for this run, replacing any land step above: this is a report-only job. Push nothing, open no pull "
               "request, tag nothing and change no tracked file. Put the report the task asks for in your final message, "
               "commands included, one per line; the runner sends it to the coordinator.")
BATCH_LAND = ("Land step for this run, replacing any land step above: this job is one of a batch of jobs that share one "
              "pull request. Push the branch, write this item's part of the pull request body to {body} (untracked), its "
              "first line the title the item would have as a pull request of its own, and stop. The runner opens the one "
              "draft pull request for the batch; do not open one, do not mark it ready, do not arm auto-merge, and do not "
              "wait for CI or review.")
BATCH_BASE = ("This branch starts from {base}, which holds the commits of the earlier items of this batch: {items}. Build on "
              "them; do not redo, revert or rewrite them.")
DISALLOWED = ("Bash(gh pr merge:*)", "Bash(gh pr ready:*)", "Bash(gh api graphql:*)")
SAFETY_DISALLOWED = ("Bash(gh pr create:*)",)
REPORT_DISALLOWED = ("Bash(gh pr create:*)", "Bash(git push:*)", "Bash(git tag:*)")
FOREGROUND = ("Run every build and test in the foreground and wait for it in the same tool call; never run one in the "
              "background and never end your turn to wait for a result: under this run ending your turn ends the job. "
              "A verify command may queue behind another run's build or test: that queue wait does not count toward your "
              "wall or tool-call budget, so wait in the one call and never poll it with sleep, which is refused past the tool limit. "
              "Give each such call, the precheck included, the shell tool's longest timeout (86400000 ms), so it is never moved "
              "to the background; one that was moved is waited on by running it again in the foreground, never by reading its "
              ".output file in a sleep loop, which is refused. A precheck verdict cut from view is read with `agent_tools precheck --last`, which runs no check: never rerun the precheck at one commit to read it.")
RULE_EDIT = scratch_run.EDIT_FIX + ", never sed -i, a python heredoc or a python -c script that rewrites them"
RULE_RUN = scratch_run.RUN_FIX + " (in your scratch folder, with scratch-run), never an inline Python script"
RULE_REPORT = ("send no SendMessage and fetch no web page (WebFetch): no one reads a message from a job, and your final "
               "message is the report, whatever a line above says")
RULE_GIT_C = ("run git as git -C <your worktree> and every other command from the worktree you start in (another "
              "checkout's tool by its full path), never a cd chain such as cd <tree> && git ..., which the hook cannot follow")
RULE_BRANCH = ("push only the branch this job started on, with git push -u origin HEAD, never under another name: the runner "
               "finds the pull request by that name alone")
RULE_NO_VERIFY = "never git commit or git push with --no-verify: fix what the hook refused"
TOOL_RULES = ("Tool rules; each of these is denied and costs a turn: "
              f"{RULE_RUN}; {RULE_EDIT}; {RULE_REPORT}; {RULE_GIT_C}; {RULE_BRANCH}; "
              f"{RULE_NO_VERIFY}; build and test only through the verify command the brief names (a wrapper it names, "
              "not the script under it), never by calling cmake or another build tool directly. To show a "
              "test fails without your fix, commit the fix first, then check the test against the parent in a second "
              "worktree (git worktree add under your scratch folder when the brief names one), removed with git worktree remove --force when the check is done, or with git stash push -u -m <tag> and git stash apply; never git checkout "
              "or git restore over uncommitted work, which is refused (in a tree under your scratch folder they pass). "
              "A worktree's own build-win32 link in the way, or a stale index.lock of your own worktree, is cleared with "
              "agent_tools clear-stale, never rm.")
STATE_NOTE = ("The coordination state folder is {path}, already set as ${name} in your environment: read it from there "
              "and never run `find` from a drive or filesystem root to look for it.")
AVOID_NOTE = ("The last run of this task stopped on a call that hung past the tool limit: do not run it again, or an "
              "equal one: {call}")
RESUMED = "This worktree holds uncommitted work from the last round: read it, finish it and commit it."
HOOK_REFUSED = ("This worktree holds the last round's commit {sha}, which origin's branch lacks: the pre-push hook refused "
                "its push, so it is kept here and was not pushed. Fix what the hook named, commit, and push with the hook "
                "on, never --no-verify. The refusal: {note}")
RUNNER_DIED = ("The last round of this task ended when its runner died (the machine restarted or the session that started it "
               "ended), and this worktree holds what it did: its commits and any uncommitted files. Read its commits and the "
               "changed files first, then finish what is left and commit it.")
CONTINUED = ("The last round of this task stopped at its {stop} budget, and this worktree holds what it did: its commits and "
             "any uncommitted files. Read its commits and the changed files first, do only what is left, and do not redo a "
             "build or a check the last round passed unless a file under it changed. This is the one continued round.")
FRESH_STOP = "fresh"
FRESH_ROUND = ("The last round of this task ran long and handed over to you in a fresh context, and this worktree holds what it "
               "did: its commits and any uncommitted files. Read its commits and the changed files first, do only what is left, "
               "and do not redo a build or a check the last round passed unless a file under it changed. Its note below lists what "
               "is done, what is left and the open work: carry each open piece on and drop none.")
ENDED = ("The last round of this task ended with no result ({how}), and this worktree holds what it did: its commits and "
         "any uncommitted files. Read its commits and the changed files first, finish what is left and commit it. This is "
         "the one continued round.")
ENDS = {"lost": "its runner died", "failed": "its client exited with no result"}
WIP_NOTE = "The last commit on this branch is a WIP stop commit the runner made when the last round stopped: continue from it."
RESUME_NOTE, ROUND_NOTE = "A person resumed this job with a note for this round:", "A note for this round:"
KEPT_STOP = "uncommitted"
KEPT = ("The last round of this pull request ended with uncommitted work in this worktree, which the pull request does not "
        "have. Read the changed files first, finish what is left, commit it and push it. This is the one continued round.")
LEFT = "Before it ended, the last round said what is left: {left}"
SAFETY_ROUND = "This is a safety pull request: push the fix and stop. Do not mark it ready or arm it; the owner does both."
UNCOMMITTED = "has uncommitted work"
LOCKED = "is locked"
LOCK_REASON = "dispatch: unfinished work"
SETTLED = dispatch_state.SETTLED
DUE = {"red": "fix what each red job below shows",
       "conflict": "merge origin/{trunk} into the branch, resolve each conflict keeping what both sides mean, then build "
                   "and test the files that conflicted"}
STRAY_CAP = 20
STRAYS = ("These uncommitted files are named in no tool call of this task's earlier rounds, so something else wrote them: "
          "{files}. Read each before you build on it, and put back any that is not part of this task (git restore for a "
          "tracked file, delete an untracked one).")
ASK = ("When the task, the code and the decisions on record leave a choice you cannot make, and a wrong guess costs more "
       "than a round trip, do not guess: commit and push the branch, open no pull request (this replaces the land step "
       "below), and end your final message with one line `QUESTION: X or Y? lean X`. A person answers and the next "
       "round continues from your pushed work. That final line is the only way to ask: a message to anyone else "
       "does not pause the job.")
ANSWERED = "A person answered your question ({question}): {answer}\n\nContinue from the committed work in this worktree."
LEANED = ("No one answered your question ({question}) in time, so go on with your lean: {answer}\n\nContinue from the "
          "committed work in this worktree.")
QUESTION_LINE = re.compile(r"^QUESTION:\s*(\S.*)$", re.M)
QUESTION_CAP = 300
QUESTION_TAIL = 1
PUSH_REPORT = re.compile(r"^reported to\b|\S@[0-9a-f]{7,40}\b|\b(?=[0-9a-f]*\d)(?=[0-9a-f]*[a-f])[0-9a-f]{7,40}\b", re.I)
QUESTION_TEMPLATE = "X or Y? lean X"
LEAN = re.compile(r".*\blean\s+(\S.*?)[\s.]*$", re.I)
LOG_CAP = 2_000_000
WAIT_S = 30.0
WAIT_POLL_S = 5.0
PUSH_S = dispatch_push.PUSH_S
EXIT_POLLS = 2
SILENT_FIRST = re.compile(r"silent|terminal", re.I)
DENY_ENV = JOB_VAR


class JobError(RuntimeError):
    """A job could not start; the message says why and what to do."""


class Transient(JobError):
    """A job could not run for a cause that passes (git, the machine's memory): one automatic retry is due."""


class Client(NamedTuple):
    code: int
    stop: Optional[dispatch_budget.Trip]
    tokens: int
    cache_read: int = 0
    cost_est: Optional[float] = None
    waited: Optional[dict] = None
    ledger_error: str = ""


def lane_of(cfg: Config, number: int) -> str:
    return f"{cfg.lane_name}{number}"


def prompt(footer: str, state_env: Tuple[Tuple[str, str], ...] = (), avoid: Optional[str] = None, ci_wait: str = "") -> str:
    """The brief with the silent-terminal rule on its first line: the brief's own when it opens with one, else the plugin's;
    the foreground, tool and state-folder rules follow, and a call a retry must not repeat."""
    first = next((ln for ln in footer.splitlines() if ln.strip()), "")
    head = footer if SILENT_FIRST.search(first) else f"{SILENT}\n\n{footer}"
    parts = [head, FOREGROUND, TOOL_RULES, *(STATE_NOTE.format(path=v, name=k) for k, v in state_env)]
    if ci_wait:
        parts.append(ci_wait)
    if avoid:
        parts.append(AVOID_NOTE.format(call=avoid))
    return "\n\n".join(parts)


def task_with_land(text: str, safety_body: Optional[Path] = None, report: bool = False, note: str = "",
                   batch_body: Optional[Path] = None) -> str:
    land = REPORT_LAND if report else SAFETY_LAND.format(body=safety_body) if safety_body else LAND
    land = BATCH_LAND.format(body=batch_body) if batch_body else land
    return "\n\n".join(part for part in (text, note, "" if report else ASK, land) if part)


def batch_note(rec: dict) -> str:
    """What a batch member that starts from the batch branch is told of the items before it; empty for any other job."""
    if not (rec.get("batch") and rec.get("base")):
        return ""
    return BATCH_BASE.format(base=rec["base"], items=", ".join(rec.get("batch_with") or []) or "see its log")


def gate_note(cfg: Config, now: Optional[datetime] = None) -> str:
    """The project's task note while its until time has not passed, else empty: a temporary change to the brief that ends by itself."""
    if not cfg.task_note:
        return ""
    text, until = cfg.task_note
    return text if (now or datetime.now().astimezone()) < until else ""


def route_check(cfg: Config, rec: dict, tree: Optional[Path] = None) -> None:
    """JobError, naming the line to add, when the project's routes block does not list the job's model on its client
    (tasks/routes.py): a job's start and each fix round ask here before anything is sent, the start again with its `tree`."""
    try:
        routes.client_send(cfg, rec.get("model") or "", tree=tree)
    except routes.RouteRefused as exc:
        raise JobError(str(exc)) from None


def argv(cfg: Config, rec: dict, files: Files, tree: Optional[Path] = None) -> List[str]:
    """The client's command line (tasks/client_adapter.py), with the job's settings file and MCP config; the prompt goes in
    on stdin. JobError when the project's routes block does not list the job's model (route_check, in `tree` when given)."""
    route_check(cfg, rec, tree)
    denied = (*DISALLOWED, *(SAFETY_DISALLOWED if rec.get("safety") or rec.get("batch") else ()),
              *(REPORT_DISALLOWED if rec.get("report") else ()))
    return client_adapter.of(cfg).job_argv(cfg.client, rec["model"], rec["effort"], (cfg.settings_flag, files.settings),
                                           (cfg.mcp_flag, files.mcp) if cfg.mcp_flag and files.mcp else None,
                                           cfg.allowed_tools, denied, cfg.budget("max_cost_usd"), cfg.job_tools())


def would_run(cfg: Config, rec: dict) -> str:
    """A dry fill's line for a job: its command line, or why its start refuses it (a model its routes block does not list)."""
    try:
        return f"would run: {' '.join(argv(cfg, rec, dispatch_env.paths(cfg, rec)))}"
    except JobError as exc:
        return f"would not run {rec['item']}: {exc}"


def env(cfg: Config, lane: str, files: Files, base: Optional[dict] = None, bases: str = "", release: str = "", tree: Optional[Path] = None) -> dict:
    """The client's environment, with the scratch folder of the job's own worktree `tree` in job_guard.SCRATCH_ENV beside the deny file (empty without a tree; under dispatch.run_in the clone's own environment carries neither), and the runner's root, the one the brief's tools run from, in LLMORC_DIR, so the pre-push hook's precheck runs from it too and its key finds the pass the job's own precheck stored (precheck_pass.scope keys by tool root); a job of the current release (`dispatch_env.release_of`) gains AGENT_TOOLS_TURN_RELEASE, so each
    build slot and test place its verify commands wait for goes to it ahead of later work (agent_tools/test_lock.py)."""
    out = {**dispatch_env.process_env(cfg, base), **dispatch_env.client_vars(cfg, client_adapter.of(cfg).job_env()), **client_adapter.of(cfg).job_env()}
    out.pop(test_lock.RELEASE_ENV, None)
    if release:
        out[test_lock.RELEASE_ENV] = release
    if bases:
        out[job_guard.BASES_ENV] = bases
    if cfg.role_env:
        out[cfg.role_env] = lane
    out.update({DENY_ENV: str(files.deny), job_guard.SCRATCH_ENV: str(scratch_run.folder(tree)) if tree else "", precheck_hook.ROOT_ENV: dispatch_env.REPO_ROOT.as_posix()})
    if dispatch_env.wait_dir(files.deny):
        out[test_lock.WAIT_DIR] = str(dispatch_env.wait_dir(files.deny))
    out.setdefault(turn_route.ENV, "1")
    return out


def _git(cwd: Path, *args: str, run: Callable = subprocess.run) -> str:
    """One git call, a worktree add or remove run again on a busy repository config (dispatch_git); a failure is Transient,
    named by its subcommand."""
    out = dispatch_git.call(cwd, args, run)
    if out.returncode != 0:
        raise Transient(f"git {' '.join(git_seal.command(args)[:1])} failed: {(out.stderr or '').strip()[:300]}")
    return out.stdout or ""


def _add(cfg: Config, path: Path, start: str, *how: str, run: Callable) -> None:
    """A worktree added at `start` (`how` the add's -b, -B or --detach), whose start holds a job's commits: under
    dispatch.run_in it is added with no checkout and checked out sealed (git_seal.add_worktree), so no hook of a
    core.hooksPath the tree names and no filter or diff driver the branch's .gitattributes names runs on the host, and a
    failed checkout leaves no worktree registered (ADR-0184)."""
    git_seal.add_worktree(lambda cwd, *args: _git(cwd, *args, run=run), cfg.repo, path, start, *how, on=bool(cfg.run_in))


def _moved(cfg: Config, tree: Path, *args: str, run: Callable) -> str:
    """One checkout or merge that moves a worktree holding a job's commits, sealed under dispatch.run_in (git_seal.options):
    a tree whose round never reached the guard holds no guard in its config, so its own hooks would run (ADR-0184)."""
    with git_seal.options(bool(cfg.run_in)) as sealed:
        return _git(tree, *sealed, *args, run=run)


def _branch_tree(cfg: Config, rec: dict, path: Path, start: str, run: Callable) -> None:
    """A worktree on the job's branch at `start`, made with `worktree add -B`, sealed under dispatch.run_in (see _add)."""
    _add(cfg, path, start, "-B", rec["branch"], run=run)


def fetch(cfg: Config, branch: Optional[str] = None, run: Callable = subprocess.run) -> None:
    """The remote head of the trunk (and of a branch when given); a failure is the network or GitHub being down."""
    _git(cfg.repo, "fetch", "--quiet", "origin", branch or cfg.trunk, run=run)


def _warm(cfg: Config, rec: dict, tree: Path, run: Callable) -> bool:
    """Whether the earlier round's clean worktree now stands on the branch at its remote head, its build files kept; False when
    it is on another branch or cannot be moved forward, so a fresh one is made."""
    fetch(cfg, rec["branch"], run)
    try:
        if _git(tree, "rev-parse", "--abbrev-ref", "HEAD", run=run).strip() != rec["branch"]:
            if not rec.get("batch"):
                return False
            _moved(cfg, tree, "checkout", "-B", rec["branch"], f"origin/{rec['branch']}", run=run)
        _moved(cfg, tree, "merge", "--ff-only", f"origin/{rec['branch']}", run=run)
    except Transient:
        return False
    return True


def _forward(cfg: Config, rec: dict, tree: Path, run: Callable) -> None:
    """A continued or resumed round's worktree moved to its branch's remote head when that is a fast-forward, so a push made on
    top of the job's work (a lane's commit on a dispatch/* branch) is under the round; a branch with no remote head yet or an
    unreachable remote leaves the tree as it is, and a tree that has diverged from the remote head is left as it is with
    one line on stderr, since its later push will not be a fast-forward. Under dispatch.run_in the merge is sealed (see
    _moved): a resumed round's worktree has no guard in its config yet."""
    try:
        fetch(cfg, rec["branch"], run)
    except Transient:
        return
    try:
        _moved(cfg, tree, "merge", "--ff-only", f"origin/{rec['branch']}", run=run)
    except Transient as exc:
        print(f"dispatch: {tree} could not be moved to origin/{rec['branch']} ({exc}): its push may not fast-forward",
              file=sys.stderr)


def leftover(tree: Path, run: Callable = subprocess.run) -> bool:
    """Whether the folder is no worktree of its own: git no longer lists it, so a status read there is another checkout's."""
    out = run(["git", "-C", str(tree), "rev-parse", "--show-toplevel"], capture_output=True, text=True, encoding="utf-8", check=False)
    top = (out.stdout or "").strip()
    if out.returncode == 0:
        return Path(top).is_absolute() and Path(top).resolve() != Path(tree).resolve()
    return "not a git repository" in (out.stderr or "")


def aside(cfg: Config, rec: dict, tree: str) -> Path:
    """A folder git no longer lists renamed to <name>-orphan-<round> beside it, never deleted, since it can still hold a job's
    files; one line on stderr and the record's `orphan`; JobError when the rename fails."""
    old = Path(tree)
    new = old.with_name(f"{old.name}-orphan-{rec.get('round', 0)}")
    try:
        old.rename(new)
    except OSError as exc:
        raise JobError(f"{tree} is a folder git no longer lists and it could not be moved aside ({exc}): close what holds "
                       "a file in it and move it by hand") from None
    rec["orphan"] = str(new)
    print(f"dispatch: {tree} is not a worktree git lists: moved aside to {new}", file=sys.stderr)
    return new


def _on_branch(tree: Path, branch: str, run: Callable) -> bool:
    try:
        return _git(tree, "rev-parse", "--abbrev-ref", "HEAD", run=run).strip() == branch
    except Transient:
        return False


def branch_tree(cfg: Config, branch: str, run: Callable = subprocess.run) -> Optional[str]:
    """The dispatcher's own worktree (in worktree_root, its folder named for the lane) that git lists with the branch checked
    out; None when no such worktree holds it, so a person's worktree or another checkout's is never taken."""
    out = run(["git", "-C", str(cfg.repo), "worktree", "list", "--porcelain"], capture_output=True, text=True,
              encoding="utf-8", check=False)
    tree = None
    for line in (out.stdout if isinstance(out.stdout, str) else "").splitlines():
        if line.startswith("worktree "):
            tree = Path(line[9:])
        elif (line == f"branch refs/heads/{branch}" and tree is not None and tree.name.startswith(f"{cfg.lane_name}-")
              and tree.parent.resolve() == cfg.worktree_root.resolve()):
            return str(tree)
    return None


def _retire(cfg: Config, rec: dict, before: str, run: Callable) -> Optional[Path]:
    """The earlier round's worktree taken for this round (a fix round's clean one moved to the remote head, its one with
    uncommitted work on the branch taken as it is, with `kept_work` in the record, or its clean one locked at the item's own
    commit the hook refused, taken as it is with `kept_push` in the record, see _own_refused) or removed; a folder git no longer lists
    is moved aside without a read for work, and JobError when the worktree holds work and is not taken."""
    if leftover(Path(before), run):
        aside(cfg, rec, before)
        return None
    restore_mutants(before)
    why = holds_work(cfg, before, run)
    if why == LOCKED and rec["kind"] == "fix" and _lock_spent(cfg, rec, before, run):
        release_worktree(cfg, Path(before), run)
        why = ""
    own = _own_refused(cfg, rec, before, run) if why == LOCKED and rec["kind"] == "fix" else None
    if own:
        release_worktree(cfg, Path(before), run)
        rec.update(kept_push=own["round_push_failed"], kept_push_note=own.get("round_push_note") or "")
        return Path(before)
    if why == UNCOMMITTED and rec["kind"] == "fix" and _on_branch(Path(before), rec["branch"], run):
        rec["kept_work"] = before
        _forward(cfg, rec, Path(before), run)
        return Path(before)
    if why:
        raise JobError(f"the earlier worktree {before} {why}: finish it there, nothing was removed")
    if rec["kind"] == "fix" and _warm(cfg, rec, Path(before), run):
        return Path(before)
    if kept_tree(cfg, before):
        _moved(cfg, Path(before), "checkout", "--detach", run=run)
        return None
    if dispatch_pool.slot_of(cfg, before) is not None:
        give_back(cfg, rec, Path(before), run)
        return None
    _git(cfg.repo, "worktree", "remove", "--force", before, run=run)
    return None


AREA_LOCK = "areas/{area}.lock"
AREA_WAIT_S = 120.0


def area_path(cfg: Config, area: str) -> Path:
    """The fixed path of an area's kept worktree; the dot, which no item id holds, keeps it apart from every job's own."""
    return cfg.worktree_root / f"{cfg.lane_name}-area.{area}"


def kept_tree(cfg: Config, tree) -> bool:
    """Whether the folder is an area's kept worktree, which a job's end detaches and keeps instead of removing."""
    path = Path(tree)
    return cfg.area_trees and path.name.startswith(f"{cfg.lane_name}-area.") and path.parent.resolve() == cfg.worktree_root.resolve()


def _area_holder(cfg: Config, rec: dict, tree: Path) -> str:
    """The other item whose newest record is not settled and names the kept worktree, so a later round of it may still go
    back there; an empty string when none does."""
    newest: dict = {}
    for r in dispatch_state.read_all(cfg.state_dir):
        if r["item"] != rec["item"] and r["round"] >= newest.get(r["item"], {}).get("round", -1):
            newest[r["item"]] = r
    for r in newest.values():
        if r["state"] not in SETTLED and r.get("worktree") and Path(r["worktree"]).resolve() == tree.resolve():
            return r["item"]
    return ""


def _take_area(cfg: Config, rec: dict, tree: Path, run: Callable) -> str:
    """The area's kept worktree, clean, unlocked and held by no unsettled job, moved onto the job's new branch at the trunk's
    remote head with its ignored build files kept; the reason a fresh worktree is made instead when it cannot be taken."""
    if leftover(tree, run):
        return "is not a worktree git lists"
    holder = _area_holder(cfg, rec, tree)
    if holder:
        return f"is still the worktree of {holder}"
    restore_mutants(tree)
    why = holds_work(cfg, str(tree), run)
    if why:
        return why
    try:
        _git(tree, "checkout", "-b", rec["branch"], f"origin/{cfg.trunk}", run=run)
    except Transient as exc:
        return f"cannot be moved to the trunk ({exc})"
    (tree / BODY_FILE).unlink(missing_ok=True)
    return ""


def _claim_area(cfg: Config, rec: dict, kept: Path, start: str, run: Callable) -> str:
    """The area's kept worktree made at `start` when it does not exist yet, else taken (_take_area), and the record written
    naming it; the reason it cannot be had, else an empty string. Runs under the area's claim lock (_area_start)."""
    if kept.exists():
        why = _take_area(cfg, rec, kept, run)
        if why:
            return why
        rec["area_tree"] = "reused"
    else:
        _git(cfg.repo, "worktree", "add", "-b", rec["branch"], str(kept), start, run=run)
        rec["area_tree"] = "made"
    rec["worktree"] = str(kept)
    dispatch_state.write(cfg.state_dir, rec)
    return ""


def _area_start(cfg: Config, rec: dict, path: Path, start: str, run: Callable) -> Tuple[Path, bool]:
    """Where a new task job's worktree goes and whether it is already made: the area's kept worktree, made or taken, when
    the project keeps one per area and it can be had, else the job's own path, the reason said on stderr and kept in the
    record's `area_tree`. Each runner of a fill starts on its own, so the check and the take run under the area's claim
    lock (AREA_LOCK in the state folder, an operating-system lock), and the record names the kept worktree before the lock
    is let go: a second start of the area reads that record (_area_holder) and gets a fresh worktree instead of moving the
    first job's HEAD, and one that cannot have the lock within AREA_WAIT_S gets a fresh worktree too."""
    if not cfg.area_trees or not rec.get("area") or rec.get("report"):
        return path, False
    kept = area_path(cfg, rec["area"])
    try:
        with dispatch_state.os_lock(cfg.state_dir / AREA_LOCK.format(area=rec["area"]), AREA_WAIT_S,
                                    "another start of the area is taking its worktree"):
            why = _claim_area(cfg, rec, kept, start, run)
    except TimeoutError:
        why = f"is being taken by another start of the area, which held its claim lock past {AREA_WAIT_S:g} s"
    if not why:
        return kept, True
    rec["area_tree"] = f"fresh: {kept} {why}"
    print(f"dispatch: the area worktree {kept} {why}: a fresh worktree is made", file=sys.stderr)
    return path, False


def _take_slot(cfg: Config, rec: dict, tree: Path, start: str, run: Callable) -> str:
    """A claimed slot made, or a clean, unlocked one moved onto the job's new branch at `start` with every untracked file outside
    the build folders cleaned; the reason it cannot be used, else an empty string."""
    if not tree.exists():
        _git(cfg.repo, "worktree", "add", "-b", rec["branch"], str(tree), start, run=run)
        return ""
    if leftover(tree, run):
        return "is not a worktree git lists"
    restore_mutants(tree)
    why = holds_work(cfg, str(tree), run)
    if why:
        return why
    _git(tree, "checkout", "-b", rec["branch"], start, run=run)
    _git(tree, *dispatch_pool.clean_args(cfg), run=run)
    return ""


def _pool_start(cfg: Config, rec: dict, start: str, run: Callable) -> Optional[Path]:
    """The first free pool slot that can be used, taken for a new task job with its build folders kept unless their key changed;
    None, with the reason in the record's `pool` and on stderr, when the key command gives no key or no slot is free."""
    if not cfg.warm_pool or rec.get("report"):
        return None
    found = dispatch_pool.keys(cfg, start, run)
    reason = "the key command gave no key" if found is None else "every slot is taken"
    for n in range(cfg.warm_pool.size if found is not None else 0):
        tree = dispatch_pool.slot_path(cfg, n)
        if not dispatch_pool.claim(cfg, n, rec):
            continue
        try:
            why = _take_slot(cfg, rec, tree, start, run)
            if not why:
                for line in dispatch_pool.freshen(cfg, n, found):
                    print(f"dispatch: {line}", file=sys.stderr)
                rec["pool"] = f"slot {n}"
                return tree
        except Exception:
            dispatch_pool.release(cfg, rec, n)
            raise
        dispatch_pool.release(cfg, rec, n)
        print(f"dispatch: the pool worktree {tree} {why}: the next slot is tried", file=sys.stderr)
    rec["pool"] = f"fresh: {reason}"
    print(f"dispatch: no pool worktree for {rec['item']} ({reason}): a fresh worktree is made", file=sys.stderr)
    return None


def give_back(cfg: Config, rec: dict, tree: Path, run: Callable = subprocess.run) -> None:
    """A pool slot returned at its job's end: detached while it still stands on the job's branch and its lock released, its build
    folders kept; a slot a later job took is left as it is."""
    if _git(tree, "rev-parse", "--abbrev-ref", "HEAD", run=run).strip() == rec["branch"]:
        _moved(cfg, tree, "checkout", "--detach", run=run)
    dispatch_pool.release(cfg, rec, dispatch_pool.slot_of(cfg, tree))


def _joined(cfg: Config, rec: dict, tree: Path, run: Callable) -> bool:
    """Whether the earlier batch member's worktree, clean, unlocked and at the batch branch's remote head, now stands on this
    job's new branch with its build files kept; False leaves it as it is and a fresh one is made."""
    try:
        if not tree.is_dir() or leftover(tree, run) or holds_work(cfg, str(tree), run):
            return False
        if _git(tree, "rev-parse", "HEAD", run=run).strip() != _git(tree, "rev-parse", f"origin/{rec['base']}", run=run).strip():
            return False
        _moved(cfg, tree, "checkout", "-b", rec["branch"], run=run)
    except Transient:
        return False
    return True


def make_worktree(cfg: Config, rec: dict, run: Callable = subprocess.run) -> Path:
    """A fresh worktree on dispatch/<id> from the trunk's remote head (a later batch member's from the batch branch's, or the
    member before it's clean worktree taken at that head), or on the existing branch for a fix or a resumed retry;
    a fix round takes the earlier round's clean worktree with its build files when it can be moved to the remote head, or its
    worktree with uncommitted work as it is when it stands on the branch, and any other worktree an earlier round kept is
    removed first (an area's kept one detached), since a branch is checked out once; a fix round whose record names no
    earlier worktree takes the dispatcher's worktree that holds the branch (see branch_tree); with dispatch.area_trees a new task job of an area starts in the area's kept worktree (see _area_start), and with
    dispatch.warm_pool any other new task job starts in a free pool slot (see _pool_start)."""
    if rec.get("retry") == "reuse":
        kept = Path(rec.get("prev_worktree") or "")
        if not kept.is_dir():
            raise JobError(f"the worktree {kept} of the unfinished round is gone: nothing to resume")
        restore_mutants(kept)
        _forward(cfg, rec, kept, run)
        return kept
    path = cfg.worktree_root / f"{cfg.lane_name}-{dispatch_state.tree_stem(rec)}-{rec['round']}"
    cfg.worktree_root.mkdir(parents=True, exist_ok=True)
    before = rec.get("prev_worktree")
    if rec["kind"] == "fix" and not (before and Path(before).exists()):
        before = branch_tree(cfg, rec["branch"], run) or before
    start = f"origin/{rec.get('base') or cfg.trunk}"
    if rec.get("base") and rec["kind"] == "task" and not rec.get("retry"):
        fetch(cfg, rec["base"], run)
        if before and _joined(cfg, rec, Path(before), run):
            return Path(before)
        _add(cfg, path, start, "-b", rec["branch"], run=run)
        return path
    if before and Path(before).exists() and Path(before) != path:
        warm = _retire(cfg, rec, before, run)
        if warm:
            return warm
    if rec["kind"] == "fix":
        fetch(cfg, rec["branch"], run)
        _branch_tree(cfg, rec, path, f"origin/{rec['branch']}", run)
    elif rec.get("retry") == "resume":
        _branch_tree(cfg, rec, path, rec["branch"], run)
        _forward(cfg, rec, path, run)
    elif rec.get("retry") == "fresh":
        fetch(cfg, rec.get("base"), run)
        _add(cfg, path, start, "-B", rec["branch"], run=run)
    else:
        fetch(cfg, run=run)
        path, taken = _area_start(cfg, rec, path, start, run)
        pooled = None if taken else _pool_start(cfg, rec, start, run)
        if pooled:
            return pooled
        if not taken:
            _git(cfg.repo, "worktree", "add", "-b", rec["branch"], str(path), start, run=run)
    return path


def remove_worktree(cfg: Config, rec: dict, run: Callable = subprocess.run) -> None:
    """The worktree of a merged or closed pull request, kept with JobError when it has uncommitted work; one git no longer knows counts as removed; the branch is never deleted.
    An area's kept worktree is detached instead, its build files kept for the area's next job, and only while it still
    stands on this job's branch, since a later job of the area may have taken it."""
    tree = rec.get("worktree")
    if not tree or not Path(tree).exists():
        return
    if leftover(Path(tree), run):
        aside(cfg, rec, tree)
        return
    with git_seal.options(bool(cfg.run_in)) as sealed:
        if dirty(Path(tree), run, sealed):
            raise JobError(f"{tree} has uncommitted work: finish it there, nothing was removed")
    if kept_tree(cfg, tree):
        if _git(Path(tree), "rev-parse", "--abbrev-ref", "HEAD", run=run).strip() == rec["branch"]:
            _moved(cfg, Path(tree), "checkout", "--detach", run=run)
        return
    if dispatch_pool.slot_of(cfg, tree) is not None:
        give_back(cfg, rec, Path(tree), run)
        return
    try:
        _git(cfg.repo, "worktree", "remove", "--force", tree, run=run)
    except JobError as exc:
        if "is not a working tree" not in str(exc):
            raise


def restore_mutants(tree) -> str:
    """The file a killed mutant run left planted in the worktree put back from its journal, one line said on stderr and
    returned; an empty string when nothing was journaled, the failure in a line when the file cannot be put back."""
    if not tree or not Path(tree).is_dir():
        return ""
    try:
        line = mutants.restore_pending(tree)
    except mutants.PlanError:
        return ""
    except (mutants.RestoreError, OSError, ValueError) as exc:
        line = f"mutant journal in {tree} not restored: {exc}"
    if line:
        print(f"dispatch: {line}", file=sys.stderr)
    return line


def lock_reason(cfg: Config, tree: str, run: Callable = subprocess.run) -> Optional[str]:
    """The reason git lists with the worktree's lock, empty when it has none; None when the worktree is not locked."""
    out = run(["git", "-C", str(cfg.repo), "worktree", "list", "--porcelain"], capture_output=True, text=True,
              encoding="utf-8", check=False)
    here = False
    for line in (out.stdout or "").splitlines():
        if line.startswith("worktree "):
            here = Path(line[9:]).resolve() == Path(tree).resolve()
        elif here and line.split(" ")[0] == "locked":
            return line[7:].strip()
    return None


def locked(cfg: Config, tree: str, run: Callable = subprocess.run) -> bool:
    """Whether git lists the worktree as locked."""
    return lock_reason(cfg, tree, run) is not None


def _lock_spent(cfg: Config, rec: dict, tree: str, run: Callable) -> bool:
    """Whether a clean earlier worktree's lock is the dispatcher's own and the work it kept is on the branch's remote head:
    the tree holds no commit the remote lacks, so someone finished and pushed it and a fix round may take the tree."""
    if lock_reason(cfg, tree, run) != LOCK_REASON:
        return False
    try:
        fetch(cfg, rec["branch"], run)
        return _git(Path(tree), "rev-list", "--count", f"origin/{rec['branch']}..HEAD", run=run).strip() == "0"
    except Transient:
        return False


def _own_refused(cfg: Config, rec: dict, tree: str, run: Callable) -> Optional[dict]:
    """The item's newest earlier record whose hook-on push of its own commit failed (`round_push_failed`,
    dispatch_round_push) at the clean earlier worktree's HEAD, when the tree's lock is the dispatcher's and it stands on the
    job's branch: that commit is the item's own, kept for this round to finish and push with the hook on. None for any other
    lock, branch or head, so a tree with any other unpushed commit still blocks the round."""
    if lock_reason(cfg, tree, run) != LOCK_REASON or not _on_branch(Path(tree), rec["branch"], run):
        return None
    try:
        head = _git(Path(tree), "rev-parse", "HEAD", run=run).strip()
    except Transient:
        return None
    mine = [r for r in dispatch_state.read_all(cfg.state_dir)
            if r["item"] == rec["item"] and r["round"] < rec["round"] and r.get("round_push_failed") == head]
    return max(mine, key=lambda r: r["round"], default=None)


def holds_work(cfg: Config, tree: str, run: Callable = subprocess.run) -> str:
    """Why an earlier worktree must stay (uncommitted work or a lock), or an empty string; its status is read sealed under
    dispatch.run_in (dispatch_unpushed.changed)."""
    with git_seal.options(bool(cfg.run_in)) as sealed:
        if dirty(Path(tree), run, sealed):
            return UNCOMMITTED
    return LOCKED if locked(cfg, tree, run) else ""


def keep_worktree(cfg: Config, tree: Path, run: Callable = subprocess.run) -> None:
    """The worktree locked so prune skips it while its uncommitted work waits for a person."""
    run(["git", "-C", str(cfg.repo), "worktree", "lock", "--reason", LOCK_REASON, str(tree)],
        capture_output=True, text=True, check=False)


def release_worktree(cfg: Config, tree: Path, run: Callable = subprocess.run) -> None:
    """The lock of a resumed worktree dropped once its round ended with a clean tree."""
    run(["git", "-C", str(cfg.repo), "worktree", "unlock", str(tree)], capture_output=True, text=True, check=False)


def _named(cfg: Config, rec: dict) -> str:
    """The tool calls of the item's earlier rounds as one text with forward slashes, from their stream logs."""
    pattern = re.compile(rf"{re.escape(rec['item'])}-\d+\.stream\.log")
    calls: List[str] = []
    client = client_adapter.of(cfg)
    for log in sorted((cfg.state_dir / "logs").glob(f"{rec['item']}-*.stream.log")):
        if not pattern.fullmatch(log.name) or log.name == f"{rec['item']}-{rec['round']}.stream.log":
            continue
        for event in client.events(log):
            for block in client.blocks(event):
                if block.get("type") == "tool_use":
                    calls.append(json.dumps(block.get("input"), ensure_ascii=False))
    return "\n".join(calls).replace("\\\\", "/").replace("\\", "/")


def unwritten(cfg: Config, rec: dict, tree: Path, run: Callable = subprocess.run) -> List[str]:
    """The changed and untracked paths of the worktree that no tool call of the item's earlier rounds names."""
    found = set()
    for args in (("diff", "--name-only", "HEAD"), ("ls-files", "--others", "--exclude-standard")):
        out = run(["git", "-c", "core.quotepath=off", "-C", str(tree), *args], capture_output=True, text=True,
                  encoding="utf-8", check=False)
        if out.returncode == 0:
            found.update(x for x in (out.stdout or "").splitlines() if x and x != BODY_FILE)
    if not found:
        return []
    named = _named(cfg, rec)
    return sorted(x for x in found if x not in named)


def _strays(cfg: Config, rec: dict, tree: Path, run: Callable) -> str:
    files = unwritten(cfg, rec, tree, run)
    if not files:
        return ""
    shown = ", ".join(files[:STRAY_CAP]) + (f" and {len(files) - STRAY_CAP} more" if len(files) > STRAY_CAP else "")
    return STRAYS.format(files=shown)


def continued_note(rec: dict) -> str:
    """What a continued round is told of the round before it: the budget it stopped at, that it ended with no result, or that
    it ended with uncommitted work its pull request lacks, and what that round said is left when it ended on a `RESUME:` line."""
    stop = rec["continued"]
    text = (ENDED.format(how=ENDS[stop]) if stop in ENDS else KEPT if stop == KEPT_STOP else FRESH_ROUND if stop == FRESH_STOP
            else CONTINUED.format(stop=stop))
    text = f"{text} {WIP_NOTE}" if rec.get("wip") else text
    return f"{text} {LEFT.format(left=rec['resume_note'])}" if rec.get("resume_note") else text


def fix_lead(cfg: Config, rec: dict) -> Tuple[str, ...]:
    """The first lines of a fix round's brief: what the round is due for, from the record's note at its start, and for a
    continued round, or one that took an earlier round's worktree with uncommitted work, what its worktree holds."""
    due = " ".join(str(rec.get("note") or "").split())
    how = DUE.get(due, "").format(trunk=cfg.trunk)
    lines = ([f"this round is due: {due}" + (f" ({how})" if how else "")] if due else []) + cfg.rerun_lead()
    if rec.get("continued"):
        return (*lines, continued_note(rec), *((SAFETY_ROUND,) if "safety_round" in rec else ()))
    if rec.get("kept_push"):
        lines.append(HOOK_REFUSED.format(sha=rec["kept_push"][:7], note=" ".join(str(rec.get("kept_push_note") or "").split())))
    return (*lines, RESUMED) if rec.get("kept_work") else tuple(lines)


def footer(proj, cfg: Config, rec: dict, lane: str, tree: Path, pr: Optional[int] = None,
           run: Callable = subprocess.run, now: Optional[datetime] = None) -> str:
    """The brief rendered for the lane: from the item's text for a task, from the pull request for a fix; the project's task note is in both while it lasts."""
    gate = "\n\n".join(x for x in (gate_note(cfg, now), dispatch_state.told_brief(rec)) if x)
    if pr is not None:
        return brief.build(proj, lane, pr=pr, only=rec.get("only") or None,
                           note="\n\n".join(part for part in (rec.get("owner_note") or "", rec.get("read_list") or "", gate,
                                                              dispatch_docs.note(cfg, rec)) if part),
                           deep=brief_deep.Deep(fix_lead(cfg, rec)))
    task = cfg.state_dir / "tasks" / f"{rec['item']}-{rec['round']}.txt"
    task.parent.mkdir(parents=True, exist_ok=True)
    text = task_with_land(rec["text"], tree / BODY_FILE if rec["safety"] else None, bool(rec.get("report")),
                          "\n\n".join(part for part in (batch_note(rec), gate, dispatch_docs.note(cfg, rec),
                                                        dispatch_state_table.step(cfg, rec, tree / BODY_FILE)) if part),
                          tree / BODY_FILE if rec.get("batch") else None)
    if rec.get("answer"):
        said = LEANED if rec.get("by_lean") else ANSWERED
        text = f"{text}\n\n{said.format(question=rec.get('question'), answer=rec['answer'])}"
    elif rec.get("continued"):
        text = f"{text}\n\n{continued_note(rec)}"
    elif rec.get("resumes"):
        text = f"{text}\n\n{RUNNER_DIED}"
    elif rec.get("retry") == "reuse":
        text = f"{text}\n\n{RESUMED}" + (f" {WIP_NOTE}" if rec.get("wip") else "")
    strays = rec.get("retry") == "reuse" and not rec.get("answer") and _strays(cfg, rec, tree, run)
    text = "\n\n".join(x for x in (text, rec.get("block_note"), rec.get("owner_note") and f"{RESUME_NOTE if dispatch_state.resumed(rec) else ROUND_NOTE}\n{rec['owner_note']}", strays) if x)
    task.write_text(text, encoding="utf-8")
    return brief.build(proj, lane, task_file=str(task))


def final(cfg: Config, log: Path) -> List[str]:
    """The lines of the client's final message, from the stream log's last result; empty when there is none or the stream ended in an error."""
    client = client_adapter.of(cfg)
    ends = client.results(log)
    return client.text(ends[-1]).strip().splitlines() if ends and client.ended_clean(ends[-1]) else []


def asked(cfg: Config, log: Path, report_to: Optional[str] = None, branch: str = "") -> Optional[str]:
    """The `QUESTION:` line that closes the client's final message (see _closing, with the job's `branch`), else the last one in a message the client sent to `report_to`; None when it asked nothing or the stream ended in an error."""
    last = _closing(final(cfg, log), branch)
    if last:
        return last
    return _sent_question(cfg, log, report_to) if report_to and clean_end(cfg, log) else None


def _closing(message: List[str], branch: str = "") -> Optional[str]:
    """The last `QUESTION:` line of the message when it is the last line, or at most QUESTION_TAIL lines follow it: after a
    blank line, or with none when they are a report of the push (PUSH_REPORT, or a line naming the job's `branch`); else None."""
    for i in range(len(message) - 1, -1, -1):
        hit = QUESTION_LINE.match(message[i].strip())
        if hit:
            rest = [line.strip() for line in message[i + 1:]]
            said = [line for line in rest if line]
            if said and (len(said) > QUESTION_TAIL or (rest[0] and not (PUSH_REPORT.search(said[0]) or (branch and branch in said[0])))):
                return None
            return _real(hit.group(1))
    return None


def _real(line: str) -> Optional[str]:
    """The question line capped, or None when it is the brief's own template text, which asks nothing."""
    text = line.strip()[:QUESTION_CAP]
    return None if " ".join(text.split()).lower() == QUESTION_TEMPLATE.lower() else text


def lean_of(question: Optional[str]) -> Optional[str]:
    """What follows the last `lean` in the question line, else None."""
    found = LEAN.match(question or "")
    return found.group(1) if found else None


def clean_end(cfg: Config, log: Path) -> bool:
    """Whether the stream's last result is a clean end, not an error; false when the log holds none or cannot be read."""
    client = client_adapter.of(cfg)
    ends = client.results(log)
    return bool(ends) and client.ended_clean(ends[-1])


def _sent_question(cfg: Config, log: Path, report_to: str) -> Optional[str]:
    client, found = client_adapter.of(cfg), None
    for event in client.events(log):
        for block in client.blocks(event):
            if block.get("type") == "tool_use" and block.get("name") == "SendMessage":
                args = block.get("input") or {}
                if args.get("to") == report_to:
                    lines = QUESTION_LINE.findall(str(args.get("message") or ""))
                    found = _real(lines[-1]) if lines else found
    return found


def denials(cfg: Config, log: Path) -> Tuple[int, Optional[str]]:
    """The count of tools the client was denied and the first one with its input (tasks/dispatch_denials.py)."""
    from tasks import dispatch_denials
    return dispatch_denials.denials(cfg, log)


def keep_tail(log: Path, cap: int = LOG_CAP) -> None:
    if log.exists() and log.stat().st_size > cap:
        data = log.read_bytes()[-cap:]
        log.write_bytes(data[data.find(b"\n") + 1:])


def _pump(stream: BinaryIO, lines: "queue.Queue") -> None:
    with contextlib.suppress(OSError, ValueError):
        for line in iter(stream.readline, b""):
            lines.put(line)
    lines.put(None)


def _feed(stream: BinaryIO, data: bytes) -> None:
    with contextlib.suppress(OSError, ValueError):
        stream.write(data)
        stream.close()


def _watch(cfg: Config, proc, lines: "queue.Queue", out: BinaryIO, monitor: dispatch_budget.Monitor, clock: Callable[[], float],
           kill: Callable, poll_s: float, on_push: Callable[[], object] = lambda: None,
           waiting: Callable[[], Optional[str]] = lambda: None, pause=None,
           switch: Callable[[], Optional[str]] = lambda: None, scrubber: dispatch_scrub.Scrubber = dispatch_scrub.PLAIN,
           ledger: Optional[dispatch_ledger.Ledger] = None) -> Optional[dispatch_budget.Trip]:
    """Each stream line, scrubbed of secrets (dispatch_scrub; a line that still holds one ends the client's tree and raises SecretLeft, the line unwritten), into the log and the monitor until the stream ends or a budget trips; a trip ends the client's tree; the branch is pushed once shortly before the wall budget; `pause` is armed once when the job is near its wall or token budget and fed each event; `switch`, read once a poll, ends the client's tree as a person's stop when it names a reason (the stop-writes switch). The log's beat is the runner's (Beat), not this loop's."""
    gone = 0
    checked = None
    read = None
    client = client_adapter.of(cfg)
    while True:
        try:
            line = lines.get(timeout=poll_s)
        except queue.Empty:
            line = b""
            gone += proc.poll() is not None
            if gone >= EXIT_POLLS:
                return None
        if line is None:
            return None
        if line:
            gone = 0
            out.write(scrubber.clean(line, lambda: kill(proc)))
            out.flush()
            event = client.event(line)
            monitor.feed(event, clock())
            if ledger:
                ledger.feed(event, clock())
            if pause:
                pause.feed(event)
        now = clock()
        if read is None or now - read >= poll_s:
            read = now
            why = switch()
            if why is not None:
                kill(proc)
                return dispatch_budget.switch_trip(why)
        if monitor.pending and (checked is None or now - checked >= WAIT_POLL_S):
            monitor.observe(now, waiting())
            checked = now
        if monitor.push_due(clock()):
            on_push()
        trip = monitor.tripped(clock())
        if trip:
            kill(proc)
            return trip
        near = monitor.pause_due(clock()) if pause else None
        if near:
            pause.arm(near)


def _end(proc, kill: Callable) -> None:
    """The client's tree ended and reaped, bounded."""
    kill(proc)
    with contextlib.suppress(subprocess.TimeoutExpired):
        proc.wait(timeout=WAIT_S)


def push_branch(tree: Path, branch: str, run: Callable = subprocess.run) -> bool:
    """The worktree's commits pushed to the job branch, one try under the short limit (dispatch_push.PUSH_S) whatever
    pre-push hook runs, its process tree ended at the limit: the wall push runs in the client watch loop, which must not
    wait past it to make the budget and wall checks. False when git refuses or does not answer and the remote does not
    hold HEAD; the job then ends as any wall stop does, its branch not pushed."""
    head = dispatch_readback.head_of(tree, run)
    _, failed = dispatch_push.push(tree, ["git", "-C", str(tree), "push", "origin", f"HEAD:refs/heads/{branch}"], branch,
                                   head, PUSH_S, run, tries=1)
    return not failed


def run_client(cfg: Config, rec: dict, lane: str, tree: Path, text: str, log: Path, files: Files,
               popen: Callable = subprocess.Popen, on_start: Callable[[int], None] = lambda pid: None,
               contain: Callable = lambda proc: None, clock: Callable[[], float] = time.monotonic,
               kill: Callable = dispatch_budget.kill_tree, poll_s: float = 1.0, run: Callable = subprocess.run,
               waiting: Callable[[], Optional[str]] = lambda: None, pause=None, push: Optional[Callable[[], object]] = None,
               switch: Callable[[], Optional[str]] = lambda: None, fresh=None, secrets: Callable[[], List[str]] = lambda: []) -> Client:
    """Starts the client in the worktree with the prompt on stdin, its stream into the log and the budget monitor, and waits
    for it; its exit code, the budget that stopped it (None when none), the tokens the stream showed and the minutes a pending
    call waited on the build slot or the memory floor (`waiting` names which, None when it does not; that time counts toward no budget).
    `pause` (tasks/dispatch_pause.py) tells the job once when it is near its wall or token budget; `push` replaces the wall push;
    `switch` is the stop-writes switch read each poll; `fresh` is the project's fresh_context while the item has handovers left
    (`dispatch_pause.fresh_for`), None when it is off or spent. Each stream line is scrubbed before the log gets it (dispatch_scrub, ADR-0222); `secrets` names a run_in job's secret values, known once its client has started."""
    log.parent.mkdir(parents=True, exist_ok=True)
    command = argv(cfg, rec, files, tree)
    command[0] = shutil.which(command[0]) or command[0]
    monitor = dispatch_budget.Monitor(dict(cfg.budgets), clock(), dispatch_budget.price_of(cfg.prices, rec["model"]), cfg.cost_pause, fresh)
    scrubber = dispatch_scrub.for_job(client_env := env(cfg, lane, files, bases=dispatch_env.bases_value(cfg, rec), release=dispatch_env.release_of(cfg, rec), tree=tree), [os.environ.get(TOKEN_VAR, ""), dispatch_env.host_token(cfg), dispatch_env.stored_review_token(), *dispatch_scrub.client_secrets(dispatch_env.client_vars(cfg))], secrets)
    with log.open("wb") as out:
        proc = popen(command, cwd=str(tree), env=client_env, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, **dispatch_budget.own_session())
        try:
            contain(proc)
        except Exception as exc:
            _end(proc, kill)
            raise JobError(f"the client could not be put under the job object and was ended: {exc}") from exc
        on_start(proc.pid)
        ledger = dispatch_ledger.Ledger(dispatch_ledger.path_of(log), clock(), monitor.idle)
        lines: "queue.Queue" = queue.Queue()
        threading.Thread(target=_pump, args=(proc.stdout, lines), daemon=True).start()
        threading.Thread(target=_feed, args=(proc.stdin, text.encode("utf-8")), daemon=True).start()
        try:
            trip = _watch(cfg, proc, lines, out, monitor, clock, kill, poll_s, push or (lambda: push_branch(tree, rec["branch"], run)), dispatch_env.reported(files.deny, waiting), pause, switch, scrubber, ledger)
        except dispatch_scrub.SecretLeft as exc:
            trip = exc
        finally:
            ledger.close()
    keep_tail(log)
    try:
        proc.wait(timeout=WAIT_S)
    except subprocess.TimeoutExpired:
        _end(proc, kill)
    if isinstance(trip, dispatch_scrub.SecretLeft):
        raise trip
    return Client(proc.returncode, trip, monitor.tokens, monitor.cache_read, monitor.cost_est, monitor.waited_min(clock()), ledger.error)
