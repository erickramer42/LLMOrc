"""The round cap: a job lineage runs at most round_cap fix rounds, whatever path starts them, then ends blocked on an owner decision; `dispatch fix <pr> --extra` runs one more round (ADR-0143)."""

from pathlib import Path
from typing import List, Optional

from tasks import dispatch_batch_areas, dispatch_end, dispatch_state, dispatch_strand, pr_actions
from tasks.board import Board
from tasks.dispatch_config import Config
from tasks.dispatch_hub import Hub, HubError
from tasks.dispatch_notify import Notify, notifier

RETAKEN = ("prepare_failed", "prepare_memory", "transient", "fix_due", "fix_due_asked", "fix_due_note", "queued")


def reached(cfg: Config, records: List[dict], item: str) -> bool:
    """Whether the item's lineage has run round_cap fix rounds, not counting the rounds a person asked past the cap with
    `--extra`, so no path starts another. For batches closed as one pull request the rounds are the pull request's,
    whichever member each went to (dispatch_batch_areas.same, ADR-0189)."""
    rec = dispatch_state.latest(records, item)
    seen = {(r["item"], r["round"]): r for r in records if rec is not None and dispatch_batch_areas.same(rec, r)}
    asked = sum(1 for r in seen.values() if r.get("cap_extra") and r["kind"] == "fix" and dispatch_state.spent(r))
    ran = sum(dispatch_state.fix_rounds_run(records, name) for name in {name for name, _ in seen})
    return ran - asked >= cfg.round_cap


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


def text(cfg: Config, rec: dict, items: List[str]) -> str:
    """The notice to report_to: the job, its pull request, the cap, its open items as room allows, and the owner decision."""
    room = max(cfg.report_lines - 2, 1)
    shown = items[:room] if len(items) <= room else [*items[:room - 1], f"{len(items) - room + 1} more open items"]
    pr = f"#{rec['pr']}" if rec.get("pr") else "no pull request"
    head = f"{rec['item']} {pr} blocked: {reason(cfg)}"
    return "\n".join([head, *(f"open: {line}" for line in shown or ["no open review item read"]), f"next: {hand(cfg, rec)}"])


def block(cfg: Config, rec: dict, notify: Optional[Notify] = None, hub: Optional[Hub] = None) -> str:
    """The record blocked at the round cap, its worktree's work pushed to origin first, written, and report_to told once with
    its pull request, open review items and the owner decision."""
    hub = hub or Hub(cfg.github, acts=cfg.state_dir)
    tree = Path(rec["worktree"]) if rec.get("worktree") else None
    if tree and tree.is_dir() and not rec.get("report"):
        rec.update(dispatch_strand.push(cfg, hub, rec, tree))
    rec.update(state="blocked", stop=dispatch_state.ROUND_CAP, note=f"{reason(cfg)}: {hand(cfg, rec)}")
    for mark in RETAKEN:
        rec.pop(mark, None)
    dispatch_state.write(cfg.state_dir, rec)
    if not rec.get("cap_told"):
        items = open_items(cfg, hub, rec["pr"]) if rec.get("pr") else []
        (notify or notifier(cfg))(f"dispatch:{rec['item']}:round-cap", text(cfg, rec, items))
        rec.update(cap_told=True, reported=dispatch_state.stamp())
        dispatch_state.write(cfg.state_dir, rec)
    return f"{rec['item']} blocked: {reason(cfg)}"
