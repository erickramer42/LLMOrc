"""A coordinator's save before a restart (ADR-0206): the Stop hook's ask past the size, `coord saved`'s confirm and the check that the save still holds; no model."""

import hashlib
import json
import os
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Callable, Optional

from agent_tools import schedule_os
from tasks import context_warn
from tasks.board import records_dir
from tasks.coord_restart_config import RECORD_ENV  # noqa: F401

SAVED = re.compile(r"\bcoord\s+saved\b")
TALK = ("user", "assistant")
AGENT_ORIGINS = ("peer", "task-notification")
AGAIN = "an agent's line came after the save"
OWNER_ASK = r"prepare\s+(?:to|for)\s+(?:a\s+)?(?:clear|restart)\b"
GREETINGS = ("hi", "hey", "hello", "ok", "okay", "please")
TAIL_WORDS = 4


def is_owner_ask(words: str, name: str = "") -> bool:
    """Whether a message is the request itself: after an optional greeting or the coordinator's name (GREETINGS, name)
    its words start with OWNER_ASK and at most TAIL_WORDS words follow, so a start text that names the phrase, a quoted
    phrase and a denied one ("don't prepare to restart yet") ask nothing."""
    leads = "|".join(re.escape(w) for w in (*GREETINGS, *([name] if name else [])))
    found = re.match(rf"\s*(?:(?:{leads})\b[\s,:;!.-]*)*{OWNER_ASK}(.*)", words, re.IGNORECASE | re.DOTALL)
    return bool(found) and len(re.findall(r"\w+", found.group(1))) <= TAIL_WORDS


class SaveError(Exception):
    """The save cannot be confirmed or does not hold; the message names why and the fix."""


def session_path(record: Path) -> Path:
    """The file beside the coordinator's record where the SessionStart hook writes its session, so the hook and
    `lane open`'s pid write never write the same file."""
    record = Path(record)
    return record.with_name(record.stem + ".session.json")


def load_record(record: Path) -> dict:
    """The record `coord open` wrote with the session the hook wrote beside it."""
    return {**read_json(Path(record)), **read_json(session_path(record))}


def own_session(pid, table: Optional[dict] = None, me: Optional[int] = None) -> bool:
    """Whether pid (the one lane_session wrote) is this process or one of its ancestors."""
    from agent_tools import push_notice
    from tasks import dispatch_detach

    me = os.getpid() if me is None else me
    known = push_notice.process_table() if table is None else table
    return isinstance(pid, int) and pid > 0 and (
        pid == me or pid in dispatch_detach.ancestors({k: v[0] for k, v in known.items()}, me))


def take_session(record: dict, session: dict, data: dict, owns: Callable = own_session) -> Optional[dict]:
    """The session file a SessionStart writes, None to leave it: only under the recorded pid, and once a session is
    written only on a clear (its own /clear), so a client the coordinator starts, which inherits LLMORCH_COORD_RECORD and
    starts as `startup`, never takes the record."""
    sid, where = data.get("session_id"), data.get("transcript_path")
    if not (isinstance(sid, str) and sid and isinstance(where, str) and where) or not owns(record.get("pid")):
        return None
    if session.get("session_id") and data.get("source") != "clear":
        return None
    return {"session_id": sid, "transcript_path": where}


def save_path(project: str, coordinator: str) -> Path:
    return records_dir() / "coord" / f"{schedule_os.slug(project)}-{schedule_os.slug(coordinator)}-save.json"


def read_json(path: Path) -> dict:
    try:
        found = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return found if isinstance(found, dict) else {}


def write_json(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    spare = path.with_name(path.name + ".tmp")
    spare.write_text(json.dumps(data, indent=1), encoding="utf-8")
    os.replace(spare, path)


def digest(path: Optional[Path]) -> Optional[str]:
    """The file's sha256, None when there is no file or it cannot be read."""
    try:
        return hashlib.sha256(Path(path).read_bytes()).hexdigest() if path else None
    except OSError:
        return None


def now_utc() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


DAY = timedelta(days=1)
NEVER = datetime.max.replace(tzinfo=timezone.utc)


def done_path(project: str, coordinator: str) -> Path:
    """The restarts' times (coord_run writes it after each restart) and the confirm of the save the last one carried."""
    return records_dir() / "coord" / f"{schedule_os.slug(project)}-{schedule_os.slug(coordinator)}-done.json"


def _when(text) -> Optional[datetime]:
    try:
        return datetime.strptime(str(text), "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def cap_free_at(stamps, now: datetime, cap: int) -> Optional[datetime]:
    """None while fewer than cap (max_per_day) restarts fall in the day before now; else the time enough of them have
    left the day for one more to run (NEVER when cap is 0)."""
    recent = sorted(t for t in (_when(s) for s in stamps or []) if t and now - t < DAY)
    if len(recent) < cap:
        return None
    return NEVER if cap <= 0 else recent[len(recent) - cap] + DAY


def cap_line(rule, free: datetime) -> str:
    """The one line at the cap: no save is asked and the restart waits for the local time the oldest restart leaves
    the day, or for a clear by hand."""
    cfg = rule.restart
    until = ("until a person raises max_per_day" if free == NEVER else
             f"until {free.astimezone().strftime('%m-%d %H:%M')} local time, when the oldest leaves the day,")
    return (f"{rule.coordinator} is past {cfg.context_tokens:,} tokens and had {cfg.max_per_day} restarts in the last "
            f"day (max_per_day): no save is asked and no line is held; the restart waits {until} or for a /clear by hand")


def session_of(record: dict) -> Path:
    """The transcript the record's session writes; raises SaveError when the record lacks session_id or
    transcript_path, or the transcript is not there, which refuses the save and the restart."""
    sid, where = record.get("session_id"), record.get("transcript_path")
    if not isinstance(sid, str) or not sid or not isinstance(where, str) or not where:
        raise SaveError("the coordinator's record has no session_id or transcript_path: open the coordinator with "
                        "`coord open`, whose SessionStart hook writes both")
    if not Path(where).is_file():
        raise SaveError(f"the record's transcript {where} does not exist")
    return Path(where)


def entries(path: Path) -> list:
    """The transcript's rows; raises SaveError when it cannot be read or a line does not parse."""
    try:
        lines = Path(path).read_text(encoding="utf-8").splitlines()
        rows = [json.loads(x) for x in lines if x.strip()]
    except (OSError, ValueError) as exc:
        raise SaveError(f"the transcript {path} cannot be read: {exc}") from None
    if not all(isinstance(r, dict) for r in rows):
        raise SaveError(f"the transcript {path} has a row that is not an object")
    return rows


def _blocks(row: dict) -> list:
    message = row.get("message") if isinstance(row.get("message"), dict) else {}
    content = message.get("content")
    return [b for b in content if isinstance(b, dict)] if isinstance(content, list) else []


def _calls(row: dict) -> list:
    return [b for b in _blocks(row) if b.get("type") == "tool_use"]


def is_confirm(block: dict) -> bool:
    """Whether a tool_use block is a shell call running `coord saved`."""
    words = block.get("input", {}).get("command") if isinstance(block.get("input"), dict) else None
    return isinstance(words, str) and bool(SAVED.search(words))


def _message_id(row: dict):
    message = row.get("message") if isinstance(row.get("message"), dict) else {}
    return message.get("id") or row.get("uuid")


def _talk(rows: list) -> list:
    return [r for r in rows if r.get("type") in TALK and not r.get("isSidechain")]


def confirm_mark(rows: list) -> str:
    """The uuid of the transcript's last entry before the running confirm: the newest `coord saved` call with no result
    yet, the entries of its own message skipped; raises SaveError when there is none."""
    answered = {b.get("tool_use_id") for r in rows for b in _blocks(r) if b.get("type") == "tool_result"}
    for at in range(len(rows) - 1, -1, -1):
        row = rows[at]
        if row.get("type") == "assistant" and any(is_confirm(c) and c.get("id") not in answered for c in _calls(row)):
            mid = _message_id(row)
            while at > 0 and rows[at - 1].get("type") == "assistant" and _message_id(rows[at - 1]) == mid:
                at -= 1
            before = [r.get("uuid") for r in rows[:at] if isinstance(r.get("uuid"), str)]
            if before:
                return before[-1]
            break
    raise SaveError("no running `coord saved` call in the coordinator's transcript: run it from the coordinator's session")


def from_agent(row: dict) -> bool:
    """Whether a user entry came from an agent: its origin's kind is a peer's message or a task notification. An
    entry whose origin cannot be read counts as the owner's."""
    origin = row.get("origin")
    return isinstance(origin, dict) and origin.get("kind") in AGENT_ORIGINS


def messages(rows: list) -> list:
    """The main thread's user entries that are messages, not tool results."""
    return [r for r in rows if r.get("type") == "user" and not r.get("isSidechain")
            and not any(b.get("type") == "tool_result" for b in _blocks(r))]


def message_text(row: dict) -> str:
    """A message's words: its content as text, or its text blocks joined."""
    content = (row.get("message") or {}).get("content") if isinstance(row.get("message"), dict) else None
    if isinstance(content, list):
        content = " ".join(str(b.get("text") or "") for b in content if isinstance(b, dict) and b.get("type") == "text")
    return content if isinstance(content, str) else ""


def owner_request(path: Path, name: str = "") -> Optional[str]:
    """The uuid of the owner's last message when it is the request to prepare to clear or to restart (is_owner_ask, the
    coordinator's name as `name`), else None. A meta or tag row (`<...>`, a notice or a slash command) and a row that names `coord saved` (the hook's
    own ask fed back) are not the owner's words and are passed over. Read from the end; None when the transcript
    cannot be read or a line does not parse, as an unread request is no request and the size ask goes on."""
    try:
        lines = Path(path).read_text(encoding="utf-8").splitlines()
    except OSError:
        return None
    for line in reversed(lines):
        if not line.strip():
            continue
        try:
            row = json.loads(line)
        except ValueError:
            return None
        if not isinstance(row, dict) or not messages([row]) or from_agent(row):
            continue
        words = message_text(row)
        if row.get("isMeta") or words.lstrip().startswith("<") or SAVED.search(words):
            continue
        uuid = row.get("uuid")
        return uuid if is_owner_ask(words, name) and isinstance(uuid, str) and uuid else None
    return None


def tail_problem(rows: list, mark: str) -> Optional[str]:
    """None when, after the entry `mark`, the transcript holds nothing but the confirm's call, its result and one
    closing reply (rows that are not user or assistant talk are not counted), or when agents' lines came after the
    confirm's result and every reply since has no tool call (the session did nothing with them: late_lines carries
    them to the fresh session); else what it holds: a message from the owner (or of an origin that cannot be read)
    names itself, and an agent's line the session acted on starts AGAIN, which asks for the save again instead of
    dropping it."""
    at = next((i for i, r in enumerate(rows) if r.get("uuid") == mark), None)
    if at is None:
        return "the save's recorded entry is not in the transcript"
    said = messages(rows[at + 1:])
    if any(not from_agent(r) for r in said):
        return "a message from the owner, or one whose origin cannot be read, came after the save"
    tail = _talk(rows[at + 1:])
    if not said:
        return _shape(tail)
    why, after = _confirm_part(tail)
    if why is None and not any(_calls(r) for r in after if r.get("type") == "assistant"):
        return None
    return f"{AGAIN} and the session acted on it: ask for the save again"


def late_lines(rows: list, mark: str) -> list:
    """The words of each agent's line after the entry `mark`, oldest first: what a save that still holds carries to
    the fresh session's start text."""
    at = next((i for i, r in enumerate(rows) if r.get("uuid") == mark), None)
    return [] if at is None else [message_text(r) for r in messages(rows[at + 1:]) if from_agent(r)]


def _confirm_part(tail: list) -> tuple:
    """(None, the talk after them) when the tail starts with the confirm's call alone and its result, else (why, [])."""
    call_rows = []
    while tail and tail[0].get("type") == "assistant" and (not call_rows or _message_id(tail[0]) == _message_id(call_rows[0])):
        call_rows.append(tail.pop(0))
    calls = [c for r in call_rows for c in _calls(r)]
    if len(calls) != 1 or not is_confirm(calls[0]):
        return "after the save the transcript does not hold the confirm's call alone", []
    results = [b for b in _blocks(tail[0]) if b.get("type") == "tool_result"] if tail else []
    if not tail or tail[0].get("type") != "user" or [b.get("tool_use_id") for b in results] != [calls[0].get("id")]:
        return "after the confirm's call the transcript does not hold its result", []
    return None, tail[1:]


def _shape(tail: list) -> Optional[str]:
    why, reply = _confirm_part(tail)
    if why:
        return why
    if not reply or any(r.get("type") != "assistant" or _calls(r) or _message_id(r) != _message_id(reply[0]) for r in reply):
        return "after the confirm's result the transcript holds more than one closing reply, or none"
    return None


def notes_file(proj, config: Callable) -> Optional[Path]:
    """The notes file start.notes names (ADR-0122), None when there is none."""
    cfg = config(proj.root, proj)
    return Path(proj.root) / cfg["notes"] if cfg.get("notes") else None


def board_file(rule) -> Path:
    return Path(rule.state_dir) / rule.board_file


def ask_reason(project: str, owner: bool = False) -> str:
    why = ("the owner asked for a restart, which runs as soon as this turn ends" if owner else
           "this coordinator is past its context size and restarts once it is idle")
    return ("prepare to clear: " + why + ". Write the notes section (start.notes under start.section) and the board: every open question to the owner with its full "
            "text and context, and every piece of running work (dispatch jobs, CI waiters, measurements, background "
            "runs), each with how to find it. Then run `python -m agent_tools coord saved --project " + project +
            " --question \"<text and context>\" ... --running \"<item and how to find it>\" ...` and end the turn "
            "with the one reply it prints; nothing else in between.")


def again_reason(project: str) -> str:
    return ("prepare to clear, again: an agent's line came after your save, and this coordinator still restarts once "
            "it is idle. Put what that line brought into the notes section and the board (leave them as they are when "
            "it brought nothing to keep), then run `python -m agent_tools coord saved --project " + project +
            " --question \"<text and context>\" ... --running \"<item and how to find it>\" ...` with every open "
            "question and running item again, and end the turn with the one reply it prints; nothing else in between.")


def log_path(project: str, coordinator: str) -> Path:
    return records_dir() / "coord" / f"{schedule_os.slug(project)}-{schedule_os.slug(coordinator)}-log.jsonl"


TRIGGERS = ("hook", "run", "sweep")


def context_size(record: dict) -> Optional[int]:
    """The record's session's context tokens (the last message's size), None when its transcript cannot be read or holds
    no assistant message yet (advance hands back size 0 for both, which is no context size)."""
    try:
        return context_warn.advance(session_of(record))[2]["size"] or None
    except (SaveError, OSError, KeyError, TypeError):
        return None


def log(project: str, coordinator: str, event: str, trigger: str, reason: str = "", confirmed_utc: Optional[str] = None,
        tokens: Optional[int] = None, when: Callable = now_utc, **fields) -> None:
    """One JSON line per event of a coordinator's restart: asked, held back (an ask that waits while work runs), capped, saved, stale, refused, held, dropped, cleared (a /clear by hand ended the save's session) and restarted (and
    a refused request's retry, and a notifier hold that failed to open), as {utc, confirmed_utc (the save's confirm,
    null before one), trigger (hook, run or sweep), event, reason, tokens (the session's context at the event)} and the
    event's own fields, so a trial counts them. A line that cannot be written is left out: it never stops a restart or
    a session."""
    try:
        line = {"utc": when(), "confirmed_utc": confirmed_utc, "trigger": trigger, "event": event, "reason": reason,
                "tokens": tokens, **fields}
        where = log_path(project, coordinator)
        where.parent.mkdir(parents=True, exist_ok=True)
        with open(where, "a", encoding="utf-8") as out:
            out.write(json.dumps(line, default=str) + "\n")
    except Exception:  # trap: a log that cannot be written (a full disk, a locked file, a field json cannot hold) stops nothing
        pass


def closing_reply(cfg, owner: bool = False, wait: Optional[int] = None) -> str:
    """The one reply after a confirmed save, naming the wait that applies: none on the owner's word (owner), else wait
    (coord_checks.first_wait), by default the longer of idle_s and input_idle_s. Input idle does not see a person
    typing over SSH, so the reply tells that person when the session restarts and that a message keeps it: a user
    entry after the confirm makes the save stale."""
    if owner:
        return ("Saved. This session restarts as soon as this turn ends, as the owner asked; any message to it cancels "
                "this restart.")
    wait = max(cfg.idle_s, cfg.input_idle_s) if wait is None else wait
    return f"Saved. This session restarts once it has been idle for {wait} s; any message to it cancels this restart."


def _parsed_rows(path: Path) -> list:
    """The transcript's object rows, a line that does not parse (a torn write) left out; raises SaveError when the
    file cannot be read."""
    try:
        lines = Path(path).read_text(encoding="utf-8").splitlines()
    except OSError as exc:
        raise SaveError(f"the transcript {path} cannot be read: {exc}") from None
    rows = []
    for line in filter(str.strip, lines):
        try:
            rows.append(json.loads(line))
        except ValueError:
            continue
    return [r for r in rows if isinstance(r, dict)]


def _running(transcript: Path) -> Optional[str]:
    """A helper or a background command of the session that still runs (coord_checks.still_running), or a reading
    that cannot be made, either of which holds the ask back; None when neither runs. A torn line is left out of this
    read, so it holds no ask back; the restart's own check still refuses on it."""
    from agent_tools import coord_checks

    try:
        return coord_checks.still_running(_parsed_rows(transcript))
    except (SaveError, coord_checks.Unread) as exc:
        return f"a helper or a background command cannot be read: {exc}"


HELD_BACK = "held_back"


def _held_back(transcript: Path, fresh: dict, save: dict, note: Callable) -> Optional[tuple]:
    """None when nothing runs; else (None, the save record to write) for a Stop whose ask waits (_running). Each
    reason is logged once as a `held back` line, kept in the save record as held_back, not at each Stop."""
    why = _running(transcript)
    if why is None:
        return None
    if fresh.get(HELD_BACK) != why:
        fresh = {**fresh, HELD_BACK: why}
        note("held back", why, fresh.get("confirmed_utc"))
    return None, None if fresh == save else fresh


def _owner_ask(proj, transcript: Path, request: str, fresh: dict, save: dict, digests: Callable, when: Callable,
               note: Callable) -> tuple:
    """The ask on the owner's word, once per message (owner_uuid), outside max_asks and max_per_day: the save is marked
    `owner`, whose restart runs as soon as the turn ends; none while a helper or a background command runs."""
    if held := _held_back(transcript, fresh, save, note):
        return held
    notes, board = digests()
    fresh = {k: v for k, v in fresh.items() if k not in ("confirmed_utc", "again", "reasks", HELD_BACK)}
    fresh.update(owner=True, owner_uuid=request, crossing_asked=True, asked_utc=when(), notes_at_ask=notes,
                 board_at_ask=board)
    note("asked", "the owner asked for a restart", save.get("confirmed_utc"), again=False, owner=True,
         asks=fresh.get("asks", 0), reasks=0)
    return ask_reason(proj.name, owner=True), fresh


def on_stop(proj, rule, data: dict, record: dict, save: dict, digests: Callable, tell: Callable, pause: Callable,
            when: Callable = now_utc) -> tuple:
    """(the block reason or None, the save record to write or None) for one Stop: one ask per crossing of
    context_tokens, none under min_turns, while stop_hook_active or while the session's confirmed save holds (one that
    no longer holds is dropped, so the next Stop asks again), and past max_asks a person is told once instead: tell
    returns whether the line went out, and one that did not is tried again on the next Stop. A save that holds but for
    an agent's line after it (AGAIN) is asked for again at once, outside max_asks, at most max_reasks times; past that
    it is dropped as a stale one is. At max_per_day (cap_free_at) nothing is asked, a confirmed save is dropped, as
    no restart could carry it out, and a person is told once per free time (cap_line); the next Stop after that time
    asks as before. No size or ask count confirms a save: only `coord saved` does, and the restart runs only on a
    confirmed save that holds. The owner's word (owner_request) asks once, at any size (_owner_ask); no ask goes out
    while a helper or a background command runs (_held_back)."""
    cfg = rule.restart
    if cfg is None or data.get("stop_hook_active"):
        return None, None
    try:
        transcript = session_of(record)
    except SaveError:
        return None, None
    request = owner_request(transcript, rule.coordinator)
    turns, _, read = context_warn.advance(transcript)
    sid = record["session_id"]
    fresh = dict(save) if save.get("session_id") == sid else {"session_id": sid, "asks": 0}

    def note(event: str, reason: str, stamp=None, **more) -> None:
        log(proj.name, rule.coordinator, event, "hook", reason, stamp, read["size"], when, **more)

    if request and request != fresh.get("owner_uuid") and turns >= cfg.min_turns:
        return _owner_ask(proj, transcript, request, fresh, save, digests, when, note)
    owner = bool(fresh.get("owner") and fresh.get("confirmed_utc"))
    if read["size"] < cfg.context_tokens and not owner:
        return None, ({**fresh, "crossing_asked": False} if fresh.get("crossing_asked") else None)

    free = None if owner else cap_free_at(read_json(done_path(proj.name, rule.coordinator)).get("utc"),
                                          datetime.now(timezone.utc), cfg.max_per_day)
    if free is not None:
        out = {k: v for k, v in fresh.items() if k not in ("confirmed_utc", "again")}
        out["crossing_asked"] = False
        until = "never" if free == NEVER else free.strftime("%Y-%m-%dT%H:%M:%SZ")
        if out.get("cap_told") != until and tell(f"coord-cap-{sid}-{until}", cap_line(rule, free)):
            out["cap_told"] = until
            note("capped", f"{cfg.max_per_day} restarts in the last day, max_per_day", fresh.get("confirmed_utc"),
                 free_utc=until)
        return None, None if out == save else out
    if fresh.get("confirmed_utc"):
        why = holds(fresh, record, digests, pause)
        if why is None:
            return None, None if fresh == save else fresh
        stamp = fresh["confirmed_utc"]
        if why.startswith(AGAIN) and fresh.get("reasks", 0) < cfg.max_reasks:
            if held := _held_back(transcript, fresh, save, note):
                return held
            fresh = {k: v for k, v in fresh.items() if k not in ("confirmed_utc", HELD_BACK)}
            notes, board = digests()
            fresh.update(reasks=fresh.get("reasks", 0) + 1, again=True, crossing_asked=True, asked_utc=when(),
                         notes_at_ask=notes, board_at_ask=board)
            note("asked", why, stamp, again=True, asks=fresh.get("asks", 0), reasks=fresh["reasks"])
            return again_reason(proj.name), fresh
        fresh = {k: v for k, v in fresh.items() if k not in ("confirmed_utc", "owner")}
        note("stale", why, stamp, reasks=fresh.get("reasks", 0))
        return None, {**fresh, "crossing_asked": False}
    if turns < cfg.min_turns or fresh.get("crossing_asked"):
        return None, None if fresh == save else fresh
    if fresh.get("asks", 0) >= cfg.max_asks:
        if fresh.get("told_asks"):
            return None, None
        if not tell(f"coord-asks-{sid}", f"{rule.coordinator} was asked to save {fresh['asks']} times past "
                                         f"{cfg.context_tokens:,} tokens and holds no confirmed save: nothing is "
                                         "restarted"):
            return None, None if fresh == save else fresh
        return None, {**fresh, "told_asks": True}
    if held := _held_back(transcript, fresh, save, note):
        return held
    notes, board = digests()
    fresh = {k: v for k, v in fresh.items() if k not in ("again", "reasks", "owner", HELD_BACK)}
    fresh.update(asks=fresh.get("asks", 0) + 1, crossing_asked=True, asked_utc=when(), notes_at_ask=notes,
                 board_at_ask=board)
    note("asked", f"context {read['size']:,} tokens, past {cfg.context_tokens:,}", again=False, asks=fresh["asks"],
         reasks=0)
    return ask_reason(proj.name), fresh


def confirm(proj, rule, record: dict, save: dict, digests: Callable, pause: Callable, questions: list,
            running: list, when: Callable = now_utc) -> dict:
    """The save record `coord saved` writes; raises SaveError naming the fix when the ask is missing, the notes or the
    board did not change since it (after an ask again, which an agent's line made, they may stay as they were),
    `start --pause` names something or the confirm's call is not in the transcript."""
    if rule.restart is None:
        raise SaveError("coordination.restart is not set for this project: nothing restarts, so there is nothing to save")
    rows = entries(session_of(record))
    if save.get("session_id") != record["session_id"] or not save.get("asked_utc"):
        raise SaveError("no ask to confirm for this session: `coord saved` answers the Stop hook's \"prepare to clear\"")
    notes, board = digests()
    for name, now, then in (("notes file", notes, save.get("notes_at_ask")), ("board", board, save.get("board_at_ask"))):
        if now is None:
            raise SaveError(f"the {name} cannot be read: set start.notes and start.section, and keep the board in place")
        if now == then and not save.get("again"):
            raise SaveError(f"the {name} did not change since the ask: write it, then run `coord saved` again")
    left = pause()
    if left:
        raise SaveError("`start --pause` names what the notes do not: " + "; ".join(left))
    return {**save, "confirmed_utc": when(), "after_uuid": confirm_mark(rows), "notes_hash": notes, "board_hash": board,
            "questions": list(questions), "running": list(running)}


def holds(save: dict, record: dict, digests: Callable, pause: Callable) -> Optional[str]:
    """None while the save holds: confirmed for the record's session, after its recorded uuid the transcript holds only
    the confirm's call, its result and one closing reply, both hashes match and `start --pause` names nothing; else why."""
    try:
        rows = entries(session_of(record))
    except SaveError as exc:
        return str(exc)
    if not save.get("confirmed_utc") or save.get("session_id") != record.get("session_id"):
        return "no confirmed save for this session"
    why = tail_problem(rows, save.get("after_uuid"))
    if why:
        return why
    notes, board = digests()
    if (notes, board) != (save.get("notes_hash"), save.get("board_hash")):
        return "the notes file or the board changed since the save"
    left = pause()
    return "`start --pause` names: " + "; ".join(left) if left else None
