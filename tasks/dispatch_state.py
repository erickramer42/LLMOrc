"""One JSON record per dispatcher job, written whole, and the lock that guards a start."""

import contextlib
import ctypes
import hashlib
import json
import os
import re
import threading
import time
from collections import Counter
from datetime import datetime
from pathlib import Path
from typing import Callable, Iterator, List, Optional

from agent_tools import lane_status
from tasks import client_adapter, pool_live

STATES = ("running", "draft", "ready", "held", "armed", "merge-ready", "blocked", "unfinished", "question", "stopped", "lost", "failed",
          "unverified", "merged", "closed", "dropped", "stale", "reported", "batched", "done", "unreadable", "waiting")
SETTLED = ("merged", "closed", "dropped", "stale", "reported", "done")
OPEN_STATES = ("running", "draft", "ready", "held", "armed", "merge-ready", "unverified", "question", "batched", "waiting")
EFFORTS = ("low", "medium", "high", "xhigh", "max")
MODELS = ("opus", "sonnet", "haiku", "fable")
_TAG_WORDS = frozenset(("model", "effort", "and", "at", "with", *MODELS, *EFFORTS))
LOCK_WAIT_S = 30.0
REPLACE_TRIES = 20
REPLACE_WAIT_S = 0.05
AUTO_RETRIES = ("fresh", "resume")
ACCESS_DENIED = 5
BEAT_S = 60.0
BEAT_FRESH_S = 300.0
SAID_CHARS = 200
LOST = "its runner died"
NO_PID = "its runner never recorded a pid: the start that wrote the record ended before the spawn"
PIDLESS_GRACE_S = 300.0
STREAM_TAIL = 400_000
CALL_CHARS = 100
ROUND_CAP = "round_cap"
PUSHED = "relay_pushed"
_WRITING = threading.Lock()


def alive_pid(pid: int) -> bool:
    return lane_status.alive(pid)


def stamp() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def jobs_dir(state_dir: Path) -> Path:
    return state_dir / "jobs"


def record_path(state_dir: Path, rec: dict) -> Path:
    return jobs_dir(state_dir) / f"{rec['item']}-{rec['round']}.json"


def cut_intent(intent: Optional[str]) -> Optional[str]:
    """The intent sentence without the model and effort words that trail it (a roadmap line's 'opus high', 'model: sonnet, effort=low'):
    cut only when the trailing run holds both a model and an effort word, so an intent ending 'keep the bar high' stays whole."""
    if not intent:
        return intent
    words = intent.split()
    cut = len(words)
    names = set()
    while cut:
        parts = [p for p in re.split(r"[=:/,;]+", words[cut - 1].strip(".,;:()[]\"'").lower()) if p]
        if not parts or not all(p in _TAG_WORDS for p in parts):
            break
        names.update(parts)
        cut -= 1
    if not names & set(MODELS) or not names & set(EFFORTS):
        return intent
    return " ".join(words[:cut]).rstrip(" ,;:(-[/") or intent


def new_record(item_id: str, kind: str, text: str, model: str, effort: str, safety: bool, area: Optional[str],
               rnd: int = 0, intent: Optional[str] = None, report: bool = False, docs: bool = False,
               size: Optional[str] = None) -> dict:
    """A new round's record; an item's size, when its tag gives one, is kept for dispatch.plan_check's draw."""
    intent = cut_intent(intent)
    return {"item": item_id, "kind": kind, "text": text, "hash": hashlib.sha256(text.encode("utf-8")).hexdigest()[:12],
            "model": model, "effort": effort, "safety": safety, "area": area, "round": rnd,
            "branch": f"dispatch/{item_id}", "worktree": None, "runner_pid": None, "runner_start": None, "client_pid": None,
            "started": stamp(), "ended": None, "state": "running", "tokens": 0, "cache_read_tokens": 0, "cost": 0.0, "cost_est": False, "wall_min": 0.0,
            "pr": None, "head": None, "lane": None, "log": None, "reported": None, "note": None, "stop": None, "denials": 0, "first_denial": None, "denial_ids": [], "hook_timeouts": 0, "context_warn": None,
            "fault": None, "holder": None, "retry": None, "prev_worktree": None, "hand_armed": False, "rechecks": 0, "recheck_told": False,
            "waits": {}, "wait_min": 0.0, "intent": intent, "owner_armed": False, "question": None, "answer": None, "cold_wait_told": False, "cold_wait_since": None, "report": report,
            "batch": None, "base": None, "docs": docs, **({"size": size} if size else {})}


def is_docs(rec: dict) -> bool:
    """Whether the job is a docs job: its line is tagged docs or sits in area=docs, unless a fix round turned it into a code job
    (`docs_turned`: its diff was not docs-only, so it prepares, builds and verifies in full)."""
    return not rec.get("docs_turned") and (bool(rec.get("docs")) or rec.get("area") == "docs")


def write(state_dir: Path, rec: dict, sleep: Callable[[float], None] = time.sleep) -> None:
    """The record moved into place whole, through a temp file in the same folder named for the process and the thread, one
    write of the process at a time: a relay's thread (dispatch_relay.Relay._tried) writes the record its runner writes, so
    neither takes the other's temp file and the one written last holds the shared record's fields as they are then."""
    path = record_path(state_dir, rec)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(f".{os.getpid()}.{threading.get_ident()}.tmp")
    with _WRITING:
        tmp.write_text(json.dumps(dict(rec), indent=1, sort_keys=True), encoding="utf-8")
        for attempt in range(REPLACE_TRIES):
            try:
                os.replace(tmp, path)
                return
            except PermissionError:
                # trap: Windows refuses the replace while a reader has the target open
                if attempt == REPLACE_TRIES - 1:
                    raise
                sleep(REPLACE_WAIT_S)


def on_disk(state_dir: Path, rec: dict) -> Optional[dict]:
    """The record's file as it is now, or None when it is gone or does not parse."""
    try:
        now = json.loads(record_path(state_dir, rec).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return now if isinstance(now, dict) else None


MARKS = ("cap_skip", "cap_skip_why", "late_notes")


def keep_marks(state_dir: Path, rec: dict) -> dict:
    """The record with the mark `dispatch mark` set or cleared on its file since it was read, so a holder writing its own
    copy back (a runner's close) does not undo the mark."""
    now = on_disk(state_dir, rec)
    if now is not None:
        for key in MARKS:
            if key in now:
                rec[key] = now[key]
            else:
                rec.pop(key, None)
    return rec


def _later(one: Optional[str], other: Optional[str]) -> bool:
    try:
        return datetime.fromisoformat(str(one)) > datetime.fromisoformat(str(other))
    except (ValueError, TypeError):
        return False


def void(rec: dict, before: Optional[dict]) -> bool:
    """Whether the record is an ended automatic retry that began while the round it retries still ran: that round's record says
    running, or ended after the retry started. Its start rests on a wrong lost verdict; one that still runs is a live job."""
    if rec.get("retry") not in AUTO_RETRIES or before is None or rec["state"] == "running":
        return False
    return before["state"] == "running" or _later(before.get("ended"), rec.get("started"))


def unreadable_record(path: Path, why: str) -> dict:
    """The stand-in for a job record file that cannot be read: its item and round come from the file name, it counts as a live
    job (one slot, one open pull request) and its item is never queued, answered or resumed until a person fixes or removes
    the file, which is never changed here."""
    named = re.fullmatch(r"(.+)-(\d+)", path.stem)
    item, rnd = (named.group(1), int(named.group(2))) if named else (path.stem, 0)
    rec = new_record(item, "task", "", "", "", False, None, rnd)
    rec.update(state="unreadable", unreadable=str(path), note=f"its record file {path.name} cannot be read ({why}): fix or remove it")
    return rec


def read_file(path: Path) -> dict:
    """The job record the file holds, or its `unreadable` stand-in when the file cannot be read, does not parse or is not a
    job record (fail closed)."""
    try:
        rec = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return unreadable_record(path, type(exc).__name__)
    return rec if isinstance(rec, dict) and {"item", "round", "state"} <= set(rec) else unreadable_record(path, "not a job record")


def read_all(state_dir: Path) -> List[dict]:
    """Every job record, oldest start first; a void retry is skipped, and a file that cannot be read as a job record stands in
    as an `unreadable` record (read_file), so it still holds a slot and its item (fail closed)."""
    out = [read_file(path) for path in sorted(jobs_dir(state_dir).glob("*.json"))]
    by_round = {(r["item"], r["round"]): r for r in out}
    out = [r for r in out if not void(r, by_round.get((r["item"], r["round"] - 1))) and r.get("settled_under") is None]
    return sorted(out, key=lambda r: (r.get("started") or "", r["round"]))


def latest(records: List[dict], item_id: str) -> Optional[dict]:
    found = [r for r in records if r["item"] == item_id]
    return max(found, key=lambda r: r["round"]) if found else None


def latest_per_item(records: List[dict]) -> List[dict]:
    """The highest-round record of each item: a round an answer or a fix round replaced is not its state."""
    found: dict = {}
    for r in records:
        if r["item"] not in found or r["round"] >= found[r["item"]]["round"]:
            found[r["item"]] = r
    return list(found.values())


def newest(rec: dict) -> tuple:
    """The order of the records of one pull request: by start, then by round. A batch's members share a pull request and
    each counts rounds from 0, so the round alone does not order them."""
    return (rec.get("started") or "", rec["round"])


def for_pr(records: List[dict], number: int) -> Optional[dict]:
    """The pull request's newest record: its last fix round, else the task that opened it or the batch member that pushed last."""
    found = [r for r in records if r.get("pr") == number]
    return max(found, key=newest) if found else None


def latest_per_pr(records: List[dict]) -> List[dict]:
    """The newest record of each pull request, so a task round, its fix rounds and a batch's members count once."""
    found: dict = {}
    for r in records:
        if r.get("pr") and (r["pr"] not in found or newest(r) >= newest(found[r["pr"]])):
            found[r["pr"]] = r
    return list(found.values())


CAP_SKIPS = ("folded", "held")


def cap_skipped(records: List[dict]) -> set:
    """The pull requests that a record of theirs marks folded or held for merge order: max_open does not count them."""
    return {r["pr"] for r in records if r.get("pr") and r.get("cap_skip") in CAP_SKIPS}


def held_for_order(records: List[dict]) -> set:
    """The pull requests a record of theirs marks `held` for merge order (`dispatch mark --as held`), which the overlap rule
    (pr_ready.earlier_why) does not wait for; a `folded` mark is not read here. ValueError when the marks cannot be told: a
    job record file that cannot be read (its pull request is unknown) or a mark that is neither folded nor held, so the caller
    keeps the hold."""
    found = set()
    for rec in records:
        if rec.get("state") == "unreadable":
            raise ValueError(f"{rec.get('unreadable') or 'a job record file'} cannot be read, so the pull request it marks is unknown")
        mark = rec.get("cap_skip")
        if mark is None:
            continue
        if mark not in CAP_SKIPS or (mark == "held" and not isinstance(rec.get("pr"), int)):
            raise ValueError(f"the record of {rec.get('item')} has a mark that cannot be read: {mark!r} on pull request {rec.get('pr')!r}")
        if mark == "held":
            found.add(rec["pr"])
    return found


def branch_for(item_id: str, records: List[dict]) -> str:
    """The branch a new job of the item works on: dispatch/<id>, or the first dispatch/<id>-<n> (n from 2) no record has used, so
    a requeued item never starts on the branch its superseded job left."""
    used = {r.get("branch") for r in records}
    branch, n = f"dispatch/{item_id}", 1
    while branch in used:
        n += 1
        branch = f"dispatch/{item_id}-{n}"
    return branch


def tree_stem(rec: dict) -> str:
    """What a job's worktree folder is named for: its item, or the item with the -<n> of a requeued job's branch."""
    tail = str(rec.get("branch") or "").removeprefix("dispatch/")
    return tail if tail.startswith(f"{rec['item']}-") and tail[len(rec["item"]) + 1:].isdigit() else rec["item"]


def resumed(rec: dict) -> bool:
    """Whether a person's resume started the round: a reused worktree, not an answer's, a continued round's or a lost
    runner's resume."""
    return rec.get("retry") == "reuse" and not (rec.get("answer") or rec.get("continued") or rec.get("resumes"))


def carry(new: dict, rec: dict, lineage: Optional[dict] = None) -> dict:
    """A later round of the same job keeps its branch, its batch, the branch it was cut from, the trunk commit it was cut
    from (`trunk_base`, which its push guard holds, dispatch_env.guard), and the batch it left with the
    head of the earlier members' commits, and the dispatch.light_start, dispatch.multi_read, dispatch.job_lookup,
    dispatch.plan_check and dispatch.fix_model_arm arms, or an arm's absence, of `lineage` (the round before of the round's
    own item, `rec` unless a fold member's round names it; only round 0 draws one, ADR-0216, ADR-0219, ADR-0220, ADR-0241), with the sign that moved
    a fix model arm's lineage up, and the heads the runner took and tried to push on that branch (PUSHED), so a later round's
    relay admits a head an earlier round pushed."""
    new.update(branch=rec["branch"], batch=rec.get("batch"), base=rec.get("base"), docs=bool(rec.get("docs")))
    new.pop(PUSHED, None)
    if rec.get(PUSHED) and new["branch"] == rec.get("branch"):
        new[PUSHED] = list(rec[PUSHED])
    arm = rec if lineage is None else lineage
    for field in ("light_start", "multi_read", "job_lookup", "plan_check", "fix_model_arm", "fix_model_sign"):
        new.pop(field, None)
        if field in arm:
            new[field] = arm[field]
    if rec.get("urgent"):
        new["urgent"] = True
    if rec.get("release"):
        new["release"] = rec["release"]
    if rec.get("inputs"):
        new["inputs"] = list(rec["inputs"])
    if rec.get("docs_turned"):
        new["docs_turned"] = True
    if rec.get("trunk_base"):
        new["trunk_base"] = rec["trunk_base"]
    if rec.get("late_notes"):
        new["told_notes"] = list(rec["late_notes"])
    if rec.get("left_batch"):
        new.update(left_batch=rec["left_batch"], left_from=rec.get("left_from"))
    if rec.get("fold"):
        new["fold"] = rec["fold"]
    return new


def told_brief(rec: dict) -> str:
    """The brief's lines for the notes a person added while the earlier round ran (dispatch_late); empty when none."""
    notes = rec.get("told_notes") or []
    return "A person added this while the last round ran:\n" + "\n".join(f"- {n}" for n in notes) if notes else ""


def hand_over(state_dir: Path, records: List[dict], tree: str, rec: dict) -> None:
    """The worktree a batch member took from the member before it belongs to the new record only."""
    for other in records:
        if other.get("worktree") == tree and other["item"] != rec["item"]:
            other["worktree"] = None
            write(state_dir, other)


def lane_number(records: List[dict]) -> int:
    """The lowest lane number no running record holds."""
    used = {re.sub(r"\D", "", r.get("lane") or "") for r in records if r["state"] == "running"}
    return next(n for n in range(1, 1000) if f"{n}" not in used)


def counts(records: List[dict]) -> str:
    """The pilot's tallies in one line: lost, unverified and failed jobs, budget stops by kind, arms after a hand check, end rechecks."""
    fault = {k: sum(1 for r in records if r.get("fault") == k) for k in ("lost", "unverified", "failed")}
    stops: dict = {}
    for r in records:
        if r.get("stop"):
            stops[r["stop"]] = stops.get(r["stop"], 0) + 1
    said = ", ".join(f"{k} {v}" for k, v in sorted(stops.items())) or "none"
    leaned = sum(1 for r in records if r.get("by_lean"))
    lean = f"answered on the lean {leaned}; " if leaned else ""
    return (f"lost {fault['lost']}, unverified {fault['unverified']}, failed {fault['failed']}; stops: {said}; "
            f"armed after a hand check {sum(1 for r in records if r.get('hand_armed'))}; "
            f"armed by the owner {sum(1 for r in records if r.get('owner_armed'))}; "
            f"answered by a person {sum(1 for r in records if r.get('answer') and not r.get('by_lean'))}; "
            f"{lean}"
            f"rechecks {sum(r.get('rechecks') or 0 for r in records)}")


DENIAL_TARGET = 0.5
DENIAL_WINDOW = 20


def denial_line(records: List[dict], window: int = DENIAL_WINDOW, target: float = DENIAL_TARGET) -> str:
    """Denied tool calls per job in one line: over every job that ran to its end, and over the last `window` of them by start
    time, which shows whether a change to the brief or the hook rules moved the rate, then the three rule ids that refused
    most over the last `window` and the deny hook's timeouts there, counted apart; empty with no ended job."""
    ended = sorted((r for r in records if r.get("ended")), key=lambda r: r.get("started") or "")
    if not ended:
        return ""

    def rate(rows: List[dict]) -> str:
        denied = sum(r.get("denials") or 0 for r in rows)
        return f"{denied} in {len(rows)} jobs, {denied / len(rows):.2f} per job"

    last = ended[-window:]
    mark = "over" if sum(r.get("denials") or 0 for r in last) / len(last) >= target else "under"
    top = Counter(i for r in last for i in (r.get("denial_ids") or []) if isinstance(i, str)).most_common(3)
    late = sum(r.get("hook_timeouts") or 0 for r in last)
    return (f"denials: {rate(ended)}; last {len(last)}: {rate(last)} ({mark} the {target:g} target)"
            + (f"; top rules: {', '.join(f'{i} {n}' for i, n in top)}" if top else "")
            + (f"; hook timeouts {late}, not counted" if late else ""))


def refused(pid: int) -> bool:
    """Whether Windows refuses this caller the pid's process, which says some process holds the pid."""
    if os.name != "nt" or pid <= 0:
        return False
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    handle = kernel.OpenProcess(0x1000, False, pid)
    if handle:
        kernel.CloseHandle(handle)
        return False
    return ctypes.get_last_error() == ACCESS_DENIED


def beating(rec: dict, clock: Callable[[], float] = time.time) -> bool:
    """Whether the job's stream log, which its runner touches every BEAT_S from its claim to its close (dispatch_job.Beat),
    changed within BEAT_FRESH_S."""
    try:
        return clock() - os.path.getmtime(rec["log"]) <= BEAT_FRESH_S
    except (OSError, KeyError, TypeError):
        return False


def runner_alive(rec: dict, alive: Callable[[int], bool] = alive_pid,
                 start_of: Optional[Callable[[int], Optional[int]]] = None,
                 denied: Optional[Callable[[int], bool]] = None) -> bool:
    """The runner's pid runs and, when the record has its start time, is the same process (a reused pid is not); a pid this
    caller may not open counts only while the job's stream log is fresh, since a reused pid can be refused too."""
    pid = rec["runner_pid"]
    if not alive(pid):
        return (denied or refused)(pid) and beating(rec)
    began = rec.get("runner_start")
    now = (start_of or lane_status.start_time)(pid) if began else None
    return now is None or now == began


def holds(rec: dict, live_of: Callable[[dict], bool]) -> bool:
    """Whether the record holds a job slot: a running job `live_of` accepts, or a record file that cannot be read."""
    return rec["state"] == "unreadable" or (rec["state"] == "running" and live_of(rec))


def takes_slot(rec: dict) -> bool:
    """Whether a live record counts against max_jobs: every job but a report job (no build, no test, no pull request); a
    record that cannot be read counts."""
    return not (rec.get("report") is True and rec["state"] != "unreadable")


def slots_taken(records: List[dict], live_of: Callable[[dict], bool]) -> int:
    """The job slots the live records take, report jobs left out (takes_slot)."""
    return sum(1 for r in records if live_of(r) and takes_slot(r))


def live(rec: dict, alive: Callable[[int], bool] = alive_pid) -> bool:
    if rec["state"] == "unreadable":
        return True
    return rec["state"] == "running" and bool(rec.get("runner_pid")) and runner_alive(rec, alive)


def spent(rec: dict) -> bool:
    """Whether the round counts toward fix_rounds and the extra round: only a start recorded as ending before its client
    leaves it free, by `client_started` false or, on a record from before that field, a blocked end with `client_pid` present
    and null; a record running, lost, with no `client_pid` key or with any pid counts."""
    if "client_started" in rec:
        return rec["client_started"] is not False
    old_unstarted = rec.get("state") == "blocked" and bool(rec.get("ended")) and "client_pid" in rec and rec["client_pid"] is None
    return not old_unstarted


def fix_rounds_run(records: List[dict], item: str) -> int:
    """The fix rounds the item's lineage ran, whatever started them (an event, a hand check, a retry, a restart, a resume or a
    person): each spent fix record of the item id once, so a requeued item, whose old records take another id, starts at 0; a
    round that only merged the trunk (`merge_main`), went on from a fresh-context handover (`continued` is `fresh`) or stands
    for the CI wait of a job that ended at its push (`ci_round`, dispatch.end_at_push) is not counted."""
    seen = {r["round"]: r for r in records if r["item"] == item}
    return sum(1 for r in seen.values() if r["kind"] == "fix" and not r.get("config") and not r.get("merge_main")
               and r.get("continued") != "fresh" and not r.get("ci_round") and spent(r))


def resumes_run(records: List[dict], item: str) -> int:
    """The resumed rounds of the item's whole lineage, across retries and restarts, each round once."""
    return len({r["round"] for r in records if r["item"] == item and r.get("resumes")})


def runner_said(state_dir: Path, rec: dict) -> str:
    """The last line the job's runner wrote to its log, cut to SAID_CHARS: an exception's own line when it crashed; empty when
    the log is empty or gone."""
    log = state_dir / "logs" / f"{rec['item']}-{rec['round']}.runner.log"
    try:
        lines = [x.strip() for x in log.read_text(encoding="utf-8", errors="replace").splitlines() if x.strip()]
    except OSError:
        return ""
    return lines[-1][:SAID_CHARS] if lines else ""


def _call(block: dict) -> str:
    args = block.get("input") if isinstance(block.get("input"), dict) else {}
    what = " ".join(str(args.get("command") or args.get("file_path") or "").split())
    return f"{block.get('name')} {what}".strip()[:CALL_CHARS]


def stream_end(cfg: object, rec: dict) -> str:
    """Where a dead runner's stream log ends: its last event's type, the tool call still pending there, and when the log was
    last touched (the runner touches it every BEAT_S from its claim to its close); empty when the log is gone or holds no event."""
    try:
        path = Path(rec["log"])
        lines = path.read_bytes()[-STREAM_TAIL:].splitlines()
        at = datetime.fromtimestamp(path.stat().st_mtime).astimezone().isoformat(timespec="seconds")
    except (OSError, KeyError, TypeError):
        return ""
    last, pending, client = "", {}, client_adapter.of(cfg)
    for line in lines:
        event = client.event(line)
        if not isinstance(event, dict) or not event.get("type"):
            continue
        last = "/".join(str(x) for x in (event["type"], event.get("subtype")) if x)
        for block in client.blocks(event):
            if block.get("type") == "tool_use":
                pending[block.get("id")] = _call(block)
            elif block.get("type") == "tool_result":
                pending.pop(block.get("tool_use_id"), None)
    if not last:
        return ""
    call = f", pending: {list(pending.values())[-1]}" if pending else ""
    return f"its stream ends on {last}{call}, last touched {at}"


def _older(when: Optional[str], seconds: float) -> bool:
    """Whether the stamp is more than the seconds ago; a stamp that cannot be read counts as older."""
    try:
        return (datetime.now().astimezone() - datetime.fromisoformat(str(when))).total_seconds() > seconds
    except (TypeError, ValueError):
        return True


def reap_lost(cfg: object, records: List[dict], alive: Callable[[int], bool] = alive_pid) -> List[dict]:
    """Records that say running with a dead runner become lost (read once, through the OS), the runner log's last line and
    where the job's stream ends in the note, as does one with no runner pid started over PIDLESS_GRACE_S ago; returns those.
    The records are the project's (its dispatch config `cfg`: its state folder, and the adapter that reads a stream)."""
    state_dir = cfg.state_dir
    lost = []
    for rec in records:
        if rec["state"] != "running":
            continue
        if not rec.get("runner_pid") and _older(rec.get("started"), PIDLESS_GRACE_S):
            rec.update(state="lost", fault="lost", note=NO_PID, ended=stamp())
            write(state_dir, rec)
            lost.append(rec)
        elif rec.get("runner_pid") and not runner_alive(rec, alive):
            said, end = runner_said(state_dir, rec), stream_end(cfg, rec)
            note = LOST + (f"; its log ends: {said}" if said else "") + (f"; {end}" if end else "")
            rec.update(state="lost", fault="lost", note=note, ended=stamp())
            write(state_dir, rec)
            lost.append(rec)
    return lost


@contextlib.contextmanager
def start_lock(state_dir: Path, wait_s: float = LOCK_WAIT_S) -> Iterator[None]:
    """`start.lock` held only for the write of a start, by an operating-system lock the system frees when its holder
    ends, so a holder still writing its pid in, or one whose pid another process took, is never taken over. The pid
    is written in while held and emptied at the end, so an earlier version, which judges the file by that pid, waits
    for a holder and takes a file left empty (on Windows it can neither read nor remove a held file, so it waits)."""
    with os_lock(state_dir / "start.lock", wait_s, "another start is running; run again in a minute") as handle:
        handle.seek(0)
        handle.truncate()
        handle.write(str(os.getpid()).encode())
        handle.flush()
        try:
            yield
        finally:
            with contextlib.suppress(OSError):
                handle.seek(0)
                handle.truncate()


@contextlib.contextmanager
def claim_lock(state_dir: Path, wait_s: float = LOCK_WAIT_S) -> Iterator[None]:
    """`claim.lock`, held only for a read and a write of a record's runner pid: a runner's claim, and launch's write of the
    pid it spawned. Launch takes it after the spawn, under the start lock, and a runner never takes the start lock while
    holding it, so the claim never waits on the start lock."""
    with os_lock(state_dir / "claim.lock", wait_s, "another runner is claiming its record; run again in a minute"):
        yield


@contextlib.contextmanager
def os_lock(path: Path, wait_s: float, busy: str) -> Iterator:
    """The file at `path` opened and held by an operating-system lock until the block ends, waited for up to wait_s;
    TimeoutError (naming `busy`) while another handle holds it past that."""
    path.parent.mkdir(parents=True, exist_ok=True)
    deadline = time.monotonic() + wait_s
    with open(path, "a+b") as handle:
        while True:
            try:
                pool_live.flock(handle, True)
                break
            except OSError:
                if time.monotonic() > deadline:
                    raise TimeoutError(f"{path} is held: {busy}") from None
                time.sleep(0.05)
        try:
            yield handle
        finally:
            with contextlib.suppress(OSError):
                pool_live.flock(handle, False)
