"""What a job's pull request is after its client exits: the draft check, the safety check, arming and disarming, all read from GitHub."""

import json
import re
import subprocess
from datetime import datetime
from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple

from agent_tools import person_review, review
from tasks import (
    ci_read,
    dispatch_acts,
    dispatch_cold,
    dispatch_env,
    dispatch_hold,
    dispatch_job,
    dispatch_paths,
    dispatch_preread,
    dispatch_state,
    post_text,
    pr_check_pass,
    pr_hand_check,
    pr_review,
    pr_sweep_hold,
    text_stand_in,
)
from tasks.board import Board, records_dir
from tasks.dispatch_config import Config
from tasks.dispatch_hub import FAILING, Hub, HubError, Pull, latest_checks
from tasks.dispatch_job import BODY_FILE
from tasks.projects import _glob, load_project
from tasks.stop_writes import WritesStopped

DESIGN = re.compile(r"(?m)^\s*(?:\*\*)?Design intent:(?:\*\*)?\s*\S")
COLD = re.compile(r"(?im)^\s*(?:[-*]\s*)?(?:\*\*)?cold[- ]read(?:\*\*)?:\s*\S")
TROUBLE = ("conflict", "red", "held")
FAULTS = ("lost", "failed", "unverified")
ITEMS_QUOTED = 3
CLAIM_CHARS = 90
UNREAD = (review.ReviewError, OSError, ValueError, KeyError, TypeError)
HELD = "arm held: check it, then arm it"
GUARD_LABEL = "guard-change"
GUARD_HELD = "arm held: the pull request changes code that runs as the owner once merged"
TEXT_HELD = "held for a person, no fix job: "
RED_RUNNING = "red: a check failed while others still run; the fix round waits for the run to end"
REREAD = ("moved:", "no auto-merge")
LIFTED = ("draft", "ready", "armed", "merge-ready", "merged", "closed")
WAITING_CI = "waiting on CI at"

class BadRecord(HubError):
    """The dispatcher's action record has an unreadable line that may be the pull request's."""


class ReviewUnread(RuntimeError):
    """The posted review's records or the head could not be read, so nothing may be armed past them."""


class NotUnarmed(RuntimeError):
    """Auto-merge could not be confirmed off, so nothing may push to the branch."""


def is_safety(cfg: Config, pull: Pull) -> bool:
    """Whether a changed file matches a safety glob or the pull request carries the safety label."""
    if cfg.safety_label and cfg.safety_label in pull["labels"]:
        return True
    patterns = [_glob(g) for g in cfg.safety_globs]
    return any(p.fullmatch(f) for f in pull["files"] for p in patterns)


def _plain(text: str) -> str:
    return text.replace("\r\n", "\n").strip()


def wanted_body(body: str, rec: dict, line: Optional[str]) -> str:
    """The body with the record's Design intent line first and the handler's cold-read line last; any other Design intent or cold-read line is dropped."""
    rest = "\n".join(ln for ln in _plain(body).split("\n") if not DESIGN.match(ln) and not COLD.match(ln)).strip()
    return "\n\n".join(p for p in (f"Design intent: {dispatch_state.cut_intent(rec['intent'])}", rest, line) if p)


def sync_body(hub: Hub, rec: dict, pull: Pull, line: Optional[str]) -> Tuple[Pull, Optional[str]]:
    """The pull request with its body as wanted_body says, written and read back; the reason when it cannot be."""
    want = wanted_body(pull["body"], rec, line)
    if _plain(pull["body"]) == want:
        return pull, None
    try:
        hub.edit_body(pull["number"], want + "\n")
        fresh = hub.view(pull["number"])
    except (HubError, WritesStopped) as exc:
        return pull, f"the pull request body could not be written: {exc}"
    if _plain(fresh["body"]) != want:
        return fresh, "the pull request body did not read back as written"
    return fresh, None


def labeled(cfg: Config, hub: Hub, pull: Pull) -> Tuple[Pull, Optional[str]]:
    """The pull request with the safety label when it is a safety pull request, added and read back; the reason when it cannot be."""
    if not cfg.safety_label or cfg.safety_label in pull["labels"] or not is_safety(cfg, pull):
        return pull, None
    try:
        hub.label(pull["number"], cfg.safety_label)
        fresh = hub.view(pull["number"])
    except (HubError, WritesStopped) as exc:
        return pull, f"the {cfg.safety_label} label could not be added: {exc}"
    if cfg.safety_label not in fresh["labels"]:
        return fresh, f"the {cfg.safety_label} label did not read back"
    return fresh, None


def guard_paths(cfg: Config, rec: dict, pull: Pull) -> List[str]:
    """The guard paths (dispatch_paths.held) a job's pull request changes, which keep it out of the auto-arm (ADR-0225): the
    runner's `held` of the record, taken from the branch's commits, and under run_in the paths of the pull request's file list
    too, since a later round's record (a fix round that pushed nothing) does not carry the first round's `held`."""
    seen = list(rec.get("held") or [])
    if cfg.run_in:
        seen += dispatch_paths.held([dispatch_paths.Change("M", "100644", f) for f in pull["files"]], cfg.checked_writes)
    return list(dict.fromkeys(seen))


def guard_labeled(hub: Hub, pull: Pull) -> Tuple[Pull, Optional[str]]:
    """The pull request with the guard label, added and read back; the reason when it cannot be (the pull request stays unarmed)."""
    if GUARD_LABEL in pull["labels"]:
        return pull, None
    try:
        hub.label(pull["number"], GUARD_LABEL)
        fresh = hub.view(pull["number"])
    except (HubError, WritesStopped) as exc:
        return pull, f"the {GUARD_LABEL} label could not be added: {exc}"
    return fresh, None if GUARD_LABEL in fresh["labels"] else f"the {GUARD_LABEL} label did not read back"


def trouble(pull: Pull) -> Optional[str]:
    """conflict, red or held when the pull request needs a fix job; None otherwise."""
    if pull["mergeable"] == "CONFLICTING":
        return "conflict"
    if pull.checks == "red":
        return "red"
    if pull["review"] == "CHANGES_REQUESTED":
        return "held"
    return None


def trouble_now(hub: Hub, pull: Pull) -> Optional[str]:
    """trouble(pull), except that a request for changes made at an earlier head is not trouble: the fix round pushed past it, so
    only a new review lifts it and a model round has nothing to fix; unread or unknown heads leave it as trouble."""
    problem = trouble(pull)
    if problem != "held" or pull["mergeable"] == "CONFLICTING":
        return problem
    try:
        heads = hub.change_heads(pull["number"])
    except HubError:
        return problem
    return None if heads and pull["head"] not in heads else problem


def _hand_blockers(cfg: Config, pull: Pull) -> List[str]:
    try:
        found = pr_hand_check.open_blockers(Board(), cfg.github, pull["number"], pull["head"])
    except UNREAD as exc:
        raise ReviewUnread(str(exc)) from None
    return pr_hand_check.blocker_lines(found, CLAIM_CHARS)


def held_items(cfg: Config, pull: Pull) -> List[str]:
    """The items that hold at the pull request's head, one line each, blockers first: a text the text check held at that head (post_text), those of the latest posted review at that head and the blockers its hand check left open; ReviewUnread when the records, the project or the head cannot be read."""
    items = [*_text_hold(cfg, pull), *_review_items(cfg, pull), *_hand_blockers(cfg, pull)]
    return sorted(items, key=lambda line: not line.startswith("blocker"))


def _text_hold(cfg: Config, pull: Pull) -> List[str]:
    """A review or comment the text check held at the head never posted, so GitHub's review state does not show it:
    the hold's text, unless the head's record shows the released text posted, else a COMMENT or REQUEST_CHANGES the
    head's record keeps held (text_stand_in), which no review has posted since."""
    try:
        records = records_dir()
        path = pr_review.record_path(Board(records / "tasks"), cfg.github, pull["number"], pull["head"])
        shown = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else None
        shown = shown if isinstance(shown, dict) else None
        unposted = text_stand_in.refusal(shown)
        why = post_text.holding(records, cfg.project, pull["number"], pull["head"], shown) or (
            f"{post_text.TEXT}{unposted}" if unposted else None)
    except UNREAD as exc:
        raise ReviewUnread(f"the held texts: {exc}") from None
    return [f"blocker {why[:CLAIM_CHARS]}"] if why else []


def _review_items(cfg: Config, pull: Pull) -> List[str]:
    try:
        if not review.posted(cfg.github, pull["number"]):
            return []
        rep = review.report(cfg.github, pull["number"], "open", review.repo_at(review.project(cfg.project), pull["head"]))
    except UNREAD as exc:
        raise ReviewUnread(str(exc)) from None
    if rep.latest.get("head") != pull["head"]:
        return []
    holding = sorted((i for i in rep.items if i.state == review.HOLDS and i.latest), key=lambda i: i.severity != "blocker")
    return [f"{i.severity} {i.file}:{i.line}: {' '.join(i.claim.split())[:CLAIM_CHARS]}" for i in holding]


def clean_approved(cfg: Config, pull: Pull) -> bool:
    """Whether the pull request is approved, green and mergeable: GitHub's merge state is CLEAN (no conflict, every status
    passing) and the reviewer account's APPROVE stands at the head on pr-watch's record of it, as arm on approval reads it;
    ReviewUnread when that record cannot be read."""
    if pull["state"] != "OPEN" or pull["draft"] or pull.get("merge_state") != "CLEAN":
        return False
    try:
        path = pr_review.record_path(Board(records_dir() / "tasks"), cfg.github, pull["number"], pull["head"])
        record = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
        record = record if isinstance(record, dict) else {}
        return ((record.get("review") or {}).get("event") == pr_review.APPROVE and not record.get("attribution_hold")
                and not text_stand_in.held(record))
    except UNREAD as exc:
        raise ReviewUnread(f"the review record at the head: {exc}") from None


def held_problem(cfg: Config, pull: Pull) -> Optional[str]:
    """held, with the first items quoted, when a review item holds at the head; None otherwise."""
    items = held_items(cfg, pull)
    if not items:
        return None
    more = f"; {len(items) - ITEMS_QUOTED} more" if len(items) > ITEMS_QUOTED else ""
    return f"held: {len(items)} review items hold at the head: " + "; ".join(items[:ITEMS_QUOTED]) + more


def person_problem(cfg: Config, hub: Hub, pull: Pull) -> Optional[str]:
    """held, with its first words, when the owner's login posted a review at the head that comments or asks for changes; None
    otherwise, and for a project with no owner login. ReviewUnread when GitHub cannot be read."""
    if not cfg.owner:
        return None
    try:
        found = hub.person_reviews(pull["number"], cfg.owner, pull["head"])
        found = person_review.not_ours(found, review.posted(cfg.github, pull["number"])) if found else []
    except (HubError, *UNREAD) as exc:
        raise ReviewUnread(str(exc)) from None
    if not found:
        return None
    return f"held: a person's review at the head asks for changes: {person_review.first_words(found, CLAIM_CHARS)}"


def overlap_why(cfg: Config, pull: Pull, others: List[Pull], skipped: Optional[List[str]] = None) -> Optional[str]:
    """Why a lower-numbered open job pull request holds the arm, or None. One GitHub could not read holds until it can,
    since neither its files nor its base are known; the rest go through pr_ready.earlier_why, the rule pr-watch's ready
    reads: a shared file holds when an order_bound glob names it, the two conflict on the base's current head or that
    merge (the project included) cannot be read, and a clean overlap or one into another base holds nothing. Only the
    lower number holds, so of two overlapping pull requests the lower one arms and the two never hold each other. A
    lower one marked held for merge order (`dispatch mark --as held`, read from the job records) holds nothing and is
    named in `skipped`; a mark that cannot be read keeps the hold."""
    # trap: pr_ready's imports reach dispatch_run, which imports this module, so a top-level import is a cycle
    from tasks import pr_ready
    unread = next((o["number"] for o in sorted(others, key=lambda o: o["number"])
                   if o["number"] < pull["number"] and o.get("unread")), None)
    if unread:
        return f"#{unread} could not be read, held until it can" + pr_ready._reverse(unread, pull["number"])
    seen = [{"number": o["number"], "base_ref": o.get("base"), "head": o.get("head"), "files": o["files"]} for o in others]
    return pr_ready.earlier_why({"number": pull["number"], "base_ref": pull.get("base"), "head": pull["head"]},
                                pull["files"], seen, lambda o: o["files"],
                                lambda: load_project(cfg.project, cfg.projects_file), None,
                                lambda: dispatch_state.held_for_order(dispatch_state.read_all(cfg.state_dir)), skipped)


def others(hub: Hub, records: List[dict], rec: dict) -> List[Pull]:
    """The open pull requests of the other items' jobs, whatever state their records are in, as GitHub shows them; one
    GitHub cannot read is kept as `unread`, so the overlap hold counts it."""
    out = []
    for other in dispatch_state.latest_per_pr(records):
        if other["item"] != rec["item"] and other["state"] not in ("merged", "closed", "dropped"):
            try:
                pull = hub.view(other["pr"])
            except HubError:
                out.append(Pull(number=other["pr"], state="OPEN", files=[], unread=True))
                continue
            if pull["state"] == "OPEN":
                out.append(pull)
    return out


def disarm_confirmed(hub: Hub, number: int) -> None:
    """Auto-merge off and read back as off; NotUnarmed when it cannot be confirmed."""
    try:
        if hub.view(number)["armed"]:
            hub.disarm(number)
            if hub.view(number)["armed"]:
                raise NotUnarmed(f"#{number} is still armed after gh pr merge --disable-auto")
    except (HubError, WritesStopped) as exc:
        raise NotUnarmed(f"auto-merge on #{number} could not be confirmed off: {exc}") from None


_CHANGE = re.compile(r"^(fix|feat)(\([^)]*\))?!?:")


def _title(cfg: Config, rec: dict, run: Callable) -> str:
    """The first fix or feat subject of the branch's own commits, else its first subject, else the item id."""
    try:
        out = run(["git", "-C", str(rec["worktree"]), "log", "--reverse", "--format=%s", f"origin/{cfg.trunk}..{rec['branch']}"],
                  capture_output=True, text=True, check=False)
        subjects = [x.strip() for x in (out.stdout or "").splitlines() if x.strip()] if out.returncode == 0 else []
    except (OSError, subprocess.SubprocessError):
        subjects = []
    pick = next((x for x in subjects if _CHANGE.match(x)), subjects[0] if subjects else rec["item"])
    return pick[:100]


def open_safety(cfg: Config, hub: Hub, rec: dict, run: Callable = subprocess.run) -> Optional[dict]:
    """A safety job's draft pull request opened by the runner with the label and the intent line first, read back; None when it is open or cannot be read, else the blocked change."""
    try:
        if hub.for_branch(rec["branch"]):
            return None
    except HubError:
        return None
    path = Path(rec["worktree"] or "") / BODY_FILE
    try:
        text = path.read_text(encoding="utf-8").strip()
    except OSError:
        return {"state": "blocked", "note": f"safety job wrote no pull request body at {path}"}
    if not rec.get("intent") or not text:
        return {"state": "blocked", "note": "safety job has no Design intent or no body text"}
    title = _title(cfg, rec, run)
    try:
        number = hub.create(rec["branch"], title, wanted_body(text, rec, None), cfg.trunk, [cfg.safety_label] if cfg.safety_label else [])
        pull = hub.view(number)
    except (HubError, WritesStopped) as exc:
        return {"state": "blocked", "note": f"the safety pull request could not be opened: {exc}"}
    if not pull["draft"] or (cfg.safety_label and cfg.safety_label not in pull["labels"]) or not _plain(pull["body"]).startswith(f"Design intent: {dispatch_state.cut_intent(rec['intent'])}"):
        return {"state": "blocked", "pr": number, "note": f"#{number} did not read back as a labeled draft with the Design intent first"}
    path.unlink(missing_ok=True)
    return None


def _ahead(cfg: Config, tree: Path, ref: str, run: Callable) -> Optional[int]:
    """How many commits ref is ahead of the trunk, None when git cannot say."""
    try:
        out = run(["git", "-C", str(tree), "rev-list", "--count", f"origin/{cfg.trunk}..{ref}"], capture_output=True, text=True,
                  check=False)
    except (OSError, subprocess.SubprocessError):
        return None
    text = (out.stdout or "").strip()
    return int(text) if out.returncode == 0 and text.isdigit() else None


def empty_answer(cfg: Config, hub: Hub, rec: dict, denials: Optional[int], pushed: Optional[str], tree: Path, log: Path,
                 run: Callable = subprocess.run) -> Optional[str]:
    """The note of an answered round that ended with nothing to change: a person's answer (or the lean) came back as a final
    message with no error, no denied tool, a clean tree, no commit ahead of the trunk in the tree or on the pushed branch,
    and no pull request for the branch; it ends done, so nothing is opened or armed. None for every other end, and when git
    or GitHub cannot say, since a round with work in it must still block on its missing body or pull request."""
    if rec["kind"] != "task" or not rec.get("answer") or rec.get("batch") or rec.get("report") or denials != 0:
        return None
    message = dispatch_job.final(cfg, log)
    if not message or dispatch_job.dirty(tree, run):
        return None
    if _ahead(cfg, tree, "HEAD", run) != 0 or (pushed and _ahead(cfg, tree, pushed, run) != 0):
        return None
    try:
        if hub.for_branch(rec["branch"]):
            return None
    except HubError:
        return None
    return f"no change after the answer: {message[0].strip()[:CLAIM_CHARS * 2]}"


def readied_by_people(hub: Hub, pull: Pull) -> List[str]:
    """The logins of the ready events a person made, oldest first: none on the dispatcher's or pr-watch's action record,
    and, on a pull request the dispatcher did not open, none by its author, the job agent's login. A pull request with no
    author login has none."""
    number, author = pull["number"], pull["author"]
    if not author:
        return []
    own = hub.own()
    if own.unreadable(number):
        raise BadRecord(f"#{number}: the dispatcher's action record has a line that is not a record and may be this pull "
                        f"request's, so its ready cannot be told from a person's: fix or remove the line in "
                        f"{dispatch_acts.FILE}")
    ours = dispatch_acts.opened(own, number)
    return [who for who, at in hub.readied_by(number)
            if not dispatch_acts.readied(own, number, at) and (ours or who != author)]


def end_check(hub: Hub, rec: dict) -> dict:
    """The job record after the client's exit: a draft pull request for the branch, else blocked or unverified."""
    try:
        numbers = hub.for_branch(rec["branch"])
        pull = hub.view(numbers[0]) if numbers else None
    except HubError as exc:
        return {"state": "unverified", "note": f"GitHub could not be read: {exc}"}
    if pull is None:
        return {"state": "blocked", "note": "no pull request for the branch"}
    if not pull["draft"]:
        try:
            people = readied_by_people(hub, pull)
        except BadRecord as exc:
            return {"state": "unverified", "note": str(exc)}
        except HubError as exc:
            return {"state": "unverified", "note": f"GitHub could not be read: {exc}"}
        if people:
            return {"state": "done", "pr": pull["number"], "head": pull["head"], "readied_by": people[-1],
                    "note": f"#{pull['number']} readied by {people[-1]}",
                    "settled": f"{people[-1]} readied #{pull['number']}: it is theirs to merge; settle its roadmap item by hand"}
        return {"state": "blocked", "note": f"#{pull['number']} is not a draft at exit"}
    return {"state": "draft", "pr": pull["number"], "head": pull["head"], "note": None}


def base_check(cfg: Config, hub: Hub, rec: dict, found: dict) -> Optional[dict]:
    """The round end's second line behind pr-create's base check: a task's draft pull request (as end_check found it) whose
    base is not the job's own, its project's trunk or its batch branch is set back to the job's own base (the right one),
    and when GitHub will not take that, or still shows another base, the round ends blocked with the reason and nothing
    arms it. A base GitHub would not show (the view failed, or it names none) ends the round unverified, so the recheck reads
    it again. None when the base is allowed, and when the set-back worked (found then gets a note)."""
    if rec["kind"] != "task" or found.get("state") != "draft" or not found.get("pr"):
        return None
    allowed = dispatch_env.bases_value(cfg, rec).split()
    try:
        base = hub.view(found["pr"]).get("base")
    except HubError as exc:
        return {"state": "unverified", "pr": found["pr"], "head": found.get("head"),
                "note": f"#{found['pr']}'s base could not be read: {exc}"}
    if not base:
        return {"state": "unverified", "pr": found["pr"], "head": found.get("head"),
                "note": f"#{found['pr']} shows no base: it is read again at the next check"}
    if base in allowed:
        return None
    where = f"#{found['pr']} targets {base}, not {allowed[0]}"
    try:
        hub.set_base(found["pr"], allowed[0])
        now = hub.view(found["pr"]).get("base")
    except (HubError, WritesStopped) as exc:
        return {"state": "blocked", "pr": found["pr"], "head": found.get("head"),
                "note": f"{where}: it could not be set back ({exc}); nothing armed"}
    if now != allowed[0]:
        return {"state": "blocked", "pr": found["pr"], "head": found.get("head"),
                "note": f"{where}: still on {now} after the set-back; nothing armed"}
    found["note"] = f"base set back from {base} to {allowed[0]}"
    return None


def _moved(hub: Hub, rec: dict, pull: Pull) -> dict:
    note = f"head {pull['head'][:7]} is not the job's last push {str(rec['head'])[:7]}"
    if pull["armed"]:
        try:
            disarm_confirmed(hub, pull["number"])
        except NotUnarmed as exc:
            note += f"; {exc}"
    return {"state": "blocked", "note": f"moved: {note}"}


def _clear(pull: Pull) -> bool:
    return pull.checks == "green" and pull["review"] != "CHANGES_REQUESTED"


def _disarmed(hub: Hub, pull: Pull, out: dict) -> dict:
    if pull["armed"]:
        try:
            disarm_confirmed(hub, pull["number"])
        except NotUnarmed as exc:
            return {"state": "blocked", "note": f"safety: {exc}"}
    return out


def _safety(cfg: Config, hub: Hub, rec: dict, pull: Pull, safety: bool) -> dict:
    pull, fail = labeled(cfg, hub, pull)
    if fail:
        return _disarmed(hub, pull, {"state": "blocked", "note": f"safety: {fail}"})
    if safety != rec["safety"]:
        return _disarmed(hub, pull, {"state": "held", "note": f"safety: the tag says {'safety' if rec['safety'] else 'no safety'} and the "
                                     f"changed files and labels say {'safety' if safety else 'none'}; never armed"})
    if not rec.get("intent"):
        return _disarmed(hub, pull, {"state": "blocked", "note": "safety pull request: the job record has no Design intent"})
    verdict = dispatch_cold.check(cfg, rec, pull)
    pull, fail = sync_body(hub, rec, pull, verdict.line)
    if fail:
        return _disarmed(hub, pull, {"state": "blocked", "note": f"safety pull request: {fail}"})
    if verdict.gap:
        return _disarmed(hub, pull, {"state": "ready" if verdict.waiting else "blocked", "note": f"safety pull request: {verdict.gap}"})
    cold = {"cold_read": verdict.reader}
    try:
        own = hub.own() if pull["armed"] else dispatch_acts.Acts()
    except HubError as exc:
        return {"state": "blocked", "note": f"safety: who armed it cannot be told: {exc}", **cold}
    who = dispatch_acts.who_armed(own, pull["number"], pull.get("armed_at")) if pull["armed"] else ""
    if who == dispatch_acts.UNKNOWN:
        why = dispatch_acts.why_unknown(own, pull["number"], pull.get("armed_at"))
        return {"state": "blocked", "note": f"safety: who armed it cannot be told: {why}; a person checks it", **cold}
    if who == dispatch_acts.OURS:
        return _disarmed(hub, pull, {"state": "held", "note": "safety: armed by the dispatcher, not the owner; disarmed", **cold})
    if pull["armed"] and pull["armed_by"] and pull["armed_by"] == cfg.owner:
        return {"state": "merge-ready" if _clear(pull) else "armed", "note": "armed by the owner", "owner_armed": True, **cold}
    if pull["armed"]:
        return _disarmed(hub, pull, {"state": "held", "note": f"safety: armed by {pull['armed_by'] or 'an unknown login'}, not the owner; disarmed", **cold})
    if _clear(pull):
        return {"state": "merge-ready", "note": "arm it", **cold}
    return {"state": "ready", "note": "safety: waiting on checks or review", **cold}


def _waited(cfg: Config, rec: dict) -> bool:
    try:
        began = datetime.fromisoformat(rec["ended"])
    except (KeyError, TypeError, ValueError):
        return False
    return (datetime.now().astimezone() - began).total_seconds() >= cfg.cold_wait_min * 60


def _draft(cfg: Config, hub: Hub, rec: dict, pull: Pull) -> dict:
    """A draft job pull request: the label on a safety one, the cold-read line once pr-watch's read counts, one report when no read counts in time."""
    base = {"state": "draft"} if rec["state"] != "draft" else {}
    pull, fail = labeled(cfg, hub, pull)
    if fail:
        return {"state": "blocked", "note": f"safety: {fail}"}
    if not rec["safety"] or not rec.get("intent"):
        return base
    verdict = dispatch_cold.check(cfg, rec, pull)
    pull, fail = sync_body(hub, rec, pull, verdict.line)
    if fail:
        return {"state": "blocked", "note": f"safety pull request: {fail}"}
    if verdict.gap and not verdict.waiting:
        return {"state": "blocked", "note": f"safety pull request: {verdict.gap}"}
    if verdict.gap and _waited(cfg, rec) and not rec.get("cold_wait_told"):
        return {"state": "draft", "note": f"no cold read at {pull['head'][:7]} after {cfg.cold_wait_min} min ({verdict.gap})",
                "cold_wait": True, "cold_wait_told": True}
    return base


def settle(cfg: Config, hub: Hub, rec: dict, pull: Pull, others: List[Pull]) -> dict:
    """The state of a ready or armed job pull request: armed only after the head, safety, overlap (overlap_why) and body
    checks; a coordinator's pass of the overlap at this head (pr_check_pass, ADR-0204) skips that hold and is named in the note.
    A pre-read that could not run, or whose blocker at this head waits on a fix round not yet run (dispatch_preread.held),
    holds it and disarms it unless its owner armed it; so does an earlier record's such blocker (state_held) when `rec` did no
    work (dispatch_preread.not_ran) and has no pre-read of its own, and one its fix round left unexplained (left_held)."""
    if pull["head"] != rec["head"]:
        return _moved(hub, rec, pull)
    # trap: dispatch_safety_read imports this module, so a top-level import is a cycle
    from tasks import dispatch_list_check, dispatch_safety_read
    check_of = lambda: dispatch_preread.hand_check(Board(), cfg.github, pull["number"], pull["head"])
    unread = (dispatch_preread.unavailable(rec) or dispatch_preread.held(rec, pull["head"], check_of)
              or dispatch_preread.left_held(rec, pull["head"], check_of)
              or (dispatch_preread.state_held(cfg.state_dir, Board(), cfg.github, pull["number"], pull["head"])
                  if not rec.get("pre_read") and dispatch_preread.not_ran(rec) else None)
              or dispatch_safety_read.unavailable(cfg, pull["number"], pull["head"])
              or dispatch_list_check.held(rec, pull["head"]))
    if unread:
        return {"state": "held", "note": unread} if rec["safety"] or rec.get("owner_armed") else _disarmed(hub, pull, {"state": "held", "note": unread})
    safety = is_safety(cfg, pull)
    if safety or rec["safety"]:
        return _safety(cfg, hub, rec, pull, safety)
    guard = guard_paths(cfg, rec, pull)
    if guard:
        pull, fail = guard_labeled(hub, pull)
        if not pull["armed"]:
            return {"state": "ready", "note": f"{GUARD_HELD} ({', '.join(guard[:3])}{', ...' if len(guard) > 3 else ''}): check it, then arm it"
                    + (f"; {fail}" if fail else "")}
    if pull["armed"]:
        held = dispatch_hold.arm_held(cfg)
        read_armed = (rec.get("headless") or {}).get("verdict") == "passed" and not rec.get("hand_armed") and not rec.get("owner_armed")
        if read_armed and held == dispatch_hold.DEFAULT["arm"]:
            # trap: dispatch_hand_read imports dispatch_safety_read, which imports this module
            from tasks import dispatch_hand_read
            by_read = dispatch_hand_read.hand_check(cfg, pull["number"], pull["head"], safety)
            if by_read.kind != dispatch_hand_read.PASS:
                try:
                    disarm_confirmed(hub, pull["number"])
                except NotUnarmed as exc:
                    return {"state": "blocked", "note": f"the headless hand check no longer holds ({by_read.why}) and {exc}"}
                return {"state": "ready", "note": f"{_held_note(held)}; headless hand check: {by_read.why or 'the key is off'}",
                        "headless": {"verdict": "sampled" if by_read.sampled else "held", "why": by_read.why, "head": pull["head"]}}
        out = {"state": "merge-ready" if _clear(pull) else "armed", "note": "auto-merge armed"}
        if held and rec["state"] == "ready":
            out["hand_armed"] = True
        return out
    passed = pr_check_pass.standing(records_dir(), cfg.project, pull["number"], "overlap", pull["head"])
    skipped: List[str] = []
    why = None if passed else overlap_why(cfg, pull, others, skipped)
    skips = "".join(f"; overlap: {line}" for line in skipped)
    if why:
        return {"state": "held", "note": f"overlap: {why}{skips}"}
    held, by_read = dispatch_hold.arm_held(cfg), None
    if held:
        # trap: dispatch_hand_read imports dispatch_safety_read, which imports this module
        from tasks import dispatch_hand_read
        is_default_hold = held == dispatch_hold.DEFAULT["arm"]
        by_read = dispatch_hand_read.hand_check(cfg, pull["number"], pull["head"], safety) if is_default_hold else None
        if by_read is None or by_read.kind != dispatch_hand_read.PASS:
            out = {"state": "ready", "note": _held_note(held)}
            if by_read is not None and by_read.kind == dispatch_hand_read.HOLD:
                out["note"] += f"; headless hand check: {by_read.why}"
                out["headless"] = {"verdict": "sampled" if by_read.sampled else "held", "why": by_read.why, "head": pull["head"]}
            out["note"] += skips
            return out
    held = pr_sweep_hold.why(records_dir(), cfg.github, cfg.project, pull)
    if held:
        return {"state": "held", "note": held + skips}
    try:
        hub.arm(pull["number"], cfg.merge_method, pull["head"])
        if not hub.view(pull["number"])["armed"]:
            return {"state": "blocked", "note": "no auto-merge: GitHub did not report it armed" + skips}
    except (HubError, WritesStopped) as exc:
        return {"state": "blocked", "note": f"no auto-merge: {exc}{skips}"}
    out = {"state": "armed", "note": "auto-merge armed" + (f"; overlap passed by hand: {passed['reason']}" if passed else "") + skips}
    if by_read is not None:
        out["note"] += f"; hand check: {by_read.why}" + (f"; {len(by_read.follow_ups)} follow-up(s) recorded" if by_read.follow_ups else "")
        out["headless"] = {"verdict": "passed", "why": by_read.why, "head": pull["head"], "follow_ups": list(by_read.follow_ups)}
    return out


def _held_note(held: str) -> str:
    return HELD if held == dispatch_hold.DEFAULT["arm"] else f"arming {held}; it is armed when the hold is lifted"


def disarm_held(cfg: Config, hub: Hub, say: Callable[[str], None]) -> None:
    """Under the hold a project just set: auto-merge off, read back, on each armed job pull request that is not a safety
    one, and its record back to `ready` so lifting the hold arms it again; one line each. A pull request the owner armed
    or a safety one stays armed and is named; one GitHub refuses or cannot show stays armed, is said, and its record stays."""
    held = dispatch_hold.arm_held(cfg) or ""
    for rec in dispatch_state.latest_per_pr(dispatch_state.read_all(cfg.state_dir)):
        if rec["state"] not in ("armed", "merge-ready"):
            continue
        name = f"#{rec['pr']} {rec['item']}"
        if rec["safety"] or rec.get("owner_armed"):
            say(f"{name}: armed by the owner, left armed: the owner disarms it")
            continue
        try:
            if hub.view(rec["pr"])["state"] != "OPEN":
                continue
            disarm_confirmed(hub, rec["pr"])
        except (HubError, NotUnarmed) as exc:
            say(f"{name}: still armed: {exc}")
            continue
        rec.update(state="ready", note=_held_note(held))
        dispatch_state.write(cfg.state_dir, rec)
        say(f"{name}: auto-merge off, ready until the hold is lifted")


def find_pull(cfg: Config, hub: Hub, rec: dict) -> bool:
    """A task record with no pull request takes the open one of its branch, with its head, and is written: the job's own pull
    request that its end check never read. False when the record has one, the branch has none or GitHub cannot be read."""
    if rec.get("pr") or rec["kind"] != "task" or rec.get("report") or rec.get("batch"):
        return False
    try:
        numbers = hub.for_branch(rec["branch"])
        pull = hub.view(numbers[0]) if numbers else None
    except HubError:
        return False
    if pull is None:
        return False
    rec.update(pr=pull["number"], head=pull["head"], found_pr=True)
    dispatch_state.write(cfg.state_dir, rec)
    return True


def adopt(cfg: Config, hub: Hub, rec: dict, pull: Pull, rewrite: bool = False, look: bool = False) -> bool:
    """A head the job did not push becomes the record's when the job's last push is still a commit of the pull request under
    it, so someone pushed on top of the job's work: the record keeps each such head in `adopted` and is written, and every
    check then runs at the new head. False when the head is the record's, or the job's push is gone from the pull request (a
    rewrite), or the commits cannot be read. With `rewrite`, a person's `dispatch fix`, a rewritten head is adopted too and
    the record says so in `rewritten`. With `look` the record is changed in memory only and nothing is written."""
    if not rec.get("head") or pull["head"] == rec["head"]:
        return False
    try:
        shas = [sha for sha, _ in hub.commits(pull["number"])]
    except HubError:
        return False
    on_top = rec["head"] in shas and pull["head"] in shas[shas.index(rec["head"]) + 1:]
    if not on_top and not (rewrite and pull["head"] in shas):
        return False
    if not on_top:
        rec["rewritten"] = True
    rec.update(head=pull["head"], adopted=[*(rec.get("adopted") or []), pull["head"]])
    if not look:
        dispatch_state.write(cfg.state_dir, rec)
    return True


def rereadable(rec: dict) -> bool:
    """Whether a blocked record's block is one its pull request can lift by itself: the fix_rounds or round cap, a moved head, or an arm
    GitHub refused. Any other block (a job that skipped the draft, a safety gap, a second fault) waits for a person."""
    note = str(rec.get("note") or "")
    return bool(rec.get("pr")) and (rec.get("stop") in ("fix_rounds", dispatch_state.ROUND_CAP) or note.startswith(REREAD))


def handle(cfg: Config, hub: Hub, rec: dict, others: List[Pull], rewrite: bool = False, look: bool = False) -> Dict[str, object]:
    """An event for a job's pull request: what changed in the record, or {} when nothing is due now. A head someone pushed on
    top of the job's is adopted first (a rewritten one too with `rewrite`), and the change then carries it. With `look`
    only the trouble is read: nothing is labeled, written or armed, and {} means the pull request has none."""
    try:
        pull = hub.view(rec["pr"])
    except HubError as exc:
        return {"state": "unverified", "note": f"GitHub could not be read: {exc}"}
    if pull["state"] in ("MERGED", "CLOSED"):
        return {"state": pull["state"].lower(), "note": None}
    if look:
        rec = dict(rec)
    took = adopt(cfg, hub, rec, pull, rewrite, look)
    out = _text_held(cfg, hub, rec, pull, look) or _trouble(cfg, hub, pull) or (
        {} if look or ci_pending(rec, pull) else _draft(cfg, hub, rec, pull) if pull["draft"] else settle(cfg, hub, rec, pull, others))
    if rec.get("ci_head") and not look and pull.checks == "green":
        out = {**out, "ci_head": None}
    return {**out, "head": rec["head"], "adopted": rec["adopted"]} if took else out


def ci_pending(rec: dict, pull: Pull) -> bool:
    """Whether the job ended at its push (dispatch.end_at_push) and CI still runs at that head: nothing settles, arms or
    labels until the webhook or the scheduled pass reads the checks ended."""
    return bool(rec.get("ci_head")) and rec["ci_head"] == pull["head"] and pull.checks == "pending"


def ci_wait(cfg: Config, hub: Hub, rec: dict, pushed: Optional[str]) -> Optional[dict]:
    """A round's end at its push under dispatch.end_at_push while CI runs at the pushed head: ready (draft for a draft pull
    request), noted as waiting on CI at the head, with `ci_head` the pushed sha, and nothing settled or armed; the record's
    job slot is free. None with the setting off, nothing pushed, or the checks ended or unread (the end reads them as now)."""
    if not cfg.end_at_push or not pushed or not rec.get("pr"):
        return None
    try:
        pull = hub.view(rec["pr"])
    except HubError:
        return None
    if pull["state"] != "OPEN" or pull["head"] != pushed or pull.checks != "pending":
        return None
    return {"state": "draft" if pull["draft"] else "ready", "note": f"{WAITING_CI} {pushed[:7]}", "ci_head": pushed}


def _text_held(cfg: Config, hub: Hub, rec: dict, pull: Pull, look: bool) -> Optional[Dict[str, object]]:
    """A text the text check holds is held for a person: never trouble, so no fix job starts and no job's push lifts
    it, and auto-merge goes off as a posted REQUEST_CHANGES turns it off before a fix job, released and pending
    included; a safety pull request a person armed stays armed, as under a posted one. Records that cannot be read hold
    it the same way."""
    try:
        why = _text_hold(cfg, pull)
    except ReviewUnread as exc:
        why = [f"blocker {exc}"]
    if not why:
        return None
    note = TEXT_HELD + why[0][len("blocker "):]
    safety = rec["safety"] or cfg.safety_label in (pull["labels"] or ())
    if pull["armed"] and not look and not (safety and pull["armed_by"] and pull["armed_by"] == cfg.owner):
        try:
            disarm_confirmed(hub, pull["number"])
            note += "; auto-merge off"
        except NotUnarmed as exc:
            note += f"; still armed: {exc}"
    return {"state": "held", "note": note}


def _trouble(cfg: Config, hub: Hub, pull: Pull) -> Optional[Dict[str, object]]:
    if pull.checks == "red" and pull.running:
        return {"state": "held", "note": RED_RUNNING}
    main, shared = _main_failed(cfg, pull)
    rest = _without(pull, shared)
    try:
        problem = trouble_now(hub, rest) or held_problem(cfg, pull) or person_problem(cfg, hub, pull)
    except ReviewUnread as exc:
        return {"state": "held", "note": f"the review records could not be read, never armed: {exc}"}
    if not problem and shared:
        return {"state": "held", "note": f"red only in {', '.join(shared)}, also red on main at {main['sha'][:12]}: "
                                         f"main's, not this pull request's; no fix round"}
    if problem == "red":
        return {"state": "held", "note": problem, "trouble": problem, "red_jobs": red_jobs(rest)}
    return {"state": "held", "note": problem, "trouble": problem} if problem else None


def red_jobs(pull: Pull) -> List[dict]:
    """The failing jobs of the checks this read found red, one {"job", "step"} each: the step is the first failed one of the CI
    line's jobs read of the head when this process kept it (ci_read), else None. No read of its own."""
    seen = ci_read.steps(pull["head"])
    names = dict.fromkeys(_job_name(c) for c in latest_checks(pull["rollup"]) if (c.get("conclusion") or c.get("state")) in FAILING)
    return [{"job": name, "step": seen.get(name)} for name in names if name]


def _main_failed(cfg: Config, pull: Pull) -> Tuple[Optional[dict], List[str]]:
    """Main's red commit and the pull request's failed jobs that are red on it, none when main is green or unread."""
    from tasks import main_ci

    if pull.checks != "red":
        return None, []
    try:
        main = main_ci.red_on_main(Board(), cfg.project)
    except (OSError, ValueError):
        return None, []
    failed = [_job_name(c) for c in latest_checks(pull["rollup"]) if (c.get("conclusion") or c.get("state")) in FAILING]
    return main, [name for name in failed if main and name in main["jobs"]]


def _job_name(check: dict) -> str:
    return check.get("name") or check.get("context") or ""


def _without(pull: Pull, jobs: List[str]) -> Pull:
    if not jobs:
        return pull
    return Pull({**pull, "rollup": [c for c in pull["rollup"] if _job_name(c) not in jobs]})


QUOTE_CHARS = 300


def _cut(text: object, cfg: Config, rec: dict) -> str:
    """A note or denial quoted in the report: whole up to QUOTE_CHARS, else cut there with the path of the job record, which
    keeps all of it (the next round reads it from there)."""
    text = str(text)
    if len(text) <= QUOTE_CHARS:
        return text
    return f"{text[:QUOTE_CHARS].rstrip()}... (all of it: {dispatch_state.record_path(cfg.state_dir, rec)})"


def report(rec: dict, cfg: Config) -> str:
    """The runner's report for a state that goes to the coordinator, at most report_lines lines, built from the record; the
    note and the first denial are quoted at most QUOTE_CHARS characters each."""
    state = rec["state"]
    if state == "merge-ready" and rec["safety"] and rec.get("owner_armed"):
        said = "merge-ready (armed by the owner)"
    elif state == "merge-ready" and rec["safety"]:
        said = f"merge-ready (arm it): cold read {rec.get('cold_read')} at {str(rec.get('head'))[:7]}, Design intent matches"
    elif state == "merge-ready":
        said = "merge-ready (auto-merge armed)"
    else:
        said = f"{state}: {_cut(rec['note'], cfg, rec)}"
    nxt = {"merge-ready": "arm it" if rec["safety"] else "merge it", "ready": "wait for its checks",
           "done": rec.get("settled") or "drop its roadmap line",
           "question": f'dispatch answer {rec["item"]} --text "<answer>" --project {cfg.project}'}.get(
        state, "read the job log and decide")
    pr = f"#{rec['pr']}" if rec.get("pr") else "none"
    denied = f", {rec['denials']} denied: {_cut(rec.get('first_denial'), cfg, rec)}" if rec.get("denials") else ""
    lines = [rec["item"], f"{rec['branch']}@{str(rec.get('head') or '-')[:7]}", f"pull request {pr}", said,
             f"{rec['tokens']} tokens, {'~' if rec.get('cost_est') else ''}${rec['cost']:.2f}, {rec['wall_min']:.0f} min{denied}"
             + dispatch_preread.line(rec), f"next: {nxt}"]
    return "\n".join(lines[:cfg.report_lines])


def update(state_dir, rec: dict, changes: dict) -> dict:
    rec.update({k: v for k, v in changes.items() if k not in ("trouble", "cold_wait", "red_jobs")})
    if "ci_head" in changes and not changes["ci_head"]:
        rec.pop("ci_head", None)
    if changes.get("state") in ("merged", "closed"):
        rec["undisposed"] = True
    if rec["state"] in FAULTS:
        rec["fault"] = rec["state"]
    dispatch_state.write(state_dir, rec)
    return rec
