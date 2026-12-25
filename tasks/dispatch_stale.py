"""Queued items that need no job: the branch is already on the remote and the dispatcher did not push it, or a merged job (a report job for a report item) did this text."""

import subprocess
from typing import Callable, List, Optional

from tasks import dispatch_queue, dispatch_source, dispatch_state
from tasks.dispatch_config import Config

STATE = "stale"


def _remote_branch(cfg: Config, branch: str, run: Callable) -> bool:
    """Whether origin has the branch; a failed read says no, and the start's own fetch then reports the trouble."""
    out = run(["git", "-C", str(cfg.repo), "ls-remote", "--heads", "origin", branch], capture_output=True, text=True,
              encoding="utf-8", check=False)
    return out.returncode == 0 and bool((out.stdout or "").strip())


def reason(cfg: Config, item: dispatch_queue.Item, records: List[dict], run: Callable = subprocess.run) -> Optional[str]:
    """Why the item must not start, or None. An item with a job record never reaches here, so a branch of its name on the remote was pushed by someone else."""
    done = "reported" if item.report else "merged"
    twin = next((r for r in records if r["state"] == done and bool(r.get("report")) == item.report and r["item"] != item.id
                 and r["text"] == item.text), None)
    if twin:
        return f"same text as {twin['item']}, which {'reported' if item.report else 'merged as #' + str(twin.get('pr'))}"
    branch = dispatch_state.branch_for(item.id, records)
    if _remote_branch(cfg, branch, run):
        return f"branch {branch} is on the remote and the dispatcher did not push it"
    return None


def skip(cfg: Config, item: dispatch_queue.Item, why: str, notify: Callable[[str, str], str]) -> dict:
    """The item's record written as stale with the reason, and report_to told in one line."""
    rec = dispatch_state.new_record(item.id, "task", item.text, item.model, item.effort, item.safety, item.area, intent=item.intent, report=item.report, docs=item.docs)
    if item.key:
        rec["roadmap"] = item.key
    rec.update(state=STATE, note=why, ended=dispatch_state.stamp())
    said = dispatch_source.settle(cfg, rec, STATE)
    dispatch_state.write(cfg.state_dir, rec)
    notify(f"dispatch:{item.id}:stale", f"{item.id} not started, stale: {why}; {said or 'drop its line from the roadmap'}")
    return rec
