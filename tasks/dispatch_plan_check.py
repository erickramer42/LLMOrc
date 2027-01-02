"""dispatch.plan_check (ADR-0241): which new items write their plan before any code, the one bounded read that checks the plan for blockers, and what the job record keeps of it."""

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

from tasks import client_adapter, dispatch_state, replace_retry
from tasks.dispatch_config import Config
from tasks.dispatch_config_reads import PreRead

FIELD = "plan_check"
RESULT = "plan_read"
FOLDER = "plan_checks"
PLAN_FILE = ".dispatch-plan.md"
SIZE = "M"
MAX_COST_USD = 1.0
TIMEOUT_S = 600.0
PLAN_CHARS = 8000
TASK_CHARS = 8000
MAX_BLOCKERS = 6
CLEAN, BLOCKERS, NO_CHECK, STARTED = "clean", "blockers", "no check", "started"
SAY = "plan check"
REPO_ROOT = Path(__file__).resolve().parent.parent
NESTED = ("CLAUDECODE", "CLAUDE_CODE_ENTRYPOINT")
NOTE = ("Before any code, write your plan to `{plan}` at the worktree's root (untracked: never commit it): your approach, "
        "the files you will touch and the tests that prove the item done. Then run `{cmd}` once from the worktree's root, "
        "giving it the shell tool's longest timeout (86400000 ms): one bounded read checks the plan against the item's text "
        "and design intent and prints the blockers it finds, or says that no check ran. Code with the blockers in hand; no "
        "check is not an approval, and either way the job goes on.")
BRIEF = """\
You check a coding job's plan before the job writes any code. The job works on the item below in this worktree, which is at
the job's base commit; you have read-only tools (Read, Glob, Grep).
Read the plan against the item's text and its design intent, and against the code where the plan names it. Report blockers
only: a step that would not do what the item asks, one that breaks what the design intent keeps true, a wrong file, a file
or test the item needs that the plan leaves out, or a done condition the plan's tests do not prove. Leave out style, taste,
wording and what the job can settle while it codes. At most {most}, the most serious first.
Answer with one JSON object and nothing else: {{"blockers": [{{"problem": "...", "fix": "..."}}]}}, an empty list when the
plan has none.

Item:
{task}

Design intent:
{intent}

Plan:
{plan}"""


def eligible(rec: dict) -> bool:
    """Whether the record may draw: a task's round 0, not a report, of size M or tagged safety."""
    return (rec.get("kind") == "task" and rec.get("round") == 0 and not rec.get("report")
            and (rec.get("size") == SIZE or bool(rec.get("safety"))))


def drawn(item: str, one_in: int) -> bool:
    """Whether the item is one of the `one_in`: the SHA-256 of `plan-check:<item>` mod `one_in` is 0, a draw of its own."""
    return int(hashlib.sha256(f"plan-check:{item}".encode()).hexdigest(), 16) % one_in == 0


def arm(cfg: Config, rec: dict) -> Optional[bool]:
    """The item's arm, drawn into an eligible new job's record when the key is on and the record has none yet: True (the
    plan and its check first) or False (as before). A later round keeps what dispatch_state.carry copied from its lineage.
    None, and nothing written, with the key off, for an item that is not eligible, or under dispatch.run_in, whose clone
    cannot run the check on the host."""
    key = getattr(cfg, FIELD, None)
    if FIELD not in rec and eligible(rec) and key is not None and not getattr(cfg, "run_in", None):
        rec[FIELD] = drawn(rec["item"], key.one_in)
    return rec.get(FIELD)


def command(cfg: Config, rec: dict, python: str = sys.executable) -> str:
    """The shell line the job runs once its plan is written: the dispatcher's own copy of the check, whatever the folder it
    runs in holds, since -P keeps the working folder (the job's worktree, a copy of `tasks` on llmorch's own items) off
    sys.path and PYTHONPATH puts this checkout's root there instead."""
    argv = " ".join(shlex.quote(x) for x in (
        Path(python).as_posix(), "-P", "-m", "tasks.dispatch_plan_check", "--project", cfg.project,
        "--projects-file", Path(cfg.projects_file).as_posix(), "--item", rec["item"], "--round", str(rec["round"]),
        "--plan", PLAN_FILE))
    return f"PYTHONPATH={shlex.quote(REPO_ROOT.as_posix())} {argv}"


def note(cfg: Config, rec: dict) -> str:
    """The brief's lines for an armed task round 0; none for any other round."""
    if rec.get(FIELD) is not True or rec.get("kind") != "task" or rec.get("round") != 0:
        return ""
    return NOTE.format(plan=PLAN_FILE, cmd=command(cfg, rec))


def path(cfg: Config, item: str) -> Path:
    return cfg.state_dir / FOLDER / f"{item}.json"


def load(cfg: Config, item: str) -> Optional[dict]:
    """The item's kept check, or None when there is none or it does not parse."""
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


def _one(text: object) -> str:
    return " ".join(str(text).split())


def parse(text: str) -> Tuple[List[dict], int]:
    """The blockers of the answer, each with a problem (the fix may be empty), the first MAX_BLOCKERS of them, and how many
    were dropped; ValueError when the answer holds no blockers list."""
    from tasks import dispatch_preread
    obj = dispatch_preread.answer(text)
    if not isinstance(obj, dict) or not isinstance(obj.get("blockers"), list):
        raise ValueError(f"no blockers object: {text[:200]!r}")
    keep = [{"problem": _one(b["problem"]), "fix": _one(b.get("fix") or "")} for b in obj["blockers"]
            if isinstance(b, dict) and isinstance(b.get("problem"), str) and b["problem"].strip()]
    return keep[:MAX_BLOCKERS], len(obj["blockers"]) - len(keep[:MAX_BLOCKERS])


def _none(out: dict, why: str, started: Optional[float] = None, cost: float = 0.0) -> dict:
    mins = 0.0 if started is None else round((time.monotonic() - started) / 60.0, 2)
    return {**out, "verdict": NO_CHECK, "why": _one(why)[:200], "cost": round(cost, 4), "min": mins}


def read(cfg: Config, rec: dict, plan: str, tree: Path, run: Callable = subprocess.run,
         client: Optional[Callable] = None) -> dict:
    """The one read of the plan in the job's worktree, under MAX_COST_USD and TIMEOUT_S, by pre_read's model: clean, the
    blockers, or no check (the read refused, failed, timed out or gave no answer), never an approval it did not give."""
    from tasks import dispatch_env, dispatch_preread
    model = (cfg.pre_read or PreRead()).model
    out = {"model": model, "at": dispatch_state.stamp(), "item": rec["item"], "round": rec["round"],
           "plan": plan[:PLAN_CHARS], "blockers": [], "dropped": 0, "cost": 0.0, "min": 0.0}
    if not cfg.settings_flag:
        return _none(out, "dispatch.settings_flag is not set, so the read cannot be confined")
    started, cost, adapter = time.monotonic(), 0.0, client_adapter.of(cfg)
    try:
        folder = cfg.state_dir / FOLDER / f"{rec['item']}.run"
        folder.mkdir(parents=True, exist_ok=True)
        settings = dispatch_env.read_settings(cfg, folder, run)
        cmd = dispatch_preread.argv(cfg, PreRead(model=model, max_cost_usd=MAX_COST_USD), settings, "", tree)
        prompt = BRIEF.format(most=MAX_BLOCKERS, task=(rec.get("text") or "")[:TASK_CHARS],
                              intent=rec.get("intent") or "(none given)", plan=plan[:PLAN_CHARS])
        obj = dispatch_preread.reader(cfg, client)(cmd, prompt, tree, TIMEOUT_S)
        cost = adapter.cost(obj)
        if not adapter.succeeded(obj):
            return _none(out, f"the client said: {str(obj.get('result'))[:200]}", started, cost)
        wrong = adapter.not_ran(obj, model)
        if wrong:
            return _none(out, wrong, started, cost)
        found, dropped = parse(adapter.text(obj))
    except subprocess.TimeoutExpired:
        return _none(out, f"the read ran past {TIMEOUT_S:g} s", started, cost)
    except Exception as exc:  # noqa: BLE001 - a read that cannot run is no check, never a stop
        return _none(out, f"{type(exc).__name__}: {exc}", started, cost)
    mins = round((time.monotonic() - started) / 60.0, 2)
    return {**out, "verdict": BLOCKERS if found else CLEAN, "blockers": found, "dropped": dropped, "cost": round(cost, 4),
            "min": mins}


def message(got: dict) -> str:
    """The job's words on a kept check."""
    if got.get("verdict") == BLOCKERS:
        lines = [f"{SAY}: a {got.get('model')} read of your plan names {len(got['blockers'])} blocker(s). Check each against "
                 "the item and the code, change the plan where it holds, and say in the pull request body which you left and why."]
        return "\n".join(lines + [f"{i}. {b['problem']}" + (f" Fix: {b['fix']}" if b.get("fix") else "")
                                  for i, b in enumerate(got["blockers"], 1)])
    if got.get("verdict") == CLEAN:
        return f"{SAY}: a {got.get('model')} read of your plan names no blocker; go on with it."
    return (f"{SAY}: no check ran ({got.get('why') or 'it did not end'}); that is not an approval: go on with your plan as "
            "you judge it.")


def check(cfg: Config, item: str, rnd: int, plan: Path, tree: Path, run: Callable = subprocess.run,
          client: Optional[Callable] = None) -> str:
    """The check of an armed round's plan, made once: a round that has one gets it again, a started one that did not end is
    no check; a round not armed, or whose record is gone, reads nothing; a missing or empty plan file reads nothing and
    keeps nothing, so the job can write it and run again. The item's file holds a STARTED mark while the read runs."""
    had = load(cfg, item)
    if had is not None and had.get("round") == rnd:
        return message(had) + " (this round's check, made once)"
    rec = dispatch_state.on_disk(cfg.state_dir, {"item": item, "round": rnd})
    if rec is None or rec.get(FIELD) is not True:
        return f"{SAY}: {item} round {rnd} is not in the plan check's arm, so nothing is read"
    try:
        text = plan.read_text(encoding="utf-8", errors="replace").strip()
    except OSError:
        text = ""
    if not text:
        return f"{SAY}: no plan in {plan.name}: write it there first, then run this again"
    _keep(cfg, item, {**_none({"item": item, "round": rnd, "plan": text[:PLAN_CHARS], "at": dispatch_state.stamp()},
                               "started: the check ended before the read did"), "verdict": STARTED})
    got = read(cfg, rec, text, tree, run, client)
    _keep(cfg, item, got)
    return message(got)


def fields(cfg: Config, rec: dict) -> dict:
    """The round's `plan_read` change for an armed task round 0 whose record holds none yet: the kept check of this round,
    a started one that did not end as no check, and no check when the job ran none."""
    if rec.get(FIELD) is not True or rec.get("kind") != "task" or rec.get("round") != 0 or rec.get(RESULT):
        return {}
    got = load(cfg, rec["item"])
    if not got or got.get("round") != rec["round"]:
        return {RESULT: _none({"item": rec["item"], "round": rec["round"], "plan": "", "blockers": []}, "the job ran no check")}
    if got.get("verdict") == STARTED:
        got = {**got, "verdict": NO_CHECK}
    return {RESULT: got}


def main(argv: Optional[List[str]] = None) -> int:
    """The job's run of its check in the worktree it is started in; it exits 0 whatever happens, so it never stops the job."""
    p = argparse.ArgumentParser(prog="python -m tasks.dispatch_plan_check")
    p.add_argument("--project", required=True)
    p.add_argument("--projects-file", required=True)
    p.add_argument("--item", required=True)
    p.add_argument("--round", type=int, required=True)
    p.add_argument("--plan", default=PLAN_FILE)
    args = p.parse_args(argv)
    for name in NESTED:
        os.environ.pop(name, None)
    try:
        from tasks import dispatch_config
        cfg = dispatch_config.load(args.project, Path(args.projects_file))
        said = check(cfg, args.item, args.round, Path(args.plan), Path.cwd())
    except Exception as exc:  # noqa: BLE001 - the check never stops the job
        said = message({"verdict": NO_CHECK, "why": f"{type(exc).__name__}: {exc}"[:200]})
    print(said)
    return 0


if __name__ == "__main__":
    sys.exit(main())
