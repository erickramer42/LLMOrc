"""A job's pull request stays the dispatcher's until it is merged or closed: one that someone carried on after the job's run ended short is read again at its events, and `dispatch fix` takes the pull request of any ended job (ADR-0143)."""

from datetime import datetime
from typing import Optional

from tasks import dispatch_batch, dispatch_end, dispatch_state, dispatch_stop
from tasks.dispatch_config import Config
from tasks.dispatch_hub import Hub, HubError

ENDED = ("blocked", "stopped", "unfinished")
FOUND = ("blocked", "stopped", "failed", "lost", "unfinished")
NOT_THE_RUN = (dispatch_stop.STOP, "fix_rounds", dispatch_state.ROUND_CAP)


def run_ended(rec: dict) -> bool:
    """Whether the job's own run ended short (a fault, a budget stop, uncommitted work, a start that failed), not a rule the
    job broke, a person's stop or the fix-round cap."""
    if rec["state"] not in ENDED or rec.get("stop") in NOT_THE_RUN:
        return False
    return bool(rec.get("fault") or rec.get("stop") or rec.get("transient") or rec.get("config") or rec["state"] == "unfinished")


def _when(text: object) -> Optional[datetime]:
    try:
        got = datetime.fromisoformat(str(text).replace("Z", "+00:00"))
    except ValueError:
        return None
    return got if got.tzinfo else got.astimezone()


def carried_on(hub: Hub, rec: dict) -> bool:
    """Whether someone carried on the pull request of a job whose run ended short: its head is a commit made after the run
    ended, on top of the job's last push when the record has one; a head adopted at an earlier event counts while the record
    stays ended. False for a rewrite, for a head the job itself can have pushed, and when GitHub cannot be read."""
    if not rec.get("pr") or not run_ended(rec):
        return False
    if rec.get("adopted") and rec.get("head") == rec["adopted"][-1]:
        return True
    try:
        pull, commits = hub.view(rec["pr"]), hub.commits(rec["pr"])
    except HubError:
        return False
    shas = [sha for sha, _ in commits]
    mine, head = rec.get("head"), pull["head"]
    if pull["state"] != "OPEN" or head not in shas:
        return False
    if mine and mine != head and (mine not in shas or shas.index(head) < shas.index(mine)):
        return False
    made, ended = _when(dict(commits)[head]), _when(rec.get("ended"))
    return made is not None and ended is not None and made > ended


def takes(rec: dict) -> bool:
    """Whether `dispatch fix` takes this ended job's pull request, whatever ended the job; an unverified job's once it reads
    (dispatch.handle_pull checks that)."""
    return rec["state"] in (*ENDED, "unverified") and bool(rec.get("pr"))


def reads(hub: Hub, number: int) -> bool:
    """Whether the pull request reads now: `dispatch fix` takes an unverified job's pull request only then, else the end recheck runs."""
    try:
        hub.view(number)
    except HubError:
        return False
    return True


def stays(rec: dict) -> bool:
    """Whether the job is one a person stopped: it takes a fix round when asked and never the pull request's state."""
    return rec["state"] == "stopped" and rec.get("stop") == dispatch_stop.STOP


def lifted(rec: dict, changes: dict, asked: bool = False) -> dict:
    """The changes of a record that leaves its ended state for the one its pull request is in: the fix-round cap and the
    passing-cause mark go, so neither is read as this state's; a budget stop stays in the record for the counts. A state a
    person's `dispatch fix` gave it is stamped in `taken`, which `m68` counts as that person's step."""
    out = dict(changes)
    if asked and out.get("state") not in (None, rec["state"]):
        out["taken"] = dispatch_state.stamp()
    if rec.get("stop") in ("fix_rounds", dispatch_state.ROUND_CAP):
        out.setdefault("stop", None)
    if rec.get("transient"):
        out.setdefault("transient", False)
    return out


def by_branch(cfg: Config, hub: Hub, records: list, branch: str) -> Optional[dict]:
    """The ended job on this branch, or the batch member on its batch branch, with no pull request on record that now has an
    open one, which its record takes; None when the branch is no such job's or has no open pull request."""
    for rec in dispatch_state.latest_per_item(records):
        if rec["state"] not in FOUND:
            continue
        if rec.get("batch") and _batch_pull(cfg, hub, records, rec, branch):
            return rec
        if rec["branch"] == branch and dispatch_end.find_pull(cfg, hub, rec):
            return rec
    return None


def _batch_pull(cfg: Config, hub: Hub, records: list, rec: dict, branch: str) -> bool:
    """An ended batch member takes the open pull request of its own branch, or of its batch branch when it is the batch's one
    member with no pull request, and leaves the batch as a member that ended another way does at a fill; on the batch branch
    that branch becomes the record's. False for any other branch and when GitHub cannot be read."""
    target = dispatch_batch.branch(rec["batch"])
    if branch not in (rec["branch"], target) or rec["kind"] != "task" or rec.get("pr") or rec.get("report"):
        return False
    if branch == target and [r["item"] for r in dispatch_batch.forming(records).get(rec["batch"], [])] != [rec["item"]]:
        return False
    try:
        numbers = hub.for_branch(branch)
        pull = hub.view(numbers[0]) if numbers else None
    except HubError:
        return False
    if pull is None:
        return False
    rec.update(pr=pull["number"], head=pull["head"], found_pr=True, batch=None, left_batch=rec["batch"])
    if branch != rec["branch"]:
        rec.update(member_branch=rec["branch"], branch=branch)
    dispatch_state.write(cfg.state_dir, rec)
    return True
