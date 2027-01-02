"""The pre-read of a job's committed diff before its first push (dispatch.pre_read.before_push), its blockers given once through the push guard (ADR-0143)."""

import argparse
import hashlib
import json
import os
import shlex
import subprocess
import sys
import time
from pathlib import Path
from typing import Callable, List, Optional, Tuple

from tasks import dispatch_state, job_guard, replace_retry
from tasks.dispatch_config import Config
from tasks.dispatch_push_guard import PRE_READ_GATE

MARK = ": dispatch pre-read gate"
SAY = "dispatch pre-read gate"
FOLDER = "before-push"
GAVE = 3
REPO_ROOT = Path(__file__).resolve().parent.parent
NESTED = ("CLAUDECODE", "CLAUDE_CODE_ENTRYPOINT")
STARTED = "started"
SHELLS = ("bash", "sh", "zsh", "dash", "pwsh", "powershell")
SPARE_S = 60
LEAST_S = 60


def on(cfg: Config) -> bool:
    """Whether the project reads a job's committed diff before its first push: pre_read on and before_push set."""
    return bool(cfg.pre_read and cfg.pre_read.on and cfg.pre_read.before_push)


def _read_round(cfg: Config, rec: dict) -> bool:
    """On, and a task's own round: not a fix round, a report, a batch member or a safety job, whose read goes to report_to
    and whose fix rounds are the owner's."""
    return (on(cfg) and rec.get("kind") == "task" and not rec.get("safety") and not rec.get("report")
            and not rec.get("batch"))


def due(cfg: Config, rec: dict) -> bool:
    """Whether the job's push guard gets the gate: a read round (_read_round) not under dispatch.run_in, whose client
    pushes nothing itself; its read is the relay's (relayed)."""
    return _read_round(cfg, rec) and not cfg.run_in


def relayed(cfg: Config, rec: dict) -> bool:
    """Whether the relay of a dispatch.run_in job reads the committed diff on the host before it pushes the job's first
    head for the job's own request (tasks/dispatch_relay.py): a read round under run_in."""
    return _read_round(cfg, rec) and bool(cfg.run_in)


def path(cfg: Config, item: str) -> Path:
    """The item's before-push read: one per item, so a later round's first push is not read again."""
    return cfg.state_dir / "pre_reads" / FOLDER / f"{item}.json"


def load(cfg: Config, item: str) -> Optional[dict]:
    """The item's before-push read as kept, or None when there is none or it does not parse."""
    try:
        got = json.loads(path(cfg, item).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return got if isinstance(got, dict) else None


def _keep(cfg: Config, item: str, got: dict) -> None:
    where = path(cfg, item)
    where.parent.mkdir(parents=True, exist_ok=True)
    tmp = where.with_suffix(f".{os.getpid()}.tmp")
    tmp.write_text(json.dumps(got, indent=1, sort_keys=True), encoding="utf-8")
    replace_retry.replace(tmp, where)


def diff_sha(diff: str) -> str:
    """The hash of a whole diff's text, which says two diffs are byte-identical."""
    return hashlib.sha256(diff.encode("utf-8")).hexdigest()


def script(cfg: Config, rec: dict, python: str = sys.executable) -> str:
    """The gate's shell text, run by the push guard with the pushed sha and the remote's: a push to a branch origin already
    holds passes; a first push runs the read (main), which refuses it only when it gave blockers (exit GAVE); any other end
    of the read, a crash included, lets the push go."""
    argv = " ".join(shlex.quote(x) for x in (
        Path(python).as_posix(), "-m", "tasks.dispatch_push_read", "--project", cfg.project,
        "--projects-file", Path(cfg.projects_file).as_posix(), "--item", rec["item"], "--round", str(rec["round"])))
    return "\n".join([
        "#!/bin/sh", MARK,
        'LSHA="$1"', 'RSHA="$2"',
        '[ -n "$LSHA" ] || exit 0',
        'case "$RSHA" in (*[!0]*) exit 0 ;; esac',
        f'PYTHONPATH={shlex.quote(REPO_ROOT.as_posix())} {argv} --head "$LSHA" 1>&2',
        f'[ "$?" -eq {GAVE} ] && exit 1',
        "exit 0",
        ""])


def write(cfg: Config, rec: dict, folder) -> str:
    """The gate written into the job's push guard folder for a due job; what it does as one line, empty when not due."""
    if not due(cfg, rec) or not isinstance(folder, Path):
        return ""
    (folder / PRE_READ_GATE).write_text(script(cfg, rec), encoding="utf-8", newline="\n")
    return f"pre-read gate: the first push's committed diff is read by {cfg.pre_read.model} and its blockers given once"


def message(found: List[dict], model: str, head: str) -> str:
    """The job's words on the read's blockers: the refusal, once, then a line per blocker."""
    out = [f"{SAY}: a {model} read of the committed diff at {head[:7]}, before the first push, names {len(found)} "
           "blocker(s). This push is refused once: check each against the code, fix the ones that hold, commit, and push "
           "again; the next push is not read, and the pull request body says which you left and why."]
    out += [f"{i}. {f['file']}:{f['line']}: {f['problem']} Fix: {f['fix']}" for i, f in enumerate(found, 1)]
    return "\n".join(out)


def call_age(table: Optional[dict] = None, start: Optional[int] = None, start_of: Optional[Callable] = None,
             now: Optional[float] = None) -> float:
    """Seconds since the shell call that runs this push began: since the start of the highest shell or git process in the
    unbroken run of them above the nearest git process over this one; 0 when no git is above or its start cannot be read."""
    from agent_tools import lane_status, push_notice, test_lock
    table = push_notice.process_table() if table is None else table
    pid = push_notice.client_pid(table, start)
    if not pid:
        return 0.0
    for _ in range(push_notice.MAX_DEPTH):
        parent = table.get(pid, (0, ""))[0]
        name = table.get(parent, (0, ""))[1].replace("\\", "/").rsplit("/", 1)[-1].lower()
        if not (push_notice.is_git(name) or name.lstrip("-").removesuffix(".exe") in SHELLS):
            break
        pid = parent
    began = test_lock.start_epoch((start_of or lane_status.start_time)(pid))
    return 0.0 if began is None else max(0.0, (time.time() if now is None else now) - began)


def time_left(cfg: Config, env, age: float) -> float:
    """Seconds the read may take inside the job's push call: the lower of the client's shell timeout (the ceiling
    dispatch_env.build sets, when the environment names none) and the max_tool_min budget, less the call's `age` and
    SPARE_S for what follows the read. A shorter timeout the call itself passed is not seen here."""
    from tasks import dispatch_env
    try:
        shell = float(env.get("BASH_DEFAULT_TIMEOUT_MS") or 0) / 1000
    except ValueError:
        shell = 0.0
    limits = [shell if shell > 0 else dispatch_env.CLIENT_TOOL_CEILING_MIN * 60.0]
    if cfg.budget("max_tool_min"):
        limits.append(cfg.budget("max_tool_min") * 60.0)
    return min(limits) - age - SPARE_S


def gate(cfg: Config, item: str, rnd: int, head: str, tree: Path, run: Callable = subprocess.run,
         client=None, env: Optional[dict] = None, age: Optional[float] = None) -> Tuple[int, str]:
    """(exit code, what to say) for the job's first push of `head`: GAVE, with the blockers, when the read named at least
    one; 0 otherwise. Nothing is read for a push the job's own session did not make (no job_guard.SCRATCH_ENV: the
    runner's wall, round or rebase push), when the item already has a before-push read, when its record is gone, or when
    the push call has under LEAST_S left for a read (time_left; `age` is call_age's unless given). The item's file holds a
    STARTED mark while the read runs, so a read whose gate was killed is not made again. A read that failed, ran past its
    time limit, found no blocker or could not run lets the push go; each is kept in the item's file, with the diff's hash
    the read at the pushed head compares (dispatch_preread.read). A skipped one (`head` is not the checked-out HEAD, or no
    diff) read nothing, so nothing is kept."""
    env = os.environ if env is None else env
    if not env.get(job_guard.SCRATCH_ENV):
        return 0, f"{SAY}: not the job's own push, so nothing is read"
    return read_first(cfg, item, rnd, head, tree, lambda: time_left(cfg, env, call_age() if age is None else age), run, client)


def read_first(cfg: Config, item: str, rnd: int, head: str, tree: Path, left_of: Callable[[], float],
               run: Callable = subprocess.run, client=None) -> Tuple[int, str]:
    """gate's read of a push the job asked for, the push guard's or a run_in relay's: `left_of` gives the seconds the read
    may take, asked only when the item has no read yet and its record is there."""
    from tasks import dispatch_preread
    had = load(cfg, item)
    if had is not None:
        ran = "started and did not end" if had.get("state") == STARTED else "made"
        return 0, f"{SAY}: a read of the committed diff was {ran} before an earlier push, so it is not read again"
    rec = dispatch_state.on_disk(cfg.state_dir, {"item": item, "round": rnd})
    if rec is None:
        return 0, f"{SAY}: no record of {item} round {rnd}, so nothing is read"
    left = left_of()
    if left < LEAST_S:
        return 0, f"{SAY}: this push call has no time left for a read, so nothing is read and the push goes on"
    try:
        _keep(cfg, item, _unread(STARTED, "started: the gate ended before the read did", head, item, rnd))
    except OSError as exc:
        return 0, f"{SAY}: the started mark cannot be kept ({exc}), so nothing is read and the push goes on"
    got = dispatch_preread.read(cfg, rec, None, head, tree, run, client, before_push=True, limit_s=left)
    if got["state"] == dispatch_preread.SKIPPED:
        path(cfg, item).unlink(missing_ok=True)
        return 0, f"{SAY}: {got['note']}; nothing is kept and the push goes on"
    blockers = [f for f in got.get("findings") or [] if f.get("severity") != dispatch_preread.CONCERN]
    kept = {**got, "item": item, "round": rnd, "branch": rec.get("branch"), "given": bool(blockers)}
    try:
        _keep(cfg, item, kept)
    except OSError as exc:
        return 0, f"{SAY}: {got['note']}; not kept ({exc}), so the push goes on"
    if blockers:
        return GAVE, message(blockers, got["model"], head)
    return 0, f"{SAY}: {got['note']}; the push goes on"


def _unread(state: str, note: str, head: str, item: str, rnd: int) -> dict:
    """The kept form of a before-push read that has no answer."""
    return {"state": state, "note": note, "head": head, "item": item, "round": rnd, "findings": [], "cost": 0.0,
            "given": False, "at": dispatch_state.stamp()}


def untold(cfg: Config, item: str) -> str:
    """For a run_in relay: the words on the item's kept read when it gave blockers the job has not been told of (no `told`
    mark, which tell sets once the relay's answer naming them is written into the clone); empty otherwise."""
    from tasks import dispatch_preread
    got = load(cfg, item) or {}
    if not got.get("given") or got.get("told"):
        return ""
    found = [f for f in got.get("findings") or [] if f.get("severity") != dispatch_preread.CONCERN]
    return message(found, str(got.get("model") or ""), str(got.get("head") or ""))


def tell(cfg: Config, item: str) -> None:
    """The item's kept read marked `told`: the relay's answer naming its blockers is in the clone, so a later push of the
    head goes on, as the push guard's does once its refusal was printed."""
    got = load(cfg, item)
    if got is not None and got.get("given") and not got.get("told"):
        _keep(cfg, item, {**got, "told": True})


def fields(cfg: Config, rec: dict) -> dict:
    """The round's `push_read` change: the item's before-push read, when this round made it and the record does not hold it
    yet, so its cost is on one record, once; else nothing."""
    if rec.get("push_read") or not on(cfg):
        return {}
    got = load(cfg, rec["item"])
    return {"push_read": got} if got and got.get("round") == rec["round"] else {}


def main(argv: Optional[List[str]] = None) -> int:
    """The gate's run: the project loaded, the read made in the worktree it is started in; any error lets the push go."""
    p = argparse.ArgumentParser(prog="python -m tasks.dispatch_push_read")
    p.add_argument("--project", required=True)
    p.add_argument("--projects-file", required=True)
    p.add_argument("--item", required=True)
    p.add_argument("--round", type=int, required=True)
    p.add_argument("--head", required=True)
    args = p.parse_args(argv)
    for name in NESTED:
        os.environ.pop(name, None)
    cfg = None
    try:
        from tasks import dispatch_config
        cfg = dispatch_config.load(args.project, Path(args.projects_file))
        code, said = gate(cfg, args.item, args.round, args.head, Path.cwd())
    except Exception as exc:  # noqa: BLE001  # the read never holds the push
        why = " ".join(str(exc).split())[:200]
        code, said = 0, f"{SAY}: the read did not run ({why}), so the push goes on"
        if cfg is not None and (load(cfg, args.item) or {"state": STARTED}).get("state") == STARTED:
            try:
                _keep(cfg, args.item, _unread("failed", f"failed: {why}", args.head, args.item, args.round))
            except OSError:
                pass
    print(said, file=sys.stderr)
    return code


if __name__ == "__main__":
    sys.exit(main())
