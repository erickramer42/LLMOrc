"""The draft pull request the runner opens for a job that did not finish, at a head the job itself pushed, never armed."""

import subprocess
from pathlib import Path
from typing import Callable, Optional

from tasks import dispatch_end, dispatch_pause, dispatch_readback, dispatch_unpushed
from tasks.dispatch_config import Config
from tasks.dispatch_hub import Hub, HubError

ENDS = ("stopped", "lost", "blocked")
LINE = ("This job did not finish: it ended {ended} at {head}, the last head it pushed. The runner opened this draft; "
        "read the branch before review, and expect the work to be partial.")
NO_BODY = "The job wrote no pull request body."
SHOWN = 300


def due(rec: dict) -> bool:
    """Whether a draft may be opened for the record, its state the one the job ended in: a task's stop, loss or block with
    no pull request on record, no batch member (whose pull request is the batch's) or report job, and no fresh-context
    handover the dispatcher continues by itself (dispatch_pause.continues), whose next round opens its own."""
    return (rec["state"] in ENDS and rec["kind"] == "task" and not rec.get("pr") and not rec.get("batch")
            and not rec.get("report") and not dispatch_pause.continues(rec))


def body(rec: dict, ended: str, head: str, text: str) -> str:
    """The draft's body: the Design intent first when the record has one (dispatch_end.wanted_body), the line that the job
    did not finish, then the body file the job wrote, if any."""
    rest = "\n\n".join((LINE.format(ended=ended, head=head[:7]), text.strip() or NO_BODY))
    return (dispatch_end.wanted_body(rest, rec, None) if rec.get("intent") else rest) + "\n"


def open_draft(cfg: Config, hub: Optional[Hub], rec: dict, tree: Path, note: Optional[str],
               run: Callable = subprocess.run) -> dict:
    """The change for opening the draft of an unfinished job, its record holding the state it ended in (`due`), the job's
    own `.dispatch-body.md` read first,
    so call it before that file is cleared. Opened when the worktree is clean, its HEAD is not a head the runner pushed
    (`rescued`, `round_pushed`) and origin's branch is at that HEAD (dispatch_readback.holds), and GitHub lists no open pull
    request for the branch: through hub.create, whose text checks refuse what they refuse, then read back as a draft. The
    change holds `pr`, `unfinished_pr`, the head and the note with the opening said; `unfinished_pr_failed` with why when it
    could not be opened. `unfinished_tried` keeps the head tried, so a later sweep does not try it again. Nothing when none
    is due, origin's head differs, a pull request is open or GitHub cannot say."""
    if hub is None or not due(rec) or not tree.is_dir():
        return {}
    head = dispatch_readback.head_of(tree, run)
    if not head or head in (rec.get("rescued"), rec.get("round_pushed"), rec.get("unfinished_tried")):
        return {}
    if dispatch_unpushed.dirty(tree, run) or not dispatch_readback.holds(tree, rec["branch"], head, run):
        return {}
    try:
        if hub.for_branch(rec["branch"]):
            return {}
    except HubError:
        return {}
    path = tree / dispatch_unpushed.BODY_FILE
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        text = ""
    tried = {"unfinished_tried": head}
    labels = [cfg.safety_label] if rec.get("safety") and cfg.safety_label else []
    try:
        number = hub.create(rec["branch"], dispatch_end._title(cfg, rec, run), body(rec, rec["state"], head, text), cfg.trunk, labels)
        pull = hub.view(number)
    except (HubError, OSError) as exc:
        return {**tried, "unfinished_pr_failed": " ".join(str(exc).split())[:SHOWN]}
    if not pull["draft"]:
        return {**tried, "pr": number, "unfinished_pr_failed": f"#{number} did not read back as a draft"}
    path.unlink(missing_ok=True)
    said = f"draft #{number} opened at {head[:7]}: the job did not finish"
    return {**tried, "pr": number, "head": head, "unfinished_pr": number, "note": f"{note}; {said}" if note else said}
