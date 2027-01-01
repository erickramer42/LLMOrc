"""The round cap: a job lineage runs at most round_cap fix rounds, whatever path starts them, then ends blocked on an owner decision; `dispatch fix <pr> --extra` runs one more round (ADR-0143)."""

from dataclasses import replace
from pathlib import Path
from typing import Callable, List, Optional

from agent_tools import brief_pr, ci
from tasks import dispatch_batch_areas, dispatch_end, dispatch_state, dispatch_strand, pr_actions
from tasks.board import Board
from tasks.dispatch_config import Config
from tasks.dispatch_hub import Hub, HubError
from tasks.dispatch_notify import Notify, notifier

RETAKEN = ("prepare_failed", "prepare_memory", "transient", "fix_due", "fix_due_asked", "fix_due_first", "fix_due_note", "queued")
RED_BY = "red-past-cap"
RED_LINES = 40
RED_AGAIN = "; its one automatic round for red CI (dispatch.red_past_cap) ran and CI is red again"


def reached(cfg: Config, records: List[dict], item: str) -> bool:
    """Whether the item's lineage has run round_cap fix rounds, not counting the rounds a person asked past the cap with
    `--extra`, so no path starts another. For batches closed as one pull request the rounds are the pull request's,
    whichever member each went to (dispatch_batch_areas.same, ADR-0189)."""
    rec = dispatch_state.latest(records, item)
    seen = {(r["item"], r["round"]): r for r in records if rec is not None and dispatch_batch_areas.same(rec, r)}
    asked = sum(1 for r in seen.values() if r.get("cap_extra") and r["kind"] == "fix" and dispatch_state.spent(r))
    ran = sum(dispatch_state.fix_rounds_run(records, name) for name in {name for name, _ in seen})
    return ran - asked >= cfg.round_cap


def red_ran(records: List[dict], rec: dict) -> bool:
    """Whether the lineage already ran its one automatic red-CI round past the cap (for batches closed as one pull request,
    any member's)."""
    return any(r.get("cap_auto") and r["kind"] == "fix" and dispatch_state.spent(r) and dispatch_batch_areas.same(rec, r)
               for r in records)


def red_brief(cfg: Config, rep: "ci.Report", head: str) -> str:
    """The brief of the automatic round: why it runs, then the red jobs of CI at the head and the log lines naming each
    failure, cut to RED_LINES lines; empty when no workflow is red now at that head with a job read. A workflow whose newest
    red run is at another commit (path-filtered, or not yet started at the head) is neither counted nor described."""
    rep = replace(rep, flows=[flow for flow in rep.flows if flow.red_now and flow.red.get("head_sha") == head])
    if not any(flow.jobs for flow in rep.flows):
        return ""
    lines = ci.describe(rep)[1:]
    lines = [*lines[:RED_LINES - 1], f"... {len(lines) - RED_LINES + 1} more lines cut"] if len(lines) > RED_LINES else lines
    return "\n".join([
        f"{cfg.round_cap} fix rounds ran and CI alone is red at head {rep.head[:12]}: this is the one automatic round past the round cap. "
        "Fix the failing jobs below and nothing else; a second red ends the job's rounds and tells the coordinator, and the "
        "pull request still needs a hand check of its exact head before it is armed.", "CI at the head:", *lines])


def red_round(cfg: Config, hub: Hub, rec: dict, records: List[dict], problem: str,
              read: Optional[Callable] = None) -> dict:
    """The record fields of the one automatic round past the cap (`dispatch.red_past_cap`), or {} when none is due: the setting
    is on, the problem is red alone (no conflict, no review item or person's review holding), the pull request is a non-safety
    draft, the lineage ran no such round yet, and CI at the pull request's head names a red job to put in the brief."""
    if not cfg.red_past_cap or problem != "red" or rec["safety"] or red_ran(records, rec):
        return {}
    try:
        pull = hub.view(rec["pr"])
        if (not pull["draft"] or pull["mergeable"] == "CONFLICTING" or pull["review"] == "CHANGES_REQUESTED"
                or dispatch_end.is_safety(cfg, pull) or dispatch_end.held_items(cfg, pull)
                or dispatch_end.person_problem(cfg, hub, pull)):
            return {}
        rep = (read or ci.report)(ci.Gh(cfg.github, host=cfg.github_host), int(rec["pr"]),
                                  pull={"number": rec["pr"], "head": {"ref": pull["branch"], "sha": pull["head"]}})
    except (HubError, dispatch_end.ReviewUnread, *brief_pr.FAILS):
        return {}
    brief = red_brief(cfg, rep, pull["head"])
    return {"cap_extra": True, "cap_auto": True, "only": [], "owner_note": brief, "started_by": RED_BY} if brief else {}


def hand(cfg: Config, rec: dict) -> str:
    """The owner decision at the cap: the one more round a person can ask for."""
    pr = rec.get("pr") or "<pr>"
    return f"owner decision: `dispatch fix {pr} --extra --project {cfg.project}` runs one more round; the dispatcher starts no further round by itself"


def reason(cfg: Config) -> str:
    return f"round cap reached: {cfg.round_cap} fix rounds ran (dispatch.round_cap), no path starts another"


def actions(cfg: Config) -> Optional[dict]:
    """The project's pr-actions list as pr-watch last wrote it, or None when there is none."""
    return pr_actions.read(pr_actions.path(Board(), cfg.project))


def open_items(cfg: Config, hub: Hub, pr: int) -> List[str]:
    """The pull request's open review items: what pr-actions says it waits on, then the items that hold at its head, one line
    each; a line that says so when GitHub or the review records cannot be read."""
    lines = [f"pr-actions: {i.get('state')}; next: {i.get('need')}" for i in (actions(cfg) or {}).get("items", [])
             if i.get("what") == "pull" and i.get("pr") == pr]
    try:
        lines += dispatch_end.held_items(cfg, hub.view(pr))
    except (HubError, dispatch_end.ReviewUnread) as exc:
        lines.append(f"the held items could not be read: {exc}")
    return lines


def text(cfg: Config, rec: dict, items: List[str], red_again: bool = False) -> str:
    """The notice to report_to: the job, its pull request, the cap (and, with red_again, that the one automatic red-CI round
    past it ran and CI is red again), its open items as room allows, and the owner decision."""
    room = max(cfg.report_lines - 2, 1)
    shown = items[:room] if len(items) <= room else [*items[:room - 1], f"{len(items) - room + 1} more open items"]
    pr = f"#{rec['pr']}" if rec.get("pr") else "no pull request"
    head = f"{rec['item']} {pr} blocked: {reason(cfg)}" + (RED_AGAIN if red_again else "")
    return "\n".join([head, *(f"open: {line}" for line in shown or ["no open review item read"]), f"next: {hand(cfg, rec)}"])


def block(cfg: Config, rec: dict, notify: Optional[Notify] = None, hub: Optional[Hub] = None, red_again: bool = False) -> str:
    """The record blocked at the round cap, its worktree's work pushed to origin first, written, and report_to told once with
    its pull request, open review items and the owner decision; red_again says the one automatic red-CI round already ran."""
    hub = hub or Hub(cfg.github, acts=cfg.state_dir, host=cfg.github_host)
    tree = Path(rec["worktree"]) if rec.get("worktree") else None
    if tree and tree.is_dir() and not rec.get("report"):
        rec.update(dispatch_strand.push(cfg, hub, rec, tree))
    rec.update(state="blocked", stop=dispatch_state.ROUND_CAP, note=f"{reason(cfg)}: {hand(cfg, rec)}")
    for mark in RETAKEN:
        rec.pop(mark, None)
    dispatch_state.write(cfg.state_dir, rec)
    if not rec.get("cap_told"):
        items = open_items(cfg, hub, rec["pr"]) if rec.get("pr") else []
        (notify or notifier(cfg))(f"dispatch:{rec['item']}:round-cap", text(cfg, rec, items, red_again))
        rec.update(cap_told=True, reported=dispatch_state.stamp())
        dispatch_state.write(cfg.state_dir, rec)
    return f"{rec['item']} blocked: {reason(cfg)}"
