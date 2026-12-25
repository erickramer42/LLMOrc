"""Whether the dispatcher has a live job on a dispatch/ branch a push names, read from its own job records; the dispatcher's modules load only when a push names such a branch."""

import json
import re
from typing import List, Optional

from plugin.hooks import common

PUSH = re.compile(r"\bgit\b[^;&|\n]*\spush\b[^;&|\n]*")
BRANCH = re.compile(r"(?<![\w.-])(dispatch/[^\s;&|'\":]+)")
NEEDS = {"item", "round", "state", "branch"}


class StateError(RuntimeError):
    """The dispatcher's job records cannot be read; the message names the cause."""


def branches(text: str) -> List[str]:
    """The dispatch/ branches the git pushes in the text name, as a bare name, a refspec side or a refs/heads/ path."""
    return [b for seg in PUSH.finditer(text) for b in BRANCH.findall(seg.group())]


def live_on(ns, named: List[str]) -> Optional[str]:
    """The clause naming the first live job whose branch is one of the named; None when none is live or the project has no
    dispatcher; raises StateError when the project's dispatch block or a job record cannot be read."""
    from tasks import dispatch_batch, dispatch_state
    from tasks.dispatch_config import DispatchError, NoDispatch, load
    try:
        cfg = load(ns.project, common.projects_file(ns))
    except NoDispatch:
        return None
    except DispatchError as exc:
        raise StateError(str(exc)) from None
    folder = dispatch_state.jobs_dir(cfg.state_dir)
    try:
        records = [json.loads(p.read_text(encoding="utf-8")) for p in sorted(folder.glob("*.json"))]
    except (OSError, ValueError) as exc:
        raise StateError(f"{folder}: {exc}") from None
    for rec in records:
        if not isinstance(rec, dict) or not NEEDS <= set(rec):
            raise StateError(f"a record in {folder} is not a job record")
        own = {rec["branch"]} | ({dispatch_batch.branch(rec["batch"])} if rec.get("batch") else set())
        if own & set(named) and dispatch_state.live(rec):
            return (f"job {rec['item']} round {rec['round']} is live on {rec['branch']}: wait for it, or end it with "
                    f"python -m tasks dispatch stop {rec['item']} --project {ns.project} --why <text>")
    return None
