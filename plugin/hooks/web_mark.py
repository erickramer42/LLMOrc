"""A dispatcher job's web-use mark, standard library only: the deny hook adds a line before each WebSearch or WebFetch call to a file beside the job's deny file, and the after_web rules read it (ADR-0196)."""

import json
import os
import sys
import time
from pathlib import Path
from typing import Optional

WEB_TOOLS = ("WebSearch", "WebFetch")
JOB_ENV = "LLMORCH_JOB_DENY_FILE"
NAME = "web-use.jsonl"
TEXT_CHARS = 300


def path(env=None) -> Optional[Path]:
    """The job's mark, beside the deny file the runner names in LLMORCH_JOB_DENY_FILE (the job's folder under the state
    folder's job-files, which no job command may name); None outside a job."""
    named = (os.environ if env is None else env).get(JOB_ENV, "").strip()
    return Path(named).parent / NAME if named else None


def used(env=None) -> bool:
    """Whether the job's session has called WebSearch or WebFetch: its mark is there, or the mark cannot be told apart from
    there (a look that fails other than for a missing file), which counts as used; False outside a job."""
    where = path(env)
    if where is None:
        return False
    try:
        os.lstat(where)
    except FileNotFoundError:
        return False
    except Exception:  # trap: a mark that cannot be read counts as used, so a fault never lifts the rule
        return True
    return True


def entry(data: dict, now: Optional[float] = None) -> dict:
    """The mark's line for one call: the tool, the query (WebSearch) or url (WebFetch) cut to TEXT_CHARS, and the UTC time."""
    tool = str(data.get("tool_name") or "")
    given = data.get("tool_input") if isinstance(data.get("tool_input"), dict) else {}
    key = "query" if tool == "WebSearch" else "url"
    stamp = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() if now is None else now))
    return {"tool": tool, key: str(given.get(key) or "")[:TEXT_CHARS], "at": stamp}


def mark(data: dict, env=None, now: Optional[float] = None) -> int:
    """The hook's answer to a WebSearch or WebFetch call: 0 once its line is added to the job's mark (or outside a job), 2
    with the reason on stderr when the line cannot be written, so no web use goes unmarked."""
    where = path(env)
    if where is None:
        return 0
    try:
        with open(where, "a", encoding="utf-8") as out:
            out.write(json.dumps(entry(data, now), sort_keys=True) + "\n")
    except Exception as exc:  # trap: a web call the mark does not hold would lift the after_web rules, so it is refused
        print(f"denied: the job's web-use mark {where} cannot be written ({type(exc).__name__}: {exc}), so this "
              f"{data.get('tool_name')} call is refused: the job goes on without the web", file=sys.stderr)
        return 2
    return 0
