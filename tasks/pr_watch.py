"""The next safe step for each open pull request (ADR-0013); GitHub only through pr_github's client."""

import json
import re
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Dict, List, Optional

from llmorch import config
from tasks import (
    board_records,
    dispatch_event,
    job_guard,
    post_text,
    pr_actions,
    pr_arm_approved,
    pr_armed_approval,
    pr_check_pass,
    pr_dismiss,
    pr_full_read,
    pr_hosted,
    pr_labels,
    pr_lane,
    pr_merged,
    pr_modes,
    pr_notify,
    pr_open_items,
    pr_owner_approval,
    pr_pair,
    pr_pool_hold,
    pr_pool_read,
    pr_ready,
    pr_reapprove,
    pr_repro,
    pr_reread,
    pr_review,
    pr_settle,
    pr_shadow,
    pr_sweep_hold,
    pr_verify,
    run_queue,
    stop_writes,
    text_release,
    text_stand_in,
)
from tasks.board import CLAIMED, FAILED, OPEN, WITHDRAWN, Board, TaskError
from tasks.pr_carry import NoCarry
from tasks.pr_github import GitHub, NotGreen
from tasks.pr_patch_id import PATCH_ID
from tasks.pr_reapprove import NotEligible, Resolution
from tasks.pr_review import Attributed
from tasks.projects import Project, ProjectError

SHADOW_BY_PR = re.compile(r"shadow-pr-(\d+)")
SHADOW_CALLER = board_records.SHADOW_CALLER
NAMES_PR = re.compile(r"(?<![\w])pr-(\d+)(?!\d)")
READY = "; " + pr_actions.READY
REFUSED = ("; not armed:", "; not merged:")


def holds_path(board: Board) -> Path:
    return board.dir.parent / post_text.HOLDS


def holds(board: Board, project: str) -> Dict[int, str]:
    """The pull requests held from pr-watch, with the reason for each."""
    path = holds_path(board)
    data = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
    return {int(n): str(why) for n, why in data.get(project, {}).items()}


def hold(board: Board, project: str, number: int, reason: Optional[str]) -> Dict[int, str]:
    """Holds a pull request with a reason, or releases it when the reason is None. A release of a text hold releases
    the held text, so that the head's step may post that same text once, and keeps a hand or label reason in front of
    it, which a second release lifts; a held-texts file that cannot be read keeps the hold. A release with no hold set
    ends a text hold a person released already. A reason given over a text hold replaces the hand part and keeps the
    text part. A dispatcher job cannot release, re-reason or overwrite a person's hold (one whose reason
    is not a label's, job_guard), and releases only its own label hold, never a text hold, one joined to a label
    reason or released and pending included."""
    if reason is not None and not reason.strip():
        raise TaskError("say why the pull request is held")
    was = holds(board, project).get(number, "")
    if not (was or "label ").startswith("label "):
        job_guard.refuse("a change to a person's hold")
    if reason is None and post_text.TEXT in was:
        job_guard.refuse("the release of a text hold")
    if reason is None and post_text.TEXT in was:
        try:
            post_text.release(board.dir.parent, project, number)
        except (OSError, ValueError) as exc:
            raise TaskError(f"the hold stays: {exc}; read the file, then remove it") from None
        reason = post_text.hand_part(was) or None
    elif reason is not None and post_text.TEXT in was:
        reason = post_text.joined(reason, was[was.find(post_text.TEXT):])
    elif reason is None and not was:
        if job_guard.in_job() and _text_entry(board, project, number):
            job_guard.refuse("the release of a text hold")
        try:
            post_text.end_released(board.dir.parent, project, number, text_stand_in.keeper(
                board, pr_review.github_project(board, project).github, number))
        except (OSError, ValueError) as exc:
            raise TaskError(f"the hold stays: {exc}; read the file, then remove it") from None
    return _set_hold(board, project, number, reason)


def _text_entry(board: Board, project: str, number: int) -> bool:
    """Whether the held texts keep an entry for the pull request; one that cannot be read counts as kept."""
    try:
        return bool(post_text.load(board.dir.parent).get(project, {}).get(str(number)))
    except (OSError, ValueError):
        return True


def _set_hold(board: Board, project: str, number: int, reason: Optional[str]) -> Dict[int, str]:
    path = holds_path(board)
    data = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
    entries = data.setdefault(project, {})
    if not entries.get(str(number), "label ").startswith("label "):
        job_guard.refuse("a change to a person's hold")
    if reason is None:
        entries.pop(str(number), None)
    else:
        entries[str(number)] = reason.strip()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
    return holds(board, project)


def _text_held(board: Board, proj: Project, pull: dict, held: post_text.TextHeld) -> str:
    """A post the text check held: its text recorded and the pull request held for a person, so later passes
    post nothing until the hold is released; the step's text. The hold is written first and keeps a hand or label
    reason in front; then a held review's stand-in in the head record (_stand_in), so the head is not approvable
    whatever comes after, and last the held-texts entry. A file that cannot be read or written never stops the
    others and is named in the text, the hold then refusing an approval (text_stand_in.refusal_or_hold)."""
    number = pull["number"]
    why = post_text.reason(held)
    if held.standing:
        why += f"; a REQUEST_CHANGES in fixed words is posted in its place (review {held.standing['id']})"
    _set_hold(board, proj.name, number, post_text.joined(holds(board, proj.name).get(number), why))
    try:
        held.over = ((_head_record(board, proj, pull) or {}).get("review") or {}).get("id")
        _stand_in(board, proj, pull, held)
    except (OSError, ValueError) as exc:
        why += f"; {pr_review.record_path(board, proj.github, number, pull['head']).name} not written: {exc}"
    try:
        why += post_text.record(board.dir.parent, proj.name, number, pull["head"], held)
    except (OSError, ValueError) as exc:
        why += f"; {post_text.FILE} not written: {exc}"
    return f"held: {why}"


def _stand_in(board: Board, proj: Project, pull: dict, held: post_text.TextHeld) -> None:
    """Keeps the held review's stand-in in the head record beside the review that stands (text_stand_in), which every
    approve and carry path reads as the posted event, its fixed-words review included for its dismissal; the routes
    still run from the posted review, so the one that held runs again. The stand-in names the review rules the held
    review was decided under (held.rules), none when its post named none, so stale_rules reads it as stale."""
    path = pr_review.record_path(board, proj.github, pull["number"], pull["head"])
    if not held.event or not path.is_file():
        return
    record = json.loads(path.read_text(encoding="utf-8"))
    text_stand_in.keep(record, held.event, held.what, held.standing, pr_review._now(), held.items, held.rules)
    pr_review._save(path, record)


def note_held(board: Board, held: post_text.TextHeld) -> str:
    """The hold of a review held outside a pass, as _text_held writes it."""
    project, number, head = held.at
    return _text_held(board, pr_review.github_project(board, project), {"number": number, "head": head}, held)


def _guarded_step(board: Board, proj: Project, gh: GitHub, pull: dict, held: Dict[int, str], drafts: bool) -> str:
    """One pull request's step with the text a person released passing check; a text hold stays at a new head, so
    only a person's release lifts it, never a job's push. A post the text check holds raises TextHeld, which the
    pass records (_text_held), the head record left as the step saved it before that post but for the held review's
    stand-in (text_stand_in)."""
    with post_text.released(board.dir.parent, proj.name, pull["number"], pull["head"],
                            _head_record(board, proj, pull), text_stand_in.keeper(board, proj.github, pull["number"])):
        line = _step(board, proj, gh, pull, held, drafts)
    return line + text_release.unrouted(board, proj, pull, line)


def _head_record(board: Board, proj: Project, pull: dict) -> Optional[dict]:
    """The review record at the head, None when there is none or it cannot be read."""
    path = pr_review.record_path(board, proj.github, pull["number"], pull["head"])
    try:
        record = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else None
    except (OSError, ValueError):
        return None
    return record if isinstance(record, dict) else None


def watch_once(board: Board, project: str, gh: Optional[GitHub] = None,
               drafts: bool = False, fetch: bool = False,
               steps: Optional[Dict[int, dict]] = None,
               say: Callable[[List[str]], None] = lambda lines: None) -> List[str]:
    """One pass over the open pull requests: one line per pull request saying
    what was done or what it waits on, one per owed check-pass bug report
    sent now (ADR-0204), one per merged or closed pull request whose board
    work was withdrawn, then one per worktree pruned. With
    fetch, the heads and bases the clone lacks are fetched first. steps, when
    given, gets each pull request's head, draft flag and step text; say gets
    each step's lines as the step ends, every line returned among them."""
    proj = pr_review.github_project(board, project)
    gh = gh or GitHub(proj.github, host=proj.github_host)
    held = holds(board, project)
    pulls = gh.pulls()
    lines: List[str] = []

    def add(new: List[str]) -> None:
        lines.extend(new)
        say(new)
    add(pr_review.fetch(proj, pulls) if fetch else [])
    for pull in pulls:
        try:
            step = _guarded_step(board, proj, gh, pull, held, drafts)
        except post_text.TextHeld as exc:
            step = _text_held(board, proj, pull, exc)
        except (TaskError, ProjectError) as exc:
            step = f"error: {exc}"
        except stop_writes.WritesStopped as exc:
            step = f"writes stopped: {exc}"
        add([f"#{pull['number']} {step}"])
        if steps is not None:
            steps[pull["number"]] = {"head": pull["head"], "draft": pull["draft"], "step": step,
                                     "branch": pull.get("branch") or ""}
    add(pr_check_pass.send_owed(board, project))
    add(run_queue.step(board, project))
    add(_withdraw_ended(board, proj, gh, {pull["number"] for pull in pulls}))
    add(_withdraw_old_shadows(board, proj))
    add(_merged_told(board, proj, gh, {pull["number"] for pull in pulls}))
    add(_closed_labels(board, proj, gh))
    add(shadows(board, proj, pulls))
    add(repros(board, proj, pulls))
    add(pr_review.prune_worktrees(board, proj) + pr_settle.prune(board, proj))
    return lines


def _entry_saver(path: Path, record: dict, key: str = "shadow") -> Callable[[], None]:
    """Writes the record's entry under key into the record as it is on disk now,
    so a shadow never undoes what another pass wrote meanwhile."""
    def save() -> None:
        fresh = json.loads(path.read_text(encoding="utf-8"))
        pr_review._save(path, {**fresh, key: record[key]})
    return save


def shadows(board: Board, proj: Project, pulls: List[dict],
            clock: Callable[[], float] = time.monotonic) -> List[str]:
    """After every pull request's step of a pass, the shadow checks of each
    open head whose review has posted (ADR-0097), within one shadow budget
    for the pass that also bounds each local model call; off unless
    LLMORCH_SHADOW_CHECKERS names a route. One line per head whose shadow
    work ended in a timeout or an error, naming it."""
    if not config.SHADOW_CHECKERS:
        return []
    started, lines = clock(), []
    for pull in pulls:
        left = config.SHADOW_STEP_BUDGET_S - (clock() - started)
        if left <= 0:
            break
        path = pr_review.record_path(board, proj.github, pull["number"], pull["head"])
        try:
            record = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
        except (OSError, ValueError):
            continue
        if record.get("review") and (record.get("hosted") or {}).get("items"):
            before = _shadow_faults(record)
            pr_verify.shadows_after(board, proj, record, _entry_saver(path, record), left)
            lines += [f"#{pull['number']} shadow: {why}"
                      for key, why in _shadow_faults(record).items() if key not in before]
    return lines


def _shadow_faults(record: dict) -> Dict[str, str]:
    """The shadow entry's error and each local row that timed out, keyed by
    their content, so a pass names only the ones it made."""
    entry = record.get("shadow") or {}
    faults = {json.dumps(entry["error"]): f"error: {entry['error']}"} if entry.get("error") else {}
    for row in entry.get("items", []):
        if row.get("route") == pr_shadow.LOCAL and "timeout" in str(row.get("error") or ""):
            faults[json.dumps(row, sort_keys=True)] = f"finding {row['finding']} local check: {row['error']}"
    return faults


def repros(board: Board, proj: Project, pulls: List[dict],
           clock: Callable[[], float] = time.monotonic) -> List[str]:
    """After every pull request's step of a pass, the repro of each blocker a read of an open head
    holds (ADR-0105), when the project's repro rule allows commands, within the rule's pass
    budget; shadow only: no result changes a verdict, a hold or a post."""
    if proj.repro is None:
        return []
    started, lines = clock(), []
    for pull in pulls:
        if clock() - started >= proj.repro.pass_s:
            break
        path = pr_review.record_path(board, proj.github, pull["number"], pull["head"])
        try:
            record = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
        except (OSError, ValueError):
            continue
        if record.get("task_id"):
            lines += [f"#{pull['number']} {line}" for line in
                      pr_repro.step(board, proj, record, _entry_saver(path, record, "repro"), clock)]
    return lines


def watch_pull(board: Board, project: str, number: int, gh: Optional[GitHub] = None,
               drafts: bool = False) -> List[str]:
    """What an event on one pull request asks of watch_once (ADR-0085): that
    pull request's step when it is open, then the withdrawals for the ended
    ones, with its head and base fetched first."""
    proj = pr_review.github_project(board, project)
    gh = gh or GitHub(proj.github, host=proj.github_host)
    held = holds(board, project)
    pulls = gh.pulls()
    mine = [pull for pull in pulls if pull["number"] == number]
    lines = pr_review.fetch(proj, mine) if mine else []
    for pull in mine:
        try:
            step = _guarded_step(board, proj, gh, pull, held, drafts)
        except post_text.TextHeld as exc:
            step = _text_held(board, proj, pull, exc)
        except (TaskError, ProjectError) as exc:
            step = f"error: {exc}"
        except stop_writes.WritesStopped as exc:
            step = f"writes stopped: {exc}"
        lines.append(f"#{number} {step}")
    return lines + _withdraw_ended(board, proj, gh, {pull["number"] for pull in pulls})


def _merged_told(board: Board, proj: Project, gh: GitHub, live: set) -> List[str]:
    try:
        return pr_merged.step(board, proj.name, gh, live)
    except stop_writes.WritesStopped as exc:
        return [f"writes stopped: {exc}"]
    except OSError as exc:
        return [f"error: merged notices: {exc}"]


def _closed_labels(board: Board, proj: Project, gh: GitHub) -> List[str]:
    try:
        return pr_labels.closed(board, proj, gh)
    except TaskError as exc:
        return [f"error: labels on closed pull requests: {exc}"]
    except stop_writes.WritesStopped as exc:
        return [f"writes stopped: {exc}"]


def _step(board: Board, proj: Project, gh: GitHub, pull: dict, held: Dict[int, str],
          drafts: bool) -> str:
    mode = pr_modes.mode_of(proj, pull["labels"])
    if mode == pr_modes.CHECK:
        return pr_modes.check(board, proj, gh, pull, held, drafts)
    asked = pr_labels.handle(board, proj, gh, pull, held, drafts, hold, mode == pr_modes.DRIVE)
    if mode == pr_modes.THREADS_ONLY:
        return pr_modes.threads(board, proj, gh, pull, held, drafts) + asked
    return _step_after(board, proj, gh, pull, held, drafts) + asked


def _step_after(board: Board, proj: Project, gh: GitHub, pull: dict, held: Dict[int, str],
                drafts: bool) -> str:
    number, head = pull["number"], pull["head"]
    gone = _withdraw_superseded(board, proj, number, head)
    after = f" (withdrew {', '.join(gone)})" if gone else ""
    if number in held:
        return f"held: {held[number]}{after}"
    if pr_ready.skips(proj, pull, drafts):
        return f"skipped: a draft{after}"
    pr_ready.after_ready(board, proj, pull)
    try:
        line = _next(board, proj, gh, pull)
    except pr_pool_hold.PoolHeld as exc:
        line = str(exc)
    except Attributed as exc:
        line = _attributed(board, proj, gh, number, head, exc.matches)
    line += pr_ready.step(board, proj, gh, pull)
    records = board.dir.parent
    line += pr_check_pass.shown(records, proj.name, number, head, checks=[
        c for c in pr_check_pass.PASSABLE if pr_check_pass.taken(records, proj, gh, pull, c)])
    arm = _arm_approved(board, proj, gh, pull)
    ready = "" if any(mark in arm for mark in ("; armed:", "; merged:", "; merge unread:")) else _ready(board, proj, gh, pull)
    if ready and arm.startswith(REFUSED) and _ended(gh, number):
        ready = ""
    return (line + ready + after + pr_lane.step(board, proj, pull)
            + _signed(board, proj, gh, pull) + _armed(board, proj, gh, pull)
            + arm + dispatch_event.step(board, proj.name, number))


def _signed(board: Board, proj: Project, gh: GitHub, pull: dict) -> str:
    try:
        return pr_owner_approval.step(board, proj, gh, pull)
    except TaskError as exc:
        return f"; owner approval not read: {exc}"


def _armed(board: Board, proj: Project, gh: GitHub, pull: dict) -> str:
    try:
        return pr_armed_approval.step(board, proj, gh, pull)
    except TaskError as exc:
        return f"; owner-armed approval not posted: {exc}"


def _arm_approved(board: Board, proj: Project, gh: GitHub, pull: dict) -> str:
    try:
        return pr_arm_approved.step(board, proj, gh, pull)
    except TaskError as exc:
        return f"; not armed: {exc}"


def _ended(gh: GitHub, number: int) -> bool:
    """Whether GitHub reads the pull request merged or closed now; False when it cannot be read. Asked after a refused arm,
    before the merge-ready suffix: the pass's list may be older than a merge the arm ran into, and a merged pull request
    gets no merge-ready line, while one whose state cannot be read still does."""
    try:
        now = gh.pull(number)
    except TaskError:
        return False
    return bool(now.get("merged")) or now.get("state") == "closed"


def _ready(board: Board, proj: Project, gh: GitHub, pull: dict) -> str:
    """The pass's suffix for a head with the reviewer account's APPROVE, every check passed and
    no auto-merge set: the owner merges it by hand (pr_actions gives the move)."""
    if pull.get("auto_merge"):
        return ""
    path = pr_review.record_path(board, proj.github, pull["number"], pull["head"])
    record = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
    if (record.get("review") or {}).get("event") != pr_review.APPROVE or record.get(
            "attribution_hold") or text_stand_in.held(record):
        return ""
    if pr_sweep_hold.why(board.dir.parent, proj.github, proj.name, pull):
        return ""
    try:
        return READY if gh.checks(pull["head"], proj.unrun_cancels).green else ""
    except TaskError:
        return ""


def _next(board: Board, proj: Project, gh: GitHub, pull: dict) -> str:
    number, head = pull["number"], pull["head"]
    path = pr_review.record_path(board, proj.github, number, head)
    if not path.is_file():
        try:
            proj.resolve(head)
        except ProjectError:
            return (f"fetch: {head[:12]} is not in the clone "
                    f"(git fetch origin pull/{number}/head)")
        return _new_head(board, proj, gh, pull)
    record = pr_hosted.restored(json.loads(path.read_text(encoding="utf-8")))
    reread = _pool_reread(board, proj, gh, pull, record)
    if reread:
        return reread
    if record["review"] and not text_stand_in.unposted(record) and not pr_hosted.again(board, proj.github, record):
        dismissed = pr_dismiss.step(board, proj, gh, number, path, record)
        return (_reviewed(board, proj, gh, number, head, path, record) + dismissed
                + _blocked(board, proj, number, head, record))
    view = pr_pair.view(board, proj, record)
    if view["state"] in (OPEN, CLAIMED, FAILED, WITHDRAWN):
        carried = _carried_over_read(board, proj, gh, number, head, record)
        if carried:
            return carried
    if view["state"] == OPEN and not record.get("asked"):
        why = pr_pool_hold.reason(board, proj, gh, pull)
        if why:
            return _withdraw_held_read(board, record, why)
    if view["state"] in (OPEN, CLAIMED) and "sides" in view:
        return "waiting: " + pr_pair.waiting(view)
    if view["state"] in (OPEN, CLAIMED):
        by = f" by {view['worker']}" if view.get("worker") else ""
        return f"waiting: read {record['task_id']} is {view['state']}{by}{_reopened(view)}"
    if (view["state"] in (FAILED, WITHDRAWN)
            and pr_review.fresh_used(record.get("earlier_reads") or []) < pr_review.FRESH_READS):
        out = _submit(board, proj, gh, pull, fresh=True)
        return _submitted(out, head) + f", replacing {record['task_id']} ({view['state']})"
    if view["state"] == WITHDRAWN:
        return f"stopped: the read at {head[:12]} was withdrawn; nothing to post"
    followed = pr_full_read.before(board, proj, number, path, record, view)
    if followed:
        return followed
    checking = pr_verify.step(board, proj, record, view, pr_verify.pool(board, proj),
                              lambda: pr_review._save(path, record))
    if checking:
        return checking
    if (pr_review.fresh_used(record.get("earlier_reads") or []) < pr_review.FRESH_READS and not record.get("full_read")
            and pr_review.unanswered(board, proj, record)):
        out = _submit(board, proj, gh, pull, fresh=True)
        return _submitted(out, head) + f", replacing {record['task_id']} (done, not approvable)"
    try:
        out = pr_review.review(board, proj.name, number, gh, require_checks=True,
                               hand_gate=proj.hand_check_blockers)
    except NotGreen as exc:
        return _not_green("the approval", exc)
    except NoCarry as exc:
        record["carry"]["refused"] = str(exc)
        pr_review._save(path, record)
        out = _submit(board, proj, gh, pull, fresh=True)
        return _submitted(out, head) + f", replacing {record['task_id']} ({exc})"
    if out.get("hand_waiting"):
        return pr_notify.hand_waiting(board, proj.name, number, head, out["hand_waiting"])
    return f"posted: {out['review']['event']} at {head[:12]}{_noted(out)}"


def _withdraw_held_read(board: Board, record: dict, why: str) -> str:
    """Takes an unclaimed read of a head that is no longer final off the board, with its pair and parts, so no pool
    worker claims it; the read is submitted again, once, when the hold ends (its fresh-read slot is not used)."""
    ids = [record["task_id"], record.get("pair_task"), *(record.get("group_tasks") or [])]
    for task_id in filter(None, ids):
        if board.peek(task_id)["state"] == OPEN:
            board.withdraw(task_id, pr_review.POOL_HELD + why)
    return why


def _reviewed(board: Board, proj: Project, gh: GitHub, number: int, head: str, path: Path,
            record: dict) -> str:
    try:
        acted = pr_full_read.step(board, proj, gh, number, path, record)
    except NotGreen as exc:
        return _not_green("the approval after the full read", exc)
    if acted:
        return acted
    if record["review"]["event"] == pr_review.APPROVE:
        try:
            acted = (pr_review.recheck(board, gh, proj, number, head, path, record)
                     or pr_open_items.withdraw(board, proj, gh, number, head, path, record))
        except NotGreen as exc:
            return _not_green("the approval again", exc)
        if acted:
            return acted
    else:
        try:
            acted = (pr_open_items.reapprove(board, proj, gh, number, head, path, record)
                     or pr_reread.step(board, proj, gh, number, path, record))
        except NotGreen as exc:
            return _not_green("the approval once its review items closed", exc)
        if acted:
            return acted
    return f"reviewed: {record['review']['event']} at {head[:12]}"


def _blocked(board: Board, proj: Project, number: int, head: str, record: dict) -> str:
    """The pass's suffix naming the one inbox line sent when a COMMENT stands at
    the head while an earlier REQUEST_CHANGES of this account still blocks
    the merge; an escalated COMMENT lists the owner's items already."""
    review = record["review"]
    if review["event"] != pr_review.COMMENT or review.get("escalated"):
        return ""
    heads = sorted({h[:8] for h in pr_dismiss.blocking(board, proj.github, number,
                                                         record).values()})
    if not heads:
        return ""
    line = pr_notify.note(board, proj.name, f"#{number} {head} comment-over-block",
                          f"#{number} {head[:8]} | a COMMENT stands at this head and the "
                          f"REQUEST_CHANGES at {', '.join(heads)} still blocks the merge")
    return f"; {line}" if line else ""


def _attributed(board: Board, proj: Project, gh: GitHub, number: int, head: str,
                matches: list) -> str:
    """Posts the COMMENT naming the refused lines, unless the same lines were named last time, and keeps it in the
    head record's attribution reviews, where a stand-in of that COMMENT held for its text sees it posted. The digest
    is saved before the head record, so a record that cannot be saved, named in the line, never posts it again."""
    where = ", ".join(w for w, _ in matches)
    digest = pr_review.attribution_digest(matches)
    path = board.dir.parent / "pr_attribution.json"
    data = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
    if data.get(proj.name, {}).get(str(number)) == digest:
        return f"blocked: refused text in {where}; the comment naming it is posted"
    posted = pr_review.post_attribution(gh, proj, number, head, matches)
    data.setdefault(proj.name, {})[str(number)] = digest
    path.write_text(json.dumps(data, indent=2), encoding="utf-8")
    at = pr_review.record_path(board, proj.github, number, head)
    try:
        if at.is_file():
            record = json.loads(at.read_text(encoding="utf-8"))
            record.setdefault("attribution_reviews", []).append(posted)
            pr_review._save(at, record)
    except (OSError, ValueError) as exc:
        return f"blocked: refused text in {where}; posted COMMENT at {head[:12]}; {at.name} not written: {exc}"
    return f"blocked: refused text in {where}; posted COMMENT at {head[:12]}"


def _submit(board: Board, proj: Project, gh: GitHub, pull: dict, **kw) -> dict:
    """pr_review.submit, unless the head is not final: a hold, a dispatcher job or fix round, a confirmed blocker or
    red or running checks stand on the pull request (PoolHeld)."""
    pr_pool_hold.check(board, proj, gh, pull)
    return pr_review.submit(board, proj.name, pull["number"], gh, **kw)


def _pool_reread(board: Board, proj: Project, gh: GitHub, pull: dict, record: dict) -> str:
    """Reads the head again, held for the pool, when the head record's posted read is one the safety gate
    never counts (pr_pool_read.off_pool), with no new push; "" when it is not."""
    labels = pull.get("labels") or []
    worker = pr_pool_read.off_pool(board, proj, labels, record)
    if not worker:
        return ""
    out = _submit(board, proj, gh, pull, fresh=True, off_pool=worker)
    held = f" held for {', '.join(out['held_for'])}" if out.get("held_for") else ""
    return (_submitted(out, record["head"]) + held + f", replacing {record['task_id']} (read by {worker}, "
            f"not a pool reader, on a {pr_pool_read.label_of(proj, labels)} pull request)")


def _new_head(board: Board, proj: Project, gh: GitHub, pull: dict) -> str:
    number, head = pull["number"], pull["head"]
    first_seen, skipped = pr_settle.seen(board, proj, number, head)
    note = f" ({'; '.join(skipped)})" if skipped else ""
    try:
        out = pr_reapprove.reapprove(board, proj.name, number, gh)
        if (out.get("carried") or {}).get("rule") == PATCH_ID:
            what = ("reapproved" if out.get("reapproved_from")
                    else f"{out['review']['event']} kept, no new read")
            return (f"{what}: {head[:12]}, carried by patch-id from "
                    f"{out['carried']['from'][:12]}" + _noted(out) + note)
        return (f"reapproved: {head[:12]} from the approval at {out['reapproved_from'][:12]}"
                + _noted(out) + note)
    except NotGreen as exc:
        return _not_green("a re-approval", exc) + note
    except Resolution as found:
        try:
            pr_pool_hold.check(board, proj, gh, pull)
            out = pr_reapprove.submit_resolution(board, proj.name, number, gh, found)
            return (f"submitted: resolution read {out['task_id']} at {head[:12]}, carrying the "
                    f"approval at {found.prior['head'][:12]}" + note)
        except pr_pool_hold.PoolHeld as held:
            return str(held) + note
        except (TaskError, ProjectError) as exc:
            note += f" (no resolution read: {exc})"
    except NotEligible:
        pass
    settling = pr_settle.wait(board, proj, gh, number, head, first_seen)
    if settling:
        return settling + note
    try:
        return _submitted(_submit(board, proj, gh, pull), head) + note
    except pr_pool_hold.PoolHeld as held:
        return str(held) + note



def _carried_over_read(board: Board, proj: Project, gh: GitHub, number: int, head: str, record: dict) -> str:
    """A read still waiting at a head an approval carries to is replaced by the re-approval (ADR-0095);
    "" when it does not carry."""
    if record.get("carry"):
        return ""
    try:
        out = pr_reapprove.reapprove(board, proj.name, number, gh)
    except NotGreen as exc:
        return _not_green("a re-approval", exc)
    except (TaskError, ProjectError):
        return ""
    return (f"reapproved: {head[:12]} from the approval at {out['reapproved_from'][:12]}, replacing the read "
            f"{record['task_id']}" + _noted(out))


def _noted(record: dict) -> str:
    return f"; {record['attribution_note']}" if record.get("attribution_note") else ""

def _submitted(out: dict, head: str) -> str:
    if out["task_id"] is None:
        return f"posted: COMMENT at {head[:12]}, over the review cap"
    tree = f" in {Path(out['worktree']).name}" if out.get("worktree") else ""
    paired = f", paired with {out['pair_task']}" if out.get("pair_task") else ""
    return f"submitted: read {out['task_id']} at {head[:12]}{tree}{paired}{_shadowed(out)}"


def _shadowed(record: dict) -> str:
    """Names the read's tribunal shadow copy, or why none was posted (ADR-0056)."""
    copies = record.get("shadow_copies")
    if copies:
        return "; " + "; ".join(
            f"shadow copy for {c['pattern']} {c['task_id']}" if c["task_id"] else
            f"no shadow copy for {c['pattern']}: {c.get('error') or c.get('why')}"
            for c in copies)
    entry = record.get("tribunal_shadow")
    if not entry:
        return ""
    if entry.get("task_id"):
        return f"; tribunal shadow {entry['task_id']}"
    return f"; no tribunal shadow: {entry.get('error') or entry.get('why')}"


def _reopened(view: dict) -> str:
    """Names the claims on a read that expired with no answer."""
    lapsed = view.get("expired_claims") or []
    if not lapsed:
        return ""
    last = lapsed[-1]
    times = f" {len(lapsed)} times" if len(lapsed) > 1 else ""
    return f"; reopened{times}, after {last['worker']}'s claim expired at {last['expired_utc']}"


def _not_green(what: str, exc: NotGreen) -> str:
    if exc.checks.failed:
        return f"checks failed, {what} is not posted: {', '.join(exc.checks.failed)}"
    return f"waiting on checks for {what}: {exc.checks.waiting() or 'none ran yet'}"


def _withdraw_superseded(board: Board, proj: Project, number: int, head: str) -> List[str]:
    """Withdraws this pull request's open reads at older heads: side B of a
    measured pair only with side A, either of two first readers alone, a
    full read of the files a reviewed read had in part, and the checks of
    its blockers, and its shadow copies (ADR-0056); a read still open or claimed
    after its review was posted (a hand review) goes too."""
    out = []
    for _, record in pr_review.pr_records(board, proj.github, number):
        if record["head"] == head or not record.get("task_id"):
            continue
        ids = [(record.get("full_read") or {}).get("task_id")]
        ids += [c["task_id"] for c in (record.get("checks") or {}).get("items", [])]
        ids += [c["task_id"] for c in record.get("shadow_copies") or []]
        if (pr_pair.is_union(record) or record.get("group_tasks")
                or pr_pair.state(board, record) in (OPEN, CLAIMED)):
            ids += [record["task_id"], record.get("pair_task"), *(record.get("group_tasks") or [])]
        for task_id in filter(None, ids):
            if board.peek(task_id)["state"] in (OPEN, CLAIMED):
                board.withdraw(task_id, f"pull request #{number} moved on to {head[:12]}")
                out.append(task_id)
    return out


def _copy_ids(board: Board, proj: Project, number: int) -> set:
    """The task ids of the shadow copies the pull request's records list."""
    return {c["task_id"] for _, record in pr_review.pr_records(board, proj.github, number)
            for c in record.get("shadow_copies") or [] if c.get("task_id")}


def _withdraw_old_shadows(board: Board, proj: Project, now: Optional[datetime] = None) -> List[str]:
    """Withdraws each open shadow copy posted proj.shadow_minutes or more ago,
    with its age as the reason, so a route held at its cap cannot queue copies
    without end (ADR-0056); a claimed copy is being answered and stays."""
    now = now or datetime.now(timezone.utc)
    try:
        rows = board.list(OPEN, limit=1_000_000, poster="*shadow*")
    except (TaskError, OSError, json.JSONDecodeError) as exc:
        return [f"error: old shadow copies: {exc}"]
    gone = []
    for row in rows:
        if (row["project"] != proj.name or not SHADOW_CALLER.fullmatch(row["poster"])
                or not board_records._aged(row["created_utc"], now, proj.shadow_minutes)):
            continue
        try:
            board.withdraw(row["task_id"], f"shadow copy unanswered for {proj.shadow_minutes} min "
                           f"(shadow_minutes); posted {row['created_utc']}")
            gone.append(row["task_id"])
        except TaskError:
            continue
    return [f"withdrew {len(gone)} shadow {'copy' if len(gone) == 1 else 'copies'} "
            f"older than {proj.shadow_minutes} min ({', '.join(gone)})"] if gone else []


def _withdraw_ended(board: Board, proj: Project, gh: GitHub, live: set) -> List[str]:
    """Withdraws the open and claimed board work posted for a pull request that
    is no longer open (ADR-0013), its shadow copies among it (ADR-0056); a pull
    request gh cannot answer for keeps its work and gets an error line."""
    mine: Dict[int, List[str]] = {}
    try:
        rows = board.list(limit=1_000_000, poster="*pr-*")
        copies: Dict[int, set] = {}
        for row in rows:
            shadow = SHADOW_BY_PR.fullmatch(row["poster"])
            if shadow and row["project"] == proj.name and row["state"] in (OPEN, CLAIMED):
                number = int(shadow[1])
                if number not in copies:
                    copies[number] = _copy_ids(board, proj, number)
                if row["task_id"] in copies[number]:
                    mine.setdefault(number, []).append(row["task_id"])
    except (TaskError, OSError, json.JSONDecodeError) as exc:
        return [f"error: ended pull requests' board work: {exc}"]
    for row in rows:
        posted = NAMES_PR.search(row["poster"])
        if posted and row["project"] == proj.name and row["state"] in (OPEN, CLAIMED):
            ids = mine.setdefault(int(posted[1]), [])
            if row["task_id"] not in ids:
                ids.append(row["task_id"])
    lines = []
    for number, ids in sorted(mine.items()):
        if number in live:
            continue
        try:
            pull = gh.pull(number)
        except TaskError as exc:
            lines.append(f"#{number} error: {exc}")
            continue
        if pull["state"] == "open":
            continue
        how, sha = ("merged", pull["merge_sha"] or pull["head"]) if pull["merged"] else (
            "closed", pull["head"])
        gone = []
        for task_id in ids:
            try:
                board.withdraw(task_id, f"#{number} {how} at {sha[:12]}")
                gone.append(task_id)
            except TaskError:
                continue
        if gone:
            lines.append(f"#{number} {how} at {sha[:12]} (withdrew {', '.join(gone)})")
    return lines
