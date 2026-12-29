"""The task board's record states and what a record shows: its view, list row and claim bundle."""

import re
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import List, Optional

from llmorch.diff_reader import diff_paths
from tasks import kinds
from tasks.projects import worker_matches

OPEN, CLAIMED, DONE, FAILED, WITHDRAWN = "open", "claimed", "done", "failed", "withdrawn"
FINISHED = (DONE, FAILED, WITHDRAWN)
CLAIM_WORKTREE = "board-claim-{head}"
POSTED_BY_PR = re.compile(r"pr-(\d+)")
SHADOW_CALLER = re.compile(r"shadow-pr-\d+|pr-\d+-shadow|pr-shadow-\d+")
STAMP = "%Y-%m-%dT%H:%M:%SZ"
AGING_MINUTES = 240
RETRY = ("Fix or drop each rejected item and call submit_result again with those items only; "
         "items that passed stand.")


class TaskError(ValueError):
    """A request the board refuses; the message says why."""


def _since(stamp: Optional[str]) -> Optional[str]:
    if not stamp:
        return None
    try:
        return datetime.strptime(stamp.strip(), STAMP).strftime(STAMP)
    except ValueError:
        raise TaskError(f"finished_since {stamp!r} is not UTC as YYYY-MM-DDTHH:MM:SSZ") from None


def _finished_utc(task: dict) -> Optional[str]:
    """When the task finished; a record from before b12 has no finished_utc,
    so its withdrawal, lapse or last answer stands in."""
    if task["state"] not in FINISHED:
        return None
    if task.get("withdrawn"):
        return task["withdrawn"]["withdrawn_utc"]
    claim = task["claim"] or {}
    last = task["attempts"][-1]["submitted_utc"] if task["attempts"] else None
    return task.get("finished_utc") or claim.get("expired_utc") or last or task["created_utc"]


def _holds_row(task: dict) -> dict:
    row = {"workers": task["workers"]} if task.get("workers") else {}
    if task.get("pair"):
        row["side"] = task["pair"]["side"]
    if task.get("part"):
        row["part"] = f"{task['part']['number']} of {task['part']['of']} of {task['part']['read']}"
    return row


def _claims_row(task: dict) -> dict:
    row = {"worker": task["claim"]["worker"]} if task["claim"] else {}
    if task.get("claims"):
        row["expired_claims"] = len(task["claims"])
        row["orphaned_claims"] = sum(1 for c in task["claims"] if c.get("orphaned"))
    return row


def _patterns(workers) -> Optional[List[str]]:
    out = [w.strip() for w in workers or [] if isinstance(w, str) and w.strip()]
    return out or None


def _claim_order(task: dict, now: datetime) -> tuple:
    """Pull request reads first, with every other task posted AGING_MINUTES
    or more before now, and among them a task posted ahead (a carried
    approval's resolution read, ADR-0095); then by age, a split read's parts
    at its own age and in order (ADR-0050)."""
    part = task.get("part") or {}
    posted = part.get("posted_utc") or task["created_utc"]
    first = POSTED_BY_PR.fullmatch(task["caller"]) is not None or _aged(posted, now)
    return (not first, not task.get("ahead"), posted, part.get("number", 0), task["task_id"])


def _aged(posted: str, now: datetime, minutes: int = AGING_MINUTES) -> bool:
    """Whether posted, a UTC stamp, is minutes or more before now; a stamp
    that does not parse never ages."""
    try:
        then = datetime.strptime(posted, STAMP).replace(tzinfo=timezone.utc)
    except (TypeError, ValueError):
        return False
    return now - then >= timedelta(minutes=minutes)


def _stale_read(task: dict, now: datetime, minutes: int) -> bool:
    """Whether the task is an open pull request read, not a part or a pair's
    side, posted minutes or more ago, that no pool claim has yet taken as
    stale (ADR-0050)."""
    return (task["state"] == OPEN and POSTED_BY_PR.fullmatch(task["caller"]) is not None
            and not task.get("pair") and not task.get("part") and not task.get("split")
            and not any("stale_minutes" in f for f in task.get("fallbacks") or [])
            and _aged(task["created_utc"], now, minutes))


def _may_claim(task: dict, worker: str) -> bool:
    patterns = task.get("workers")
    return not patterns or any(worker_matches(worker, p) for p in patterns)


def _notes(task: dict, latest: str = "") -> str:
    """Every attempt's note, then latest, each once, one per line."""
    notes = [a.get("note", "").strip() for a in task["attempts"]] + [latest.strip()]
    return "\n".join(dict.fromkeys(n for n in notes if n))


def _diff_stats(diff: dict) -> dict:
    return {k: diff[k] for k in ("base", "changed_lines", "changed_files")}


def _spec(task: dict) -> dict:
    """The task's kind at the version it was posted under."""
    return kinds.spec(task["kind"], task.get("kind_version"))


def changed_files(task: dict, directory: Path) -> List[str]:
    """The changed files the claim listed, in the diff's order."""
    if not task.get("diff"):
        return []
    listed = {f["path"] for f in task["claim"]["files"]}
    text = (directory / task["diff"]["path"]).read_text(encoding="utf-8")
    return [p for p in diff_paths(text) if p in listed]


def _bundle(task: dict, directory: Path) -> dict:
    kind = _spec(task)
    facts = task["claim"].get("facts") if kind.get("facts") else None
    bundle = {"task_id": task["task_id"], "kind": task["kind"], "kind_version": kind["version"],
              "instructions": kind["instructions"] + (kinds.FACTS_PARAGRAPH if facts else "")
              + (kinds.NO_COMMENTS if task.get("comments") == "forbidden" else ""), "commit": task["commit"],
              "checkout": task["claim"]["checkout"]}
    if task.get("diff"):
        bundle["diff"] = {"read_from": str(directory / task["diff"]["path"]),
                          **_diff_stats(task["diff"])}
    if facts:
        bundle["facts"] = {"read_from": str(directory / facts["path"]), "lines": facts["lines"]}
    if kind.get("prefill"):
        bundle["note"] = kinds.prefill(changed_files(task, directory))
    shared = (task.get("part") or {}).get("shared") or []
    indexed = set((task.get("context") or {}).get("files") or [])
    bundle["files"] = [{**f, "context": True} if f["path"] in indexed else f
                       for f in task["claim"]["files"] if f["path"] not in shared]
    if shared:
        bundle["shared"] = [f for f in task["claim"]["files"] if f["path"] in shared]
    if "findings" in task["payload"]:
        bundle["findings"] = [{"index": i, **f}
                              for i, f in enumerate(task["payload"]["findings"])]
    if task["payload"].get("whole"):
        bundle["whole"] = task["payload"]["whole"]
    if task["payload"].get("elsewhere"):
        bundle["elsewhere"] = task["payload"]["elsewhere"]
    if (task.get("context") or {}).get("names"):
        bundle["index_context"] = task["context"]["names"]
    if task.get("part"):
        bundle["part"] = {k: task["part"][k] for k in ("number", "of", "read")}
    if task["payload"].get("earlier"):
        bundle["earlier"] = [{"index": i, **f} for i, f in enumerate(task["payload"]["earlier"])]
    if task["payload"].get("replies"):
        bundle["replies"] = task["payload"]["replies"]
    rejected = _rejected(task["attempts"][-1]) if task["attempts"] else []
    bundle.update({"question": task["payload"]["question"], "attempt": len(task["attempts"]) + 1,
                   "rejected": rejected})
    if rejected:
        bundle["retry_instructions"] = RETRY
    return bundle


def _rejected(attempt: dict) -> List[dict]:
    """The attempt's rejected outcomes, each with the item as sent when it
    answered one, under the number the board gave it if it gave it one: an
    item's outcome sits at the item's place in the answer, and a note's or
    the whole answer's rejection after them or alone."""
    sent = attempt["items"] if isinstance(attempt["items"], list) else []
    out = []
    for place, o in enumerate(attempt["outcomes"]):
        if o["outcome"] == "rejected":
            row = {"finding": o["finding"], "why": o["why"]}
            if place < len(sent):
                row["item"] = ({**sent[place], "finding": o["finding"]} if o.get("numbered")
                               else sent[place])
            out.append(row)
    return out


def _view(task: dict) -> dict:
    """What a submitter gets back: the state, and once done, only the items
    whose quotes were checked, the unclear ones, and what failed."""
    view = {"task_id": task["task_id"], "kind": task["kind"], "state": task["state"],
            "commit": task["commit"], "kind_version": task["kind_version"],
            "judge_version": task["judge_version"]}
    if task.get("workers"):
        view["workers"] = task["workers"]
    if task.get("diff"):
        view["diff"] = _diff_stats(task["diff"])
    if task["claim"]:
        view["worker"] = task["claim"]["worker"]
        if task["claim"].get("expired_utc"):
            view["claim_expired_utc"] = task["claim"]["expired_utc"]
    if task.get("claims"):
        view["expired_claims"] = [{k: c[k] for k in ("worker", "claimed_utc", "expired_utc")}
                                  for c in task["claims"]]
    if task.get("withdrawn_claims"):
        view["withdrawn_claims"] = [{k: c[k] for k in ("worker", "claimed_utc", "withdrawn_utc",
                                                       "reason")}
                                    for c in task["withdrawn_claims"]]
    if task.get("superseded_claims"):
        view["superseded_claims"] = [{k: c.get(k) for k in ("worker", "claimed_utc", "code",
                                                            "superseded_utc")}
                                     for c in task["superseded_claims"]]
    if task["state"] == DONE:
        view["result"] = task["result"]
    if task["state"] in FINISHED:
        view["finished_utc"] = _finished_utc(task)
    if task["failure"]:
        view["failure"] = task["failure"]
    if task.get("withdrawn"):
        view["withdrawn"] = task["withdrawn"]
    if task.get("pair"):
        view["pair"] = task["pair"]
    if task.get("fallbacks"):
        view["fallbacks"] = task["fallbacks"]
    if task["claim"] and task["claim"]["missing"]:
        view["missing_files"] = task["claim"]["missing"]
    return view
