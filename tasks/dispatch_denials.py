"""The denied tool calls of one job's stream for its record: their count, the first, each one's rule id, the hook timeouts."""

import json
import re
from pathlib import Path
from typing import Optional, Tuple

from tasks import dispatch_budget

DENIED = re.compile(r"permission|not allowed|denied", re.I)
DENIAL_CAP = 160


def _first(tool: str, args: object) -> str:
    return f"{tool} {json.dumps(args, sort_keys=True)}"[:DENIAL_CAP]


RULE_IDS = re.compile(r"\(rule ([\w.:-]+(?:, [\w.:-]+)*)\)")
HOOK_NAME = re.compile(r"\bhook error: \[[^\]]*?([\w-]+)\.py\b")
HOOK_LATE = re.compile(r"did not finish\b[^\n]*\bwithin [\d.]+ seconds|\bhook\b[^\n]*\btimed out\b", re.I)
PERMISSION = "permission"


def denial_id(text: str) -> str:
    """The rule id of one refusal: the ids the deny hook names under a job (`(rule <id>, ...)`, the first of them), else
    `hook:<script>` for a hook that names none, else the client's own permission refusal."""
    named = RULE_IDS.findall(text)
    if named:
        return named[-1].split(", ")[0]
    hook = HOOK_NAME.search(text)
    return f"hook:{hook.group(1)}" if hook else PERMISSION


def denials(log: Path) -> Tuple[int, Optional[str]]:
    """The count of tools the client was denied and the first one with its input (denial_record)."""
    rec = denial_record(log)
    return rec["denials"], rec["first_denial"]


def denial_record(log: Path) -> dict:
    """The denials of one job's stream for its record: their count, the first one with its input, the rule id of every one
    in order (denial_id), and the deny hook's own timeouts, counted apart and not as denials, since no rule refused the
    call; from the result's permission_denials and the denied tool_result errors; the one call the budget pause refused is
    not counted."""
    from tasks.dispatch_job import blocks
    try:
        lines = log.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return {"denials": 0, "first_denial": None, "denial_ids": [], "hook_timeouts": 0}
    calls: dict = {}
    seen: dict = {}
    ids: dict = {}
    late = set()
    paused = set()
    for line in lines:
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if not isinstance(event, dict):
            continue
        for block in blocks(event):
            if block.get("type") == "tool_use":
                calls[block.get("id")] = (block.get("name"), block.get("input"))
            elif block.get("type") == "tool_result" and dispatch_budget.PAUSE_MARK in str(block.get("content")):
                paused.add(block.get("tool_use_id"))
            elif block.get("type") == "tool_result" and block.get("is_error") and DENIED.search(str(block.get("content"))):
                text, key = str(block.get("content")), block.get("tool_use_id") or len(seen) + len(late)
                if HOOK_LATE.search(text):
                    late.add(key)
                    continue
                name, args = calls.get(block.get("tool_use_id"), ("?", {}))
                seen.setdefault(key, _first(str(name), args))
                ids.setdefault(key, denial_id(text))
        if event.get("type") == "result":
            for denied in event.get("permission_denials") or []:
                if isinstance(denied, dict) and denied.get("tool_use_id") not in paused | late:
                    key = denied.get("tool_use_id") or len(seen) + len(late)
                    seen.setdefault(key, _first(str(denied.get("tool_name")), denied.get("tool_input")))
                    ids.setdefault(key, PERMISSION)
    return {"denials": len(seen), "first_denial": next(iter(seen.values()), None),
            "denial_ids": [ids[k] for k in seen], "hook_timeouts": len(late)}
