"""The job deny rules that refuse a shell sleep, or a sleep loop, that clearly outlasts the job's tool-call budget, before the call runs and trips the budget (ADR-0143), and a sleep that polls a background command's output file (ADR-0191)."""

from pathlib import Path
from typing import Dict, List, Optional

REPO_ROOT = Path(__file__).resolve().parent.parent
TIMEOUT_MS = 86400000
SHORT_SECONDS = 60
UNITS = (("m", 60), ("h", 3600), ("d", 86400))
SLEEP = r"(?<![\w-])sleep\s+"


def above(n: int, lead: bool = True) -> str:
    """A regular expression for the decimal whole numbers greater than n."""
    text = str(n)
    parts = [r"[1-9]\d{%d,}" % len(text)]
    for i, digit in enumerate(text):
        if digit != "9":
            parts.append(text[:i] + f"[{int(digit) + 1}-9]" + r"\d{%d}" % (len(text) - i - 1))
    return ("(?<![\\d.])" if lead else "") + "(?:" + "|".join(parts) + ")(?!\\d)"


def _single(limit: int) -> str:
    """One sleep whose own time passes the limit, in seconds, minutes, hours or days, or a PowerShell Start-Sleep."""
    words = r"(?:(?<![\w-])sleep|Start-Sleep(?:\s+-(?:s|Seconds))?)\s+"
    parts = [words + above(limit) + r"(?:\.\d+)?s?(?![\w.])"]
    parts += [SLEEP + above(limit // size) + rf"(?:\.\d+)?{unit}(?![\w.])" for unit, size in UNITS]
    return "|".join(parts)


def _endless() -> str:
    """A loop that never ends on its own (no break, exit or return in the command) and sleeps."""
    loop = r"(?:while\s+(?:true|:|\[\s*1\s*\]|\(\(\s*1\s*\)\))|until\s+false|for\s*\(\(\s*;\s*;\s*\)\))"
    return loop + r"(?![\s\S]*\b(?:break|exit|return)\b)[\s\S]*?(?<![\w-])sleep\b"


def _counted(limit: int) -> str:
    """A loop of a stated count (seq, a brace range, -lt or -le) whose sleeps add up past the limit."""
    groups: Dict[int, List[str]] = {}
    for step in range(1, SHORT_SECONDS + 1):
        groups.setdefault(limit // step, []).append(str(step))
    steps = [(count, "(?:" + "|".join(sorted(group, key=int)) + ")(?![\\d.])") for count, group in groups.items()]
    steps.append((limit // (SHORT_SECONDS + 1), above(SHORT_SECONDS)))
    head = r"(?:\bseq\s+(?:1\s+)?|\{1\.\.|-l[te]\s+)"
    return head + "(?:" + "|".join(above(count, lead=False) + r"[\s\S]{0,300}?" + SLEEP + step + r"s?(?![\w.])"
                                   for count, step in steps) + ")"


def precheck(root: Path = REPO_ROOT) -> str:
    """The precheck command a job runs, named in the poll rule's message."""
    return f"python {root.as_posix()}/agent_tools precheck"


def poll_rule(root: Path = REPO_ROOT) -> dict:
    """The rule that refuses a sleep in the same command as a read of a background command's output file (`<id>.output`),
    the poll a job falls into when its precheck outlasts the shell call's timeout and is moved to the background; its
    message names the one blocking wait instead. Two lookaheads from the start, so a long command costs one pass."""
    return {"id": "job-no-output-poll", "tools": ["shell"],
            "match": r"(?is)\A(?=[\s\S]*?" + SLEEP + r")(?=[\s\S]*?\.output(?![\w.]))",
            "message": "no sleep to poll a background command's .output file: wait in one blocking call instead, the same "
                       f"command again in the foreground with the shell tool's timeout at {TIMEOUT_MS} ms (for the "
                       f"precheck: {precheck(root)}); it queues behind the run still going and returns when it ends, and "
                       "that queue wait does not count toward your budgets"}


def rules(minutes: Optional[float], root: Path = REPO_ROOT) -> List[dict]:
    """The poll rule, and the rule for the tool-call budget in minutes when the job has such a budget."""
    if not minutes:
        return [poll_rule(root)]
    limit = int(minutes * 60)
    return [poll_rule(root), {"id": "job-no-long-sleep", "tools": ["shell"],
             "match": "(?is)" + "|".join(f"(?:{p})" for p in (_single(limit), _endless(), _counted(limit))),
             "message": f"no sleep or sleep loop that passes the tool-call budget of {minutes:g} minutes: the wait for a running "
                        "verify queues inside the verify command and does not count toward your budgets, so run it in one "
                        "foreground call and wait there; do not poll with sleep"}]
