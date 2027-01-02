"""A second model's check of each blocker a read holds (ADR-0013): one second_read per blocker for a pool worker of another model, every blocker kept a blocker whatever the check answers (r19), then the hosted check (ADR-0091) and its shadow checks (ADR-0097) beside it; the board and files only, no network but the hosted call in hosted_check and the shadows' local call in agent_client."""

import functools
import json
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple

from llmorch import config, decisions
from llmorch.diff_reader import diff_paths
from tasks import board as boards
from tasks import kinds, pool_budget, pr_groups, pr_hand_check, pr_hosted, pr_release, pr_rules, pr_shadow, routes
from tasks.board import CLAIMED, DONE, OPEN, STAMP, Board, TaskError, _now
from tasks.projects import PAIR_WAIT_MINUTES, Project, ProjectError, _glob, load_project

CHECK_VERSION = "bc1"
QUESTION = ("Another reviewer raised this finding as a blocker: code at this commit that is "
            "wrong. Support it only with a quote of the code that shows the failure.")
PENDING = (OPEN, CLAIMED)
HOLDS = "supported"
ANSWERED = ("supported", "refuted", "unclear")
WORKTREE = "board-verify-{head}"
MAX_EARLIER_READS = 20


def ledger_path(board: Board, project: str) -> Path:
    return pool_budget.folder(board) / f"{project}.checks.jsonl"


def ledger(board: Board, project: str) -> Dict[str, dict]:
    """The checks posted for the project, by task id; raises TaskError on a
    line that is not a check, so the pool claims nothing on a model it cannot tell."""
    path = ledger_path(board, project)
    rows: Dict[str, dict] = {}
    if not path.is_file():
        return rows
    for n, text in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        try:
            row = json.loads(text)
            if not isinstance(row["task_id"], str) or not isinstance(row["model"], str):
                raise TypeError
        except (ValueError, KeyError, TypeError):
            raise TaskError(f"{path.name} line {n} is not a check") from None
        rows[row["task_id"]] = row
    return rows


def _task(board: Board, task_id: str) -> dict:
    return json.loads((board.dir / f"{task_id}.json").read_text(encoding="utf-8"))


def finder(task: dict, finding: int) -> Tuple[Optional[str], Optional[str]]:
    """The worker and the model whose passed item raised the finding; the
    model is None when the worker named none (an MCP client)."""
    worker = (task.get("claim") or {}).get("worker")
    for attempt in task["attempts"]:
        if any(o["finding"] == finding and o["outcome"] == "passed" for o in attempt["outcomes"]):
            return worker, attempt.get("model")
    return worker, None


def verifier(spec: pool_budget.PoolSpec, model: Optional[str]) -> str:
    """The pool's other model: the strong one for a light-model blocker, the
    light one for any other, a local client's included."""
    return spec.strong if model == spec.light else spec.light


def _named(board: Board, task: dict, item: dict) -> List[str]:
    """The read's other changed files the blocker's claim names."""
    try:
        changed = diff_paths((board.dir / task["diff"]["path"]).read_text(encoding="utf-8"))
    except (OSError, KeyError, TypeError):
        return []
    unnamed = kinds.unnamed(item["claim"], changed)
    return [p for p in changed if p not in unnamed and p != item["file"]][:kinds.MAX_FILES]


def _payload(board: Board, task: dict, item: dict) -> dict:
    return {"findings": [{k: item[k] for k in ("claim", "file", "quote")}],
            "files": _named(board, task, item), "question": QUESTION}


def post(board: Board, project: str, spec: pool_budget.PoolSpec, task_id: str, finding: int,
         item: dict, caller: str) -> dict:
    """Posts the check of one blocker, held for the pool's workers, and
    appends its ledger row, which it returns."""
    task = _task(board, task_id)
    raised, number = board.source(task_id, finding)
    worker, model = finder(_task(board, raised), number)
    out = board.submit(kinds.SECOND_READ, project, task["commit"], _payload(board, task, item),
                       caller=caller, workers=[spec.prefix + "*"])
    row = {"task_id": out["task_id"], "of": task_id, "finding": finding,
           "model": verifier(spec, model), "finder": {"worker": worker, "model": model},
           "caller": caller, "check_version": CHECK_VERSION, "posted_utc": _now()}
    pool_budget.append(ledger_path(board, project), [row])
    return row


def _source(record: dict, finding: int) -> Tuple[str, int]:
    """The task that raised a finding of the read's view, and its number there."""
    tasks = {0: record["task_id"], 1: record.get("pair_task"),
             2: (record.get("full_read") or {}).get("task_id")}
    group = pr_groups.source_index(finding)
    if group is not None:
        return record["group_tasks"][group - 1], finding % pr_rules.SIDE_B
    return tasks[finding // pr_rules.SIDE_B], finding % pr_rules.SIDE_B


def _held(board: Board, proj: Project, record: dict, view: dict) -> List[dict]:
    return pr_rules.apply(board, proj, record, view, False, set())[0]["result"]["blockers"]


def due(board: Board, proj: Project, record: dict, view: dict) -> List[dict]:
    """The new blockers that hold the read under the review rules."""
    return [b for b in _held(board, proj, record, view) if pr_rules.is_new(b["finding"])]


def standing(board: Board, proj: Project, record: dict, view: dict) -> List[dict]:
    """The blockers that hold the read from an earlier head and wait for a hand check at this one
    (ADR-0167); the release reads their rows alone."""
    held = _held(board, proj, record, view)
    done = pr_hand_check.matched(pr_hand_check.read(board, proj.github, record["pr"], record["head"]), held)
    return [b for b in held if not pr_rules.is_new(b["finding"]) and b["finding"] not in done]


def _prior(board: Board, proj: Project, record: dict) -> Optional[dict]:
    """The record at the head whose standing findings a delta read judged, if one was kept."""
    head = record.get("delta_from")
    return next((r for _, r in pr_rules.pr_records(board, proj.github, record["pr"])
                 if head and r["head"] == head and "standing" in r), None)


def _matches(board: Board, record: dict, blocker: dict) -> List[Tuple[str, int]]:
    """Each read task of the record, and its number there, of a finding it made with the
    blocker's file, quote and claim."""
    ids = [record.get("task_id"), record.get("pair_task"), (record.get("full_read") or {}).get("task_id"),
           *(record.get("group_tasks") or [])]
    hits = []
    for task_id in dict.fromkeys(i for i in ids if i):
        result = board.peek(task_id).get("result") or {}
        hits += [(task_id, f["finding"]) for f in (result.get("blockers") or []) + (result.get("concerns") or [])
                 if pr_rules.is_new(f["finding"]) and all(f.get(k) == blocker[k] for k in ("file", "quote", "claim"))]
    return hits


def raiser(board: Board, proj: Project, record: dict, blocker: dict) -> Optional[Tuple[str, int]]:
    """The read task that raised a blocker of the record's view, and its number there: the
    record's own for a finding its read made; for an earlier finding a delta read judged, the read
    at an earlier head that made a finding with its file, quote and claim, followed back through
    the delta reads before it. None when no earlier record is kept or more than one finding matches."""
    if pr_rules.is_new(blocker["finding"]):
        return _source(record, blocker["finding"])
    for _ in range(MAX_EARLIER_READS):
        record = _prior(board, proj, record)
        if record is None:
            return None
        hits = _matches(board, record, blocker)
        if hits:
            return hits[0] if len(hits) == 1 else None
    return None


def _facts(board: Board, proj: Project, record: dict,
           version: str = pr_release.RELEASE_VERSION) -> Callable[[dict], pr_release.Facts]:
    """Each blocker's release facts; under rl1 a standing blocker reads the read at this head, as
    rl1 did, and no second diff."""
    reads: Dict[str, Tuple[str, Dict[str, str]]] = {}

    def read(task_id: str) -> Tuple[str, Dict[str, str]]:
        if task_id not in reads:
            diff = (board.dir / _task(board, task_id)["diff"]["path"]).read_text(encoding="utf-8")
            texts = {}
            for path in diff_paths(diff):
                try:
                    texts[path] = proj.show(record["head"], path)
                except ProjectError:
                    continue
            reads[task_id] = diff, texts
        return reads[task_id]

    def facts_of(blocker: dict) -> pr_release.Facts:
        task_id, number = _source(record, blocker["finding"])
        raised = (task_id, number) if version == pr_release.RL1 else raiser(board, proj, record, blocker)
        if raised is None:
            raise LookupError("no one read at an earlier head raised the blocker")
        source, at = board.source(*raised)
        repro = next((r["status"] for r in (record.get("repro") or {}).get("items", [])
                      if r["task_id"] == task_id and r["finding"] == number), None)
        checked = "" if version == pr_release.RL1 else read(task_id)[0]
        task = _task(board, source)
        mark = next((b.get("anchor") for b in (task.get("result") or {}).get("blockers") or []
                     if b.get("finding") == at), None)
        return pr_release.Facts(finder(task, at)[0], *read(raised[0]), repro, checked, mark)
    return facts_of


def _safety(proj: Project, record: dict, pull: dict, labeled: bool) -> bool:
    """Whether the pull request carries a safety or abi label or the project's safety label, or
    changes a file matching its safety_globs; a git failure is a safety pull request."""
    rule = proj.coordination
    try:
        if labeled or (rule and rule.safety_label and rule.safety_label in pull["labels"]):
            return True
        if not rule or not rule.safety_globs:
            return False
        names = proj.git("diff", "--no-renames", "--name-only", "-z", record["base"], record["head"])
        globs = [_glob(g) for g in rule.safety_globs]
        return any(g.fullmatch(n) for n in names.split("\0") if n for g in globs)
    except Exception:  # noqa: BLE001
        return True


def release(board: Board, proj: Project, record: dict, pull: dict, labeled: bool,
            waiting: List[dict]) -> Tuple[dict, List[dict]]:
    """ADR-0167: the record's release entry for the blockers waiting for a hand check, and the
    checks of those released; the hosted rows are the head's stored ones."""
    items = pr_release.decide(record, waiting, proj.hosted_release, _facts(board, proj, record),
                              _safety(proj, record, pull, labeled))
    return {"version": pr_release.RELEASE_VERSION, "items": items}, pr_release.checks(waiting, items)


def releaser(board: Board, proj: Project, record: dict, pull: dict, labeled: bool,
             hand_gate: bool) -> Optional[Callable[[List[dict]], Tuple[dict, List[dict]]]]:
    """The release for the hand-check gate, None unless the project names hosted_release workers,
    the hosted check is on and a blocker with no hand check waits."""
    if not (hand_gate and proj.hosted_release and config.HOSTED_CHECK):
        return None
    return functools.partial(release, board, proj, record, pull, labeled)


def _hosted_source(board: Board, proj: Project, record: dict, blocker: dict) -> Tuple[str, str]:
    return pr_hosted.material(board, proj, _task(board, _source(record, blocker["finding"])[0]))


def shadow_post(board: Board, proj: Project, record: dict, blocker: dict) -> str:
    """Posts one blocker's check held for stdio workers, outside the pool's
    ledger and under a caller no pull request rule matches (ADR-0097)."""
    task = _task(board, _source(record, blocker["finding"])[0])
    return board.submit(kinds.SECOND_READ, proj.name, task["commit"],
                        _payload(board, task, blocker), caller=f"pr-{record['pr']}-shadow",
                        workers=[pr_shadow.LUMO_WORKERS])["task_id"]


def shadow_answer(board: Board, task_id: str) -> dict:
    task = _task(board, task_id)
    return {**answer(board, {"task_id": task_id}), "created_utc": task.get("created_utc"),
            "claimed_utc": (task.get("claim") or {}).get("claimed_utc"),
            "finished_utc": task.get("finished_utc")}


def lumo(board: Board, proj: Project, record: dict) -> pr_shadow.Lumo:
    return pr_shadow.Lumo(post=lambda b: shadow_post(board, proj, record, b),
                          answer=lambda t: shadow_answer(board, t))


def shadows_after(board: Board, proj: Project, record: dict, save: Callable[[], None],
                  budget_s: float) -> None:
    """A reviewed head's shadow work (pr_shadow.after_post), within budget_s, its sends made for the project
    (routes.sending_for), the local check on the registry host whose model server the profile's lanes.json
    hosts.steps.review names it for (review_server)."""
    with routes.sending_for(proj.name):
        pr_shadow.after_post(record, functools.partial(_hosted_source, board, proj, record), save,
                             lumo(board, proj, record), budget_s=budget_s, server=review_server(proj, record))


def review_server(proj: Project, record: dict) -> Optional[Callable]:
    """pr_shadow.local_step's server for the project's profile: host_place.model_server of the review step from its
    lanes.json, the place labeled `<project> review <short head>`; None when the profile has no lanes.json."""
    from agent_tools import host_place

    lanes = proj.profile / "lanes.json" if getattr(proj, "profile", None) is not None else None
    if lanes is None or not lanes.is_file():
        return None
    label = " ".join(filter(None, (proj.name, pr_shadow.HOST_STEP, str(record.get("head") or "")[:7])))
    return lambda refused: host_place.model_server(pr_shadow.HOST_STEP, lanes, dict(os.environ), refused, label,
                                                   str(proj.root))


def _late(until_utc: str) -> bool:
    return boards._utc() >= datetime.strptime(until_utc, STAMP).replace(tzinfo=timezone.utc)


def pool(board: Board, proj: Project) -> Optional[pool_budget.PoolSpec]:
    """The project's pool, or None when it has none or it does not parse."""
    try:
        return pool_budget.pool_spec(board, proj.name)
    except ProjectError:
        return None


def _post_due(board: Board, proj: Project, record: dict, view: dict,
              spec: pool_budget.PoolSpec, entry: Optional[dict]) -> Optional[dict]:
    """The record's checks with one posted for each blocker due and not yet
    checked, the wait counted from now; None when none is due."""
    checked = {c["finding"] for c in (entry or {}).get("items", [])}
    blockers = [b for b in due(board, proj, record, view) if b["finding"] not in checked]
    if not blockers:
        return None
    wait = proj.pair.wait_minutes if proj.pair else PAIR_WAIT_MINUTES
    items = []
    for b in blockers:
        try:
            row = post(board, proj.name, spec, *_source(record, b["finding"]), b,
                       f"pr-{record['pr']}")
            items.append({"finding": b["finding"], "task_id": row["task_id"],
                          "model": row["model"]})
        except (TaskError, OSError, KeyError) as exc:
            items.append({"finding": b["finding"], "task_id": None, "why": str(exc)})
    until = (boards._utc() + timedelta(minutes=wait)).strftime(STAMP)
    return {"check_version": CHECK_VERSION, "wait_minutes": wait, "until_utc": until,
            "items": (entry or {}).get("items", []) + items, "posted": items}


def step(board: Board, proj: Project, record: dict, view: dict,
         spec: Optional[pool_budget.PoolSpec], save: Callable[[], None]) -> Optional[str]:
    """pr-watch's step for a done read before its review, the full read's
    merged in, when the pool checks blockers: post a check of each blocker
    the read holds that has none, then wait for them up to the first
    readers' wait, and past it withdraw those not answered. None when the
    review may post."""
    left = []
    if view["state"] == DONE and config.HOSTED_CHECK:
        blockers = due(board, proj, record, view)
        later = standing(board, proj, record, view) if proj.hosted_release and proj.hand_check_blockers else []
        with routes.sending_for(proj.name):
            left = pr_hosted.step(record, blockers + later,
                                  functools.partial(_hosted_source, board, proj, record), save,
                                  decided=decisions.load(proj.decisions),
                                  standing={b["finding"] for b in later})
            pr_shadow.step(record, blockers, save, lumo(board, proj, record))
    return _checks_step(board, proj, record, view, spec, save) or (
        f"waiting: hosted check of {len(left)} blockers at {record['head'][:12]}" if left else None)


def _checks_step(board: Board, proj: Project, record: dict, view: dict,
                 spec: Optional[pool_budget.PoolSpec], save: Callable[[], None]) -> Optional[str]:
    if view["state"] != DONE or spec is None or not spec.check_blockers:
        return None
    added = _post_due(board, proj, record, view, spec, record.get("checks"))
    if added is not None:
        new = added.pop("posted")
        record["checks"] = added
        save()
        posted = [c["task_id"] for c in new if c["task_id"]]
        failed = [f"finding {c['finding']}: {c['why']}" for c in new if not c["task_id"]]
        return (f"submitted: {len(posted)} checks of blockers at {record['head'][:12]}"
                + (f" ({', '.join(posted)})" if posted else "")
                + (f"; error: not posted: {'; '.join(failed)}" if failed else ""))
    entry = record.get("checks")
    if entry is None:
        return None
    pending = [c for c in entry["items"]
               if c["task_id"] and board.peek(c["task_id"])["state"] in PENDING]
    if not pending:
        return None
    if not _late(entry["until_utc"]):
        return (f"waiting: checks {', '.join(c['task_id'] for c in pending)} until "
                f"{entry['until_utc']}")
    for c in pending:
        try:
            board.withdraw(c["task_id"], f"no answer within the {entry['wait_minutes']}-minute "
                                         "wait")
        except TaskError:
            continue
    return None


def answer(board: Board, check: dict) -> dict:
    """A check's verdict, with its reason, and its file and quote when it has one."""
    if not check.get("task_id"):
        return {"task_id": None, "verdict": "not posted", "reason": check.get("why", "")}
    view = board.peek(check["task_id"])
    out = {"task_id": check["task_id"]}
    if view["state"] in PENDING:
        return {**out, "verdict": "pending", "reason": ""}
    if view["state"] != DONE:
        why = view.get("failure") or (view.get("withdrawn") or {}).get("reason") or ""
        return {**out, "verdict": view["state"], "reason": why}
    result = view["result"]
    for verdict in ANSWERED:
        if result.get(verdict):
            item = result[verdict][0]
            return {**out, "verdict": verdict, "reason": item["reason"],
                    **({"by_file": item["file"], "by_quote": item["quote"]}
                       if item.get("quote") else {})}
    if result.get("unverified"):
        return {**out, "verdict": "unverified", "reason": result["unverified"][0]["why"]}
    return {**out, "verdict": "unanswered", "reason": ""}


def apply(board: Board, proj: Project, record: dict, view: dict, labeled: bool,
          confirmed) -> Tuple[dict, dict]:
    """pr_rules.apply, then each blocker's check: every blocker stays a
    blocker whatever its check answers (r19: a model's answer may keep a
    blocker, never drop one); rows gain each check, and the result names in
    unchecked those whose check gave no verdict. While a check is open or
    claimed, the view is claimed."""
    view, rows = _apply_checks(board, proj, record, view, labeled, confirmed)
    return pr_hosted.apply(record, view, rows) if view["state"] == DONE else (view, rows)


def _apply_checks(board: Board, proj: Project, record: dict, view: dict, labeled: bool,
                  confirmed) -> Tuple[dict, dict]:
    view, rows = pr_rules.apply(board, proj, record, view, labeled, confirmed)
    items = {c["finding"]: c for c in (record.get("checks") or {}).get("items", [])}
    if view["state"] != DONE or not items:
        return view, rows
    result = view["result"]
    answers = {f: answer(board, c) for f, c in items.items()}
    pending = [a["task_id"] for a in answers.values() if a["verdict"] == "pending"]
    if pending:
        return {**view, "state": CLAIMED, "checking": pending}, rows
    checks = [{"finding": b["finding"], "file": b["file"], "quote": b["quote"], **answers[b["finding"]]}
              for b in result["blockers"] if b["finding"] in answers]
    unchecked = [c["finding"] for c in checks if c["verdict"] not in ANSWERED]
    return {**view, "result": {**result, "unchecked": unchecked}}, {**rows, "checks": checks}


def _check_line(check: dict) -> str:
    task = check["task_id"] or "(not posted)"
    if check["verdict"] == HOLDS:
        return f"holds: check {task} supported it: {check['reason']}"
    if check["verdict"] in ANSWERED:
        return (f"holds: check {task} answered {check['verdict']}, and a model's answer never drops "
                f"a blocker: {check['reason']}")
    why = f": {check['reason']}" if check["reason"] else ""
    return f"holds: check {task} gave no verdict ({check['verdict']}{why})"


def body_lines(rows: dict, line_of) -> List[str]:
    """pr_rules.body_lines, then each blocker's checks: by a second model, a
    hosted model and by hand."""
    out = pr_rules.body_lines(rows, line_of)
    if rows.get("checks"):
        out += ["", "Blockers checked by a second model (every blocker holds whatever the check "
                    "answers):", ""]
        out += [f"- `{pr_rules._where(c, line_of)}`: {_check_line(c)}" for c in rows["checks"]]
    if rows.get("hosted"):
        out += ["", "Blockers checked by a hosted model (a blocker holds unless the check refutes it "
                    "soundly):", ""]
        out += [f"- `{pr_rules._where(c, line_of)}`: {pr_hosted.line(c)}" for c in rows["hosted"]]
    if rows.get("released"):
        out += ["", "Blockers the hosted check supported, posted without a hand check (its quote "
                    "is in a changed file at this head):", ""]
        out += [f"- `{pr_rules._where(c, line_of)}`: {pr_release.line(c)}" for c in rows["released"]]
    if rows.get("hand"):
        out += ["", "Blockers checked by hand at this head (a refuted one is kept as a "
                    "concern):", ""]
        out += [f"- `{pr_rules._where(c, line_of)}`: {pr_hand_check.line(c)}"
                for c in rows["hand"]]
    return out


def _checkout(proj: Project, commit: str) -> Optional[Path]:
    """None when a checkout is at the commit, else the worktree made for it."""
    try:
        proj.checkout(commit)
        return None
    except ProjectError:
        return proj.add_worktree(commit, WORKTREE.format(head=commit[:12]))


def replay(board: Board, project: str, task_ids: List[str], caller: str) -> dict:
    """Posts the check of each blocker stored in each done large diff read,
    as the live check would (ADR-0002, Thirty-Sixth Measurement); a blocker
    the caller already checked is skipped. The checks posted, the skipped,
    and the worktrees made."""
    spec = pool_budget.pool_spec(board, project)
    proj = load_project(project, board.projects_file)
    done = {(r["of"], r["finding"]) for r in ledger(board, project).values()
            if r.get("caller") == caller}
    out: Dict[str, list] = {"checks": [], "skipped": [], "worktrees": []}
    for task_id in task_ids:
        task = _task(board, task_id)
        if task["kind"] != kinds.LARGE_DIFF_READ or task["state"] != DONE:
            raise TaskError(f"{task_id} is a {task['state']} {task['kind']}, not a done "
                            f"{kinds.LARGE_DIFF_READ}")
        made = _checkout(proj, task["commit"])
        if made:
            out["worktrees"].append(str(made))
        for b in task["result"]["blockers"]:
            if (task_id, b["finding"]) in done:
                out["skipped"].append({"of": task_id, "finding": b["finding"]})
                continue
            out["checks"].append(post(board, project, spec, task_id, b["finding"], b, caller))
    return out
