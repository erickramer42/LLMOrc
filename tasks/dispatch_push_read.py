"""The pre-read of a job's committed diff before its first push (dispatch.pre_read.before_push), its blockers given once through the push guard (ADR-0143)."""

import argparse
import hashlib
import json
import os
import shlex
import subprocess
import sys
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


def on(cfg: Config) -> bool:
    """Whether the project reads a job's committed diff before its first push: pre_read on and before_push set."""
    return bool(cfg.pre_read and cfg.pre_read.on and cfg.pre_read.before_push)


def due(cfg: Config, rec: dict) -> bool:
    """Whether the job's push guard gets the gate: on, a task's own round (not a fix round, a report, a batch member or a
    safety job, whose read goes to report_to and whose fix rounds are the owner's), and not under dispatch.run_in, whose
    guard runs no script on the host."""
    return (on(cfg) and rec.get("kind") == "task" and not rec.get("safety") and not rec.get("report")
            and not rec.get("batch") and not cfg.run_in)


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


def gate(cfg: Config, item: str, rnd: int, head: str, tree: Path, run: Callable = subprocess.run,
         client=None, env: Optional[dict] = None) -> Tuple[int, str]:
    """(exit code, what to say) for the job's first push of `head`: GAVE, with the blockers, when the read named at least
    one; 0 otherwise. Nothing is read for a push the job's own session did not make (no job_guard.SCRATCH_ENV: the
    runner's wall, round or rebase push), when the item already has a before-push read, or when its record is gone. A
    read that failed, ran past its time limit, found no blocker or could not run lets the push go; each is kept in the
    item's file, with the diff's hash the read at the pushed head compares (dispatch_preread.read)."""
    from tasks import dispatch_preread
    env = os.environ if env is None else env
    if not env.get(job_guard.SCRATCH_ENV):
        return 0, f"{SAY}: not the job's own push, so nothing is read"
    if load(cfg, item) is not None:
        return 0, f"{SAY}: the committed diff was read before an earlier push, so it is not read again"
    rec = dispatch_state.on_disk(cfg.state_dir, {"item": item, "round": rnd})
    if rec is None:
        return 0, f"{SAY}: no record of {item} round {rnd}, so nothing is read"
    got = dispatch_preread.read(cfg, rec, None, head, tree, run, client, before_push=True)
    blockers = [f for f in got.get("findings") or [] if f.get("severity") != dispatch_preread.CONCERN]
    kept = {**got, "item": item, "round": rnd, "branch": rec.get("branch"), "given": bool(blockers)}
    try:
        _keep(cfg, item, kept)
    except OSError as exc:
        return 0, f"{SAY}: {got['note']}; not kept ({exc}), so the push goes on"
    if blockers:
        return GAVE, message(blockers, got["model"], head)
    return 0, f"{SAY}: {got['note']}; the push goes on"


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
        if cfg is not None and load(cfg, args.item) is None:
            try:
                _keep(cfg, args.item, {"state": "failed", "note": f"failed: {why}", "head": args.head, "item": args.item,
                                       "round": args.round, "findings": [], "cost": 0.0, "given": False,
                                       "at": dispatch_state.stamp()})
            except OSError:
                pass
    print(said, file=sys.stderr)
    return code


if __name__ == "__main__":
    sys.exit(main())
