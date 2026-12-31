"""One review list per head and one fix round per pull request from its blockers, behind dispatch.one_list (ADR-0211, ADR-0215)."""

from datetime import datetime, timedelta
from pathlib import Path
from typing import Callable, List, NamedTuple, Optional

from tasks import dispatch_cause, dispatch_hand_read, dispatch_preread, dispatch_safety_read, dispatch_state
from tasks.dispatch_config import Config, DispatchError, HandRead, PreRead, SafetyRead
from tasks.dispatch_hub import HubError

BY = dispatch_cause.LIST_BY
CONCERNS_BY = "concerns only"
FOLDER = "read_lists"
GRACE_MIN = 5
SETTLE_MIN = 5
COORDINATOR = "coordinator"
BLOCKER, CONCERN = dispatch_preread.BLOCKER, dispatch_preread.CONCERN
SEALED = ("a headless hand read is kept at this head, sealed: its findings go into the round's note but are shown here only "
          "once the coordinator's findings are recorded (`dispatch hand-read-record`)")
Tell = Callable[[str, str], str]
Fix = Callable[[str], str]


class Listing(NamedTuple):
    """A head's list: `entries` (one per file:line, each with every reader that named the place and its severity, blocker or
    concern), `readers` (who named any), `notes` (what is left out and why)."""
    entries: List[dict]
    readers: List[str]
    notes: List[str]


def blockers(listing: Listing) -> List[dict]:
    return [e for e in listing.entries if e["severity"] == BLOCKER]


def concerns(listing: Listing) -> List[dict]:
    return [e for e in listing.entries if e["severity"] != BLOCKER]


def sent_path(cfg: Config, pr: int, head: str) -> Path:
    """The record that a round (or a told list, or concerns alone) was taken from the head's list: one file per head."""
    return cfg.state_dir / FOLDER / f"pr-{pr}" / f"{head[:12]}.json"


def sent(cfg: Config, pr: int, head: str) -> dict:
    return dispatch_hand_read._load(sent_path(cfg, pr, head))


def _words(text: object) -> str:
    return " ".join(str(text).split())


def _severity(raw: object, hand: bool) -> str:
    """A finding's severity as blocker or concern: a hand read's or the coordinator's minor finding and a pre-read's concern
    are concerns; anything else (serious, blocker, a cold read's finding, none given) is a blocker."""
    return CONCERN if raw == (dispatch_hand_read.MINOR if hand else CONCERN) else BLOCKER


def _items(reader: str, found: object, key: str, hand: bool = False, cold: bool = False) -> List[dict]:
    """A reader's well-formed findings as (reader, file, line, problem, fix, severity), a cold read's (`cold`) a blocker
    whatever severity it carries; one without a file, a line from 1 and a problem is left out."""
    out = []
    for f in found if isinstance(found, list) else []:
        f = f if isinstance(f, dict) else {}
        line = f.get("line")
        if not (isinstance(f.get("file"), str) and f["file"].strip() and isinstance(line, int) and not isinstance(line, bool)
                and line >= 1 and _words(f.get(key) or "")):
            continue
        out.append({"reader": reader, "file": f["file"].strip().replace("\\", "/").lstrip("/"), "line": line,
                    "problem": _words(f[key]), "fix": _words(f.get("fix") or ""), "severity": BLOCKER if cold else _severity(f.get("severity"), hand)})
    return out


def merged(items: List[dict]) -> List[dict]:
    """The items as one entry per (file, line), the readers of a place all named, its problems and fixes joined when they differ
    (a repeat of the same words once), a blocker when any reader called it one; the blockers first, then in the order read."""
    places: dict = {}
    for it in items:
        e = places.setdefault((it["file"], it["line"]), {"file": it["file"], "line": it["line"], "readers": [], "problems": [],
                                                           "fixes": [], "severity": CONCERN})
        if it["reader"] not in e["readers"]:
            e["readers"].append(it["reader"])
        for key, text in (("problems", it["problem"]), ("fixes", it["fix"])):
            if text and text.lower() not in [t.lower() for t in e[key]]:
                e[key].append(text)
        if it["severity"] == BLOCKER:
            e["severity"] = BLOCKER
    rows = [{"file": e["file"], "line": e["line"], "readers": e["readers"], "problem": " / ".join(e["problems"]),
             "fix": " / ".join(e["fixes"]), "severity": e["severity"]} for e in places.values()]
    return sorted(rows, key=lambda r: r["severity"] != BLOCKER)


def gather(cfg: Config, rec: dict, pr: int, head: str, sealed: bool = True) -> Listing:
    """The list at the head, from the four records: the coordinator's findings, the headless hand read, the pre-read on the job
    record, and a safety pull request's cold read. A sealed headless read (no coordinator's findings yet, ADR-0202) is in the
    list a round takes; with `sealed` false, for a person's view, it is left out and the notes say so. A read of another head
    is not in it."""
    mine = dispatch_hand_read._load(dispatch_hand_read.read_path(cfg, pr, head))
    theirs = dispatch_hand_read._load(dispatch_hand_read.coordinator_path(cfg, pr, head))
    pre = rec.get("pre_read") or {}
    cold = dispatch_safety_read.marker(cfg, pr, head) or {}
    items, notes = [], []
    if theirs.get("head") == head:
        items += _items(COORDINATOR, theirs.get("findings"), "claim", hand=True)
    if mine.get("head") == head and mine.get("state") == dispatch_hand_read.DONE:
        if theirs or sealed:
            items += _items(f"headless read ({mine.get('model')})", mine.get("findings"), "claim", hand=True)
        else:
            notes.append(SEALED)
    if pre.get("head") == head and pre.get("state") == dispatch_preread.FINDINGS:
        items += _items(f"pre-read ({pre.get('model')})", pre.get("findings"), "problem")
    if cold.get("head") == head and cold.get("state") == dispatch_safety_read.DONE:
        items += _items(f"cold read ({cold.get('model')})", cold.get("findings"), "problem", cold=True)
    entries = merged(items)
    return Listing(entries, list(dict.fromkeys(r for e in entries for r in e["readers"])), notes)


def _age_over(stamp: object, minutes: float, now: datetime) -> bool:
    """Whether a read's start time is further back than `minutes`; an unreadable time is over."""
    try:
        at = datetime.fromisoformat(str(stamp))
    except ValueError:
        return True
    return now - (at if at.tzinfo else at.astimezone()) > timedelta(minutes=minutes)


def pending(cfg: Config, rec: dict, pr: int, head: str, now: Optional[datetime] = None) -> List[str]:
    """The reads due at the head that have not ended: a headless read running in a live process, a pre-read the client's outage
    held, a cold read marked running, each only until its client's time limit (and GRACE_MIN) has passed since it began; a read
    that failed, was skipped, ended with no process, or outlived its limit has ended for this purpose."""
    now = now or datetime.now().astimezone()
    hand, pre, cold_cfg = cfg.hand_read or HandRead(), cfg.pre_read or PreRead(), cfg.safety_read or SafetyRead()
    out = []
    mine = dispatch_hand_read._load(dispatch_hand_read.read_path(cfg, pr, head))
    if (mine.get("head") == head and mine.get("state") == dispatch_hand_read.RUNNING and mine.get("pid")
            and dispatch_state.alive_pid(int(mine["pid"])) and not _age_over(mine.get("at"), hand.timeout_min + GRACE_MIN, now)):
        out.append("the headless hand read")
    got = rec.get("pre_read") or {}
    if got.get("head") == head and got.get("state") == dispatch_preread.UNAVAILABLE and not _age_over(got.get("at"), pre.timeout_min + GRACE_MIN, now):
        out.append("the pre-read, which the client's outage held")
    cold = dispatch_safety_read.marker(cfg, pr, head) or {}
    if cold.get("head") == head and cold.get("state") in (dispatch_safety_read.RUNNING, dispatch_safety_read.UNAVAILABLE) \
            and not _age_over(cold.get("at"), cold_cfg.timeout_min + GRACE_MIN, now):
        out.append("the safety cold read")
    return out


def row(i: int, e: dict) -> str:
    return (f"{i}. {e['file']}:{e['line']} ({', '.join(e['readers'])}): {e['problem']}" + (f" Fix: {e['fix']}" if e["fix"] else ""))


def note(listing: Listing, pr: int, head: str, waiting: Optional[List[str]] = None) -> str:
    """The fix note of the list's blockers: a head line naming the readers, then a row per blocker while the note stays within
    `dispatch fix --note`'s limit, what did not fit counted. brief_pr is imported here, not at the top: through tasks.board it
    brings llmorch.anchor into the MCP server's imports, which main_pull.RESTART_FILES does not list."""
    from agent_tools import brief_pr
    found = blockers(listing)
    readers = list(dict.fromkeys(r for e in found for r in e["readers"]))
    out = [f"The reads of this pull request at {head[:7]} name {len(found)} blocker(s), from {', '.join(readers)}. "
           "Check each against the code, fix the ones that hold, and say in the pull request body which you left and why. "
           "This is the pull request's one round from its reads; a second read checks only your fix commits."
           + (f" Not read yet: {', '.join(waiting)}." if waiting else "")]
    for i, e in enumerate(found, 1):
        line = row(i, e)
        room = brief_pr.NOTE_LIMIT - len("\n".join(out)) - 1
        if len(line) > room:
            more = f"and {len(found) - i + 1} more: `dispatch read-list {pr} --head {head[:7]}`"
            if len(more) <= room:
                out.append(more)
            elif i == 1:
                out.append(line[:room])
            break
        out.append(line)
    return "\n".join(out)


def concern_line(listing: Listing, pr: int, head: str) -> str:
    """The list's concerns as one follow-up line: no round, no hold."""
    found = concerns(listing)
    return (f"#{pr} at {head[:7]}: {len(found)} concern(s), filed as follow-ups (no fix round, no hold): "
            + " | ".join(f"{e['file']}:{e['line']} {e['problem']}" for e in found))[:1500]


def _claim(cfg: Config, rec: dict, pr: int, head: str, by: str, listing: Listing, round_: bool) -> bool:
    return dispatch_hand_read._claim(sent_path(cfg, pr, head), {"pr": pr, "head": head, "item": rec.get("item"), "by": by,
                                                                 "at": dispatch_state.stamp(), "round": round_,
                                                                 "findings": len(listing.entries), "readers": listing.readers,
                                                                 "blockers": blockers(listing), "concerns": concerns(listing)})


def earlier_round(cfg: Config, pr: int, head: str, safety: bool = False) -> Optional[str]:
    """The head whose list a round already took on this pull request (a list record of another head marked `round`, or one
    from before the mark with findings), else None: one round per pull request comes from its reads. On a safety pull request
    (`safety`) a record from before the mark by the list is its told list, never a round, so it does not count."""
    for path in sorted((cfg.state_dir / FOLDER / f"pr-{pr}").glob("*.json")):
        got = dispatch_hand_read._load(path)
        taken = got["round"] if "round" in got else bool(got.get("findings")) and not (safety and got.get("by") == BY)
        if got.get("head") != head and taken and got.get("by") != CONCERNS_BY:
            return str(got.get("head") or path.stem)
    return None


def _file_concerns(cfg: Config, fresh: dict, listing: Listing, tell: Tell) -> str:
    """The concerns told once to report_to as follow-ups; the words said, empty with none. A failed tell is said, not raised:
    the concerns stay on the list record, where `read-list` shows them."""
    if not concerns(listing):
        return ""
    try:
        tell(f"dispatch:{fresh['item']}:{fresh['round']}:read-concerns:{fresh['head'][:7]}", concern_line(listing, fresh["pr"], fresh["head"]))
    except (DispatchError, HubError, OSError, ValueError) as exc:
        return f"; {len(concerns(listing))} concern(s) kept on the list, not told: {_words(exc)}"
    return f"; {len(concerns(listing))} concern(s) filed as follow-ups"


def _send(cfg: Config, fresh: dict, listing: Listing, fix: Fix, tell: Tell, earlier: Optional[str]) -> str:
    """The blockers sent: as a fix round's note, or as one line to report_to for a safety pull request (its rounds a person's to
    start) and for one whose one round from its reads was taken at an earlier head."""
    pr, head = fresh["pr"], fresh["head"]
    text = note(listing, pr, head)
    if fresh.get("safety"):
        return tell(f"dispatch:{fresh['item']}:{fresh['round']}:{BY}:{head[:7]}",
                    f"{fresh['item']} #{pr} is a safety pull request, so no fix round starts: for its hand check. {text}")
    if earlier:
        return tell(f"dispatch:{fresh['item']}:{fresh['round']}:{BY}:{head[:7]}",
                    f"{fresh['item']} #{pr} had its one fix round from its reads at {earlier[:7]}, so no second one starts: "
                    f"for its hand check. {text}")
    return fix(text)


def post(cfg: Config, rec: dict, fix: Fix, tell: Tell, head_now: Optional[Callable[[], str]] = None,
         now: Optional[datetime] = None) -> Optional[str]:
    """The head's list taken once, when every read due at the head has ended (`pending` is empty): its blockers as one fix note
    through `fix` (dispatch fix --note, its round started by `read-list`), or as one line to report_to through `tell` for a
    safety pull request and for one that had its round from an earlier head's list; its concerns told once as follow-ups,
    starting nothing. A list of concerns alone starts no round. The record is taken from disk; nothing is sent for a pull
    request no longer open, a head with no finding, a list taken already, or a head that is no longer the pull request's
    (`head_now`, its live head). The claim is an exclusive create, so two senders never both send, and a send that failed
    gives it back. The line said, or None when there was nothing to send."""
    if not cfg.one_list:
        return None
    fresh = dispatch_state.on_disk(cfg.state_dir, rec)
    pr, head = (fresh or {}).get("pr"), (fresh or {}).get("head")
    if fresh is None or not pr or not head or fresh["state"] not in dispatch_preread.OPEN:
        return None
    listing = gather(cfg, fresh, pr, head)
    if not listing.entries or sent(cfg, pr, head):
        return None
    waits = pending(cfg, fresh, pr, head, now)
    if waits:
        return f"the list at {head[:7]} waits for {', '.join(waits)}"
    if head_now is not None:
        try:
            live = head_now()
        except (HubError, DispatchError, OSError, ValueError, KeyError) as exc:
            return f"not posted: the head of #{pr} could not be read: {_words(exc)}"
        if live != head:
            return f"not posted: #{pr} moved on to {str(live)[:7]}, so the list at {head[:7]} is old"
    found, earlier = blockers(listing), earlier_round(cfg, pr, head, bool(fresh.get("safety")))
    rounds = bool(found) and not fresh.get("safety") and not earlier
    if not _claim(cfg, fresh, pr, head, BY if found else CONCERNS_BY, listing, rounds):
        return None
    worked = not found
    try:
        said = _send(cfg, fresh, listing, fix, tell, earlier) if found else f"no blocker at {head[:7]}, so no fix round and no second read"
        worked = True
    except (DispatchError, HubError, OSError, ValueError) as exc:
        return f"not posted: {_words(exc)}"
    finally:
        if not worked:
            sent_path(cfg, pr, head).unlink(missing_ok=True)
    said = _words(said) + _file_concerns(cfg, fresh, listing, tell)
    dispatch_hand_read._write(sent_path(cfg, pr, head), {**sent(cfg, pr, head), "post": said[:300]})
    return said


def carried(cfg: Config, rec: dict, now: Optional[datetime] = None) -> dict:
    """The record field of a red or conflict round that carries the head's blockers as they stand, `read_list`: the note of the
    blockers there now, saying which reads are not in yet. {} with the key off, no blocker at the head, or a round taken from
    an earlier head's list."""
    pr, head = rec.get("pr"), rec.get("head")
    if not (cfg.one_list and pr and head) or earlier_round(cfg, pr, head, bool(rec.get("safety"))):
        return {}
    listing = gather(cfg, rec, pr, head)
    return {"read_list": note(listing, pr, head, pending(cfg, rec, pr, head, now))} if blockers(listing) else {}


def taking(cfg: Config, rec: dict, listed: dict, scope: dict) -> dict:
    """A new fix round's fields from the head's list: the carried note (`listed`), and `list_head`, the head the list was read
    at, when the round takes it (carried, or started by `read-list`), which its second read checks the fix commits from."""
    takes = cfg.one_list and rec.get("head") and (listed or scope.get("started_by") == BY)
    return {**listed, "list_head": rec["head"]} if takes else dict(listed)


def keep_carried(cfg: Config, rec: dict, by: str) -> None:
    """Marks the head's list as handed to the round that carried it, so no second round starts from it; once per head."""
    pr, head = rec.get("pr"), rec.get("head")
    if cfg.one_list and pr and head:
        _claim(cfg, rec, pr, head, by, gather(cfg, rec, pr, head), True)


def sweep(cfg: Config, say: Callable[[str], None], post_one: Callable[[int], Optional[str]],
          now: Optional[datetime] = None) -> None:
    """With the start lock free: the list of each open job pull request whose round ended SETTLE_MIN or more ago, sent when
    its reads have ended: a read that outlived its time limit or whose process is gone no longer holds it, so a round does not
    wait for a read for good. A round that ended less ago is its own runner's, which sends after its reads."""
    if not cfg.one_list:
        return
    now = now or datetime.now().astimezone()
    for rec in dispatch_state.latest_per_item(dispatch_state.read_all(cfg.state_dir)):
        if (rec.get("pr") and rec.get("head") and rec["state"] in dispatch_preread.OPEN and rec.get("ended")
                and _age_over(rec["ended"], SETTLE_MIN, now)):
            said = post_one(rec["pr"])
            if said:
                say(f"{rec['item']} #{rec['pr']}: {said}")


def _head_of(cfg: Config, rec: dict, pr: int, head: Optional[str], say: Callable[[str], None]) -> Optional[str]:
    """The full head a prefix names among the heads the pull request has a record at, else the job record's; None, said, when
    the prefix fits none or more than one."""
    if not head:
        return str(rec["head"])
    known = {str(rec["head"]), *(str((a or b)["head"]) for a, b in dispatch_hand_read.records(cfg) if (a or b).get("pr") == pr)}
    found = [h for h in known if h.startswith(head.lower())]
    if len(found) != 1:
        say(f"#{pr}: {head} fits {len(found)} heads it has a record at: name more of it" if found else f"#{pr}: no record at {head[:12]}")
        return None
    return found[0]


def command(cfg: Config, pr: int, head: Optional[str], say: Callable[[str], None], now: Optional[datetime] = None) -> int:
    """`dispatch read-list <pr> [--head <sha>]`: the one list at a head (the job record's, else the start of a head a hand read
    has a record at), its blockers and its concerns (the follow-ups) each with its readers, file:line and fix, what is left
    out (a sealed headless read) or not read yet, and whether a round was started from it; 0 when a list is shown, 1 when the
    pull request has no job record or no head."""
    if pr < 1:
        raise DispatchError("read-list takes a pull request number")
    rec = dispatch_state.for_pr(dispatch_state.read_all(cfg.state_dir), pr)
    if rec is None or not rec.get("head"):
        say(f"#{pr}: no job record with a head holds it, no list")
        return 1
    head = _head_of(cfg, rec, pr, head, say)
    if head is None:
        return 1
    listing = gather(cfg, rec, pr, head, sealed=False)
    waits = pending(cfg, rec, pr, head, now)
    say(f"#{pr} at {head[:7]}: {len(blockers(listing))} blocker(s), {len(concerns(listing))} concern(s)"
        + (f" from {', '.join(listing.readers)}" if listing.readers else ""))
    for label, found in (("blockers", blockers(listing)), ("concerns (follow-ups, no round)", concerns(listing))):
        if found:
            say(f"  {label}:")
            for i, e in enumerate(found, 1):
                say(f"    {row(i, e)}")
    for line in listing.notes:
        say(f"  left out: {line}")
    if waits:
        say(f"  waiting for: {', '.join(waits)}")
    done = sent(cfg, pr, head)
    if done:
        say(f"  sent {done.get('at')} ({done.get('by')}): {done.get('post') or 'a round took it as it stood'}")
    return 0
