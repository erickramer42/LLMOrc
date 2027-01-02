"""A draft pull request of a project that keeps drafts until a clean review: the one move to ready (ADR-0135)."""

import json
from typing import Callable, Dict, List, Optional, Tuple

from tasks import (
    dispatch_acts,
    dispatch_preread,
    dispatch_state,
    pr_check_pass,
    pr_open_items,
    pr_ready_merge,
    pr_review,
    pr_sweep_hold,
    stop_writes,
)
from tasks.board import Board, TaskError, _now
from tasks.dispatch_config import DispatchError
from tasks.pr_github import Checks, GitHub
from tasks.projects import Project, ProjectError


def skips(proj: Project, pull: dict, drafts: bool) -> bool:
    """Whether pr-watch leaves the pull request alone as a draft."""
    return pull["draft"] and not drafts and not proj.draft_ready


def _states(checks: Checks) -> Dict[str, list]:
    out: Dict[str, list] = {}
    for entry in checks.passed:
        name, _, state = entry.rpartition("=")
        out.setdefault(name, []).append(state)
    return out


def light_why(checks: Checks, light: Tuple[Tuple[str, bool], ...]) -> Optional[str]:
    """Why the checks do not clear a draft, or None: nothing failed, nothing pending, and every
    light check present and passed (a skipped one only where the project allows it)."""
    if checks.failed:
        return f"failed {', '.join(checks.failed)}"
    if checks.pending:
        return f"waiting on checks: {checks.waiting()}"
    states = _states(checks)
    for name, skipped_ok in light:
        found = states.get(name)
        if not found:
            return f"light check {name} has not run"
        allowed = {"success", "skipped", "neutral"} if skipped_ok else {"success"}
        bad = [state for state in found if state not in allowed]
        if bad:
            return f"light check {name} is {bad[0]}"
    return None


def _more(paths: List[str]) -> str:
    return paths[0] + (f" and {len(paths) - 1} more" if len(paths) > 1 else "")


def _reverse(other: int, number: int) -> str:
    return (f"; to let #{number} go first instead, hold #{other} for merge order: dispatch mark {other} --as held "
            "(it takes a dispatcher job's pull request only)")


def held_marks(board: Board, proj: Project) -> Callable[[], set]:
    """The read of the pull requests the project's dispatcher records as held for merge order (dispatch_state.held_for_order),
    for earlier_why; a project with no dispatcher holds none."""
    def read() -> set:
        where = dispatch_acts.state_dir(proj.name, board.projects_file)
        return set() if where is None else dispatch_state.held_for_order(dispatch_state.read_all(where))
    return read


def pre_read_why(board: Board, proj: Project, number: int, head: str) -> Optional[str]:
    """Why a pre-read blocker at the head holds the pull request (dispatch_preread.state_held on the project's dispatcher
    records), or None; a project with no dispatcher holds none, and DispatchError for a dispatch block that does not load,
    which step refuses the ready on."""
    where = dispatch_acts.state_dir(proj.name, board.projects_file)
    return None if where is None else dispatch_preread.state_held(where, board, proj.github, number, head)


def overlap_why(gh: GitHub, proj: Project, pull: dict,
                trunk_of: Optional[Callable[[Project, str], str]] = None,
                held_of: Optional[Callable[[], set]] = None, skipped: Optional[List[str]] = None) -> Optional[str]:
    """Why an earlier open pull request holds the ready back, or None: merge order is kept only among
    pull requests into the same base branch that change one of the same files and would land wrong in
    the other order, so a draft waits for a lower-numbered open pull request (draft or ready) into its
    base that shares a file with it when the shared file is one the project lists as order_bound, when
    the earlier one landed on the base's current head brings in a conflict with the draft
    (pr_ready_merge.pair_conflicts: a file the draft conflicts in with the base alone is left to the
    ready check) or when that merge cannot be read (an earlier head the clone lacks is fetched once
    first, as is the draft's own head, so one the remote does not give, and git or the scratch repo failing too); and for one
    whose files cannot be listed. A clean overlap holds nothing. The ready check
    (ADR-0193), when on, reads only a draft, on the trunk as it stands then; once the earlier one lands,
    the later one is covered only by GitHub's mergeability and whatever CI runs again. The rule is earlier_why's,
    which the dispatcher's arm reads too; held_of and skipped are earlier_why's, the read of the dispatcher's held marks
    (held_marks) and the list its skipped earlier pull requests are named in."""
    return earlier_why(pull, gh.pull_files(pull["number"]), gh.pulls(), lambda other: gh.pull_files(other["number"]),
                       lambda: proj, trunk_of, held_of, skipped)


def earlier_why(pull: dict, mine: Optional[List[str]], others: List[dict],
                files_of: Callable[[dict], Optional[List[str]]], proj_of: Callable[[], Project],
                trunk_of: Optional[Callable[[Project, str], str]] = None,
                held_of: Optional[Callable[[], set]] = None, skipped: Optional[List[str]] = None) -> Optional[str]:
    """The one overlap rule, read by pr-watch's ready (overlap_why) and the dispatcher's arm (dispatch_end.settle,
    ADR-0143): why a lower-numbered pull request of others into pull's base holds pull back, or None. pull and each
    other are dicts with number, base_ref and head; mine is pull's changed files and files_of(other) the other's, None
    when they cannot be listed, which holds. A shared file holds when an order_bound glob names it, when the two
    conflict on the base's current head (a JSON file the two change in separate entries, by key path or by id in a list of
    objects, is no conflict; one that does not parse is) or when that merge cannot be read, the project (proj_of, read once the first
    file is shared) included; either head the clone lacks is fetched from the remote first, since a job's head may be
    one a person pushed or one made in another clone. A clean overlap and one into another base hold nothing. A lower
    one the dispatcher records as held for merge order (held_of, read once at the first lower one into the base; `dispatch
    mark --as held`) holds nothing: it cannot land first, so waiting for it would wait on nothing; each such one that
    shares a file with pull, or whose files cannot be listed, is named in `skipped`. A mark that cannot be read (held_of
    raises) is none, so the hold stays; a folded mark is not read. The skipped one, once unmarked, meets the trunk with
    pull landed on it, and its own conflict there stops it (ADR-0143). Every hold that names an earlier pull request carries how to set the reverse order."""
    number, base_ref = pull["number"], pull.get("base_ref")
    base = base_ref or "main"
    trunk_of = trunk_of or pr_ready_merge.trunk_sha
    if mine is None:
        return f"the changed files of #{number} could not be listed"
    trunk, proj, held = "", None, None
    for other in sorted(others, key=lambda o: o["number"]):
        if other["number"] >= number or other.get("base_ref") != base_ref:
            continue
        if held is None:
            try:
                held = held_of() if held_of else set()
            except (DispatchError, ProjectError, OSError, ValueError):
                held = set()
        theirs = files_of(other)
        if other["number"] in held:
            if skipped is not None and (theirs is None or set(mine) & set(theirs)):
                skipped.append(f"#{other['number']} is held for merge order (dispatch mark --as held) and was skipped: "
                               f"it cannot land first, so #{number} does not wait for it")
            continue
        if theirs is None:
            return f"the changed files of #{other['number']} could not be listed" + _reverse(other["number"], number)
        shared = sorted(set(mine) & set(theirs))
        if not shared:
            continue
        waits = f"waits for #{other['number']}, open before it and changing "
        hint = _reverse(other["number"], number)
        try:
            proj = proj or proj_of()
            bound = proj.order_bound_of(shared)
            if bound:
                return waits + f"{_more(bound)}, which the project lists as order-bound" + hint
            for which in (other, pull):
                if not which.get("head"):
                    raise ProjectError(f"the head of #{which['number']} is not known")
            trunk = trunk or trunk_of(proj, base)
            if not trunk:
                raise ProjectError(f"{base}'s head could not be read")
            pr_ready_merge.fetched(proj, other["head"])
            pr_ready_merge.fetched(proj, pull["head"])
            conflicts = pr_ready_merge.pair_conflicts(proj, trunk, other["head"], pull["head"])
        except (ProjectError, OSError, ValueError) as exc:
            return waits + (f"{_more(shared)}, and the merge of the two on {base} could not be read: "
                            f"{' '.join(str(exc).split())[:200]}") + hint
        if conflicts:
            return waits + f"{_more(conflicts)}, where the two conflict on {base} at {trunk[:7]}" + hint
    return None


def _record(board: Board, proj: Project, pull: dict):
    path = pr_review.record_path(board, proj.github, pull["number"], pull["head"])
    return path, (json.loads(path.read_text(encoding="utf-8")) if path.is_file() else None)


def step(board: Board, proj: Project, gh: GitHub, pull: dict) -> str:
    """The pass's suffix for a draft whose review at the head stands clean: one ready move under the
    user's own login once the writes switch is off, the light checks passed, no earlier open pull
    request that shares a changed file with it brings in a conflict with it or changes a file the draft
    also changes and an order_bound glob names (overlap_why; one the dispatcher holds for merge order is skipped and named
    in the line, ADR-0143), no dispatcher pre-read blocker at the head waits on its fix round (pre_read_why) and no
    must-fix item is open at the head
    (pr_open_items.refusal; a safety or abi pull request is made ready too, its owner arms it) and, with the project's
    ready_check on, the head merged with the trunk passes its commands (pr_ready_merge.refusal); a coordinator's pass of
    the overlap or the ready check at this head (pr_check_pass, ADR-0204) skips that one; the ready is recorded so it is
    never made twice and, for a project with a dispatcher, on its action record first, so the
    dispatcher never reads it as a person's; a project that only reviews its drafts gets no suffix
    and no ready."""
    if not pull["draft"]:
        return ""
    number, head = pull["number"], pull["head"]
    path, record = _record(board, proj, pull)
    review = record["review"] if record else None
    if not review:
        return ""
    if not pr_review.draft_clean(review):
        return f"; not ready: the review at {head[:12]} is a {review['event']}, not the clean draft COMMENT"
    if not proj.draft_readies:
        return (f"; not ready: this project's drafts setting is {'review_only' if proj.draft_ready else 'unset'}, "
                "so pr-watch never makes a draft ready and a person does")
    if record.get("made_ready"):
        return f"; ready: made ready at {head[:12]} once already, left alone"
    skipped: List[str] = []

    def stopped(text: str) -> str:
        return f"; not ready: {text}" + "".join(f"; {line}" for line in skipped)
    try:
        stop_writes.check("pr ready", proj.name, proj.github)
        why = pr_sweep_hold.why(board.dir.parent, proj.github, proj.name, pull) or pre_read_why(board, proj, number, head)
        if why:
            return stopped(why)
        why = light_why(gh.checks(head, proj.unrun_cancels), proj.light_checks)
        if why:
            return stopped(why)
        records = board.dir.parent
        why = None if pr_check_pass.taken(records, proj, gh, pull, "overlap") else overlap_why(
            gh, proj, pull, held_of=held_marks(board, proj), skipped=skipped)
        if why:
            return stopped(why)
        why = pr_open_items.refusal(board, proj, gh, number, head)
        if why:
            return stopped(why)
        passed = pr_check_pass.taken(records, proj, gh, pull, "ready-check")
        why = None if passed else pr_ready_merge.refusal(board, proj, pull)
        if why:
            return stopped(why)
        fresh = gh.pull(number)
        if fresh["state"] != "open" or not fresh["draft"] or fresh["head"] != head:
            return stopped("the pull request moved while it was checked")
        why = pr_sweep_hold.why(board.dir.parent, proj.github, proj.name, fresh)
        if why:
            return stopped(why)
        where = dispatch_acts.state_dir(proj.name, board.projects_file)
        if where:
            dispatch_acts.record(where, number, head, dispatch_acts.READY)
        gh.ready(number)
    except stop_writes.WritesStopped as exc:
        return stopped(f"writes stopped: {exc}")
    except (DispatchError, OSError) as exc:
        return stopped(f"the ready could not be put on the dispatcher's action record: {exc}")
    except TaskError as exc:
        return stopped(str(exc))
    record["made_ready"] = {"utc": _now(), "head": head}
    pr_review._save(path, record)
    return f"; ready: made ready for review at {head[:12]}" + "".join(f"; {line}" for line in skipped)


def after_ready(board: Board, proj: Project, pull: dict) -> None:
    """A pull request out of draft sets aside the COMMENT its draft read got, so the read at the
    head is reviewed again with the approval rules of a pull request that is ready; whatever the
    project's drafts value, since pr-watch's --drafts reads the drafts of a project with none."""
    if pull["draft"]:
        return
    path, record = _record(board, proj, pull)
    if record and pr_review.draft_clean(record["review"]):
        record.setdefault("earlier", []).append(record["review"])
        record["review"] = None
        pr_review._save(path, record)
