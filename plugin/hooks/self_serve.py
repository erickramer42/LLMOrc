"""A message asking an outside coordinator to review a pull request that pr-watch's flow already holds is refused from the stored action list, no network (ADR-0159)."""

import json
import os
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Optional

ASK = re.compile(r"\b(review|re-?read|approve)\b[^.\n#]{0,24}#(\d+)", re.I)
STALE_MINUTES = 20


def actions_path(project: str) -> Path:
    base = os.environ.get("LLMORCH_RECORDS_DIR") or Path(__file__).resolve().parents[2] / "mcp_records"
    return Path(base) / "pr_watch" / f"{project}.actions.json"


def stored(project: str, now: datetime) -> Optional[dict]:
    """The project's stored action list, or None when it is missing, unreadable or older than STALE_MINUTES."""
    try:
        actions = json.loads(actions_path(project).read_text(encoding="utf-8"))
        written = datetime.strptime(actions["written_utc"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    except (OSError, ValueError, KeyError, TypeError):
        return None
    return actions if isinstance(actions.get("items"), list) and now - written <= timedelta(minutes=STALE_MINUTES) else None


def in_flow(actions: dict, number: int, now: datetime) -> Optional[str]:
    """What pr-watch's flow is doing with the pull request, or None when it holds nothing or a wait ran past its limit."""
    from tasks import pr_actions

    items = [i for i in actions["items"] if isinstance(i, dict) and i.get("pr") == number]
    try:
        if not items or any(pr_actions.is_red(i, now) for i in items):
            return None
        held = [i for i in items if i["what"] == "read" or i["move"] in (pr_actions.WORKER, pr_actions.CHECKS)]
        return held[0]["state"] if held else None
    except (KeyError, ValueError, TypeError):
        return None


def refusal(message: str, to: str, project: str, now: Optional[datetime] = None) -> Optional[str]:
    now = now or datetime.now(timezone.utc)
    asked = ASK.search(message)
    actions = stored(project, now) if asked else None
    state = in_flow(actions, int(asked[2]), now) if actions else None
    if state is None:
        return None
    return (f"denied: #{asked[2]} is in pr-watch's flow ({state}), so {to} does not review it by hand. "
            f"`python -m tasks pr-actions --project {project}` shows whose move it waits on; wait for it, "
            f"and message {to} only when it stays past its wait.")
