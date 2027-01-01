"""M-83's separate UI-copy read (ui-copy-read1) and a review's run of it behind LLMORCH_UI_COPY_READ (ADR-0239)."""

import json
import os
import re
from pathlib import Path
from typing import Callable, List, Optional, Tuple

from llmorch import ui_copy_prompt

ENV = "LLMORCH_UI_COPY_READ"
MODEL = "laguna-xs-2.1"
ATTEMPTS = 3
LABEL = "ui-copy-read1"
ASK = "Reply with only a JSON list of these nits, each one a string; reply [] when there are none."
SYSTEM = ui_copy_prompt.NOTE + "\n" + ASK
LANES = Path(__file__).resolve().parent.parent / "profiles" / "havne" / "lanes.json"
FILE_HEADER = re.compile(r"^diff --git a/(.*) b/(.*)$")


def ui_globs(lanes: Path = LANES) -> List[str]:
    """The prose.ui_sources globs of a lanes.json."""
    return [s["glob"] for s in json.loads(lanes.read_text(encoding="utf-8"))["prose"]["ui_sources"]]


def glob_re(glob: str) -> "re.Pattern[str]":
    """A glob as git's :(glob) magic reads it: `*` and `?` stay inside one folder, `**/` is any folders or none, a
    trailing `/**` is everything inside."""
    out, i = "", 0
    while i < len(glob):
        if glob.startswith("**/", i):
            out, i = out + "(?:.*/)?", i + 3
        elif glob.startswith("/**", i) and i + 3 == len(glob):
            out, i = out + "/.*", i + 3
        elif glob[i] == "*":
            out, i = out + "[^/]*", i + 1
        elif glob[i] == "?":
            out, i = out + "[^/]", i + 1
        else:
            out, i = out + re.escape(glob[i]), i + 1
    return re.compile(out + r"\Z")


def narrow(diff: str, globs: List[str]) -> str:
    """The diff's file sections whose old or new path matches a glob, in their order; text before the first
    section, and any diff with no `diff --git` header, is dropped."""
    pats = [glob_re(g) for g in globs]
    keep, out = False, []
    for line in diff.splitlines(keepends=True):
        m = FILE_HEADER.match(line.rstrip("\r\n"))
        if m:
            keep = any(p.match(path) for p in pats for path in m.groups())
        if keep:
            out.append(line)
    return "".join(out)


def prompt(diff: str, globs: Optional[List[str]] = None) -> Tuple[str, str]:
    """(system, user) for one read: the note and the ask, then the narrowed diff as the only input."""
    return SYSTEM, narrow(diff, ui_globs() if globs is None else globs)


_NOT_JSON = object()


def _json(text: str) -> object:
    try:
        return json.loads(text)
    except ValueError:
        return _NOT_JSON


def parse(reply: str) -> Optional[List[str]]:
    """The nits a reply lists, each as a string, or None when it holds no JSON list: the whole reply when it is JSON
    (an object is no list), else the span from its first `[` to its last `]` (a fenced or prefaced list). An item
    that is no string is kept as its JSON text with non-ASCII characters as they are, so a quoted UI string still
    matches its diff line."""
    text = reply.strip()
    found = _json(text)
    if found is _NOT_JSON and "[" in text and "]" in text:
        found = _json(text[text.index("["):text.rindex("]") + 1])
    if not isinstance(found, list):
        return None
    return [x if isinstance(x, str) else json.dumps(x, ensure_ascii=False) for x in found]


Chat = Callable[[str, str], Tuple[str, dict]]


def enabled() -> bool:
    """The review's read is on only when LLMORCH_UI_COPY_READ is 1."""
    return os.environ.get(ENV, "") == "1"


def chat(system: str, user: str) -> Tuple[str, dict]:
    """One read on the local Ollama as M-83 measured it (raw_call.chat: temperature 0.7, no JSON mode)."""
    from eval_harness import raw_call
    return raw_call.chat(MODEL, system, user, json_mode=False)


def profile_globs(folder: Path) -> List[str]:
    """The prose.ui_sources globs of the profile folder's lanes.json; empty when it has none or cannot be read."""
    try:
        return [g for g in ui_globs(Path(folder) / "lanes.json") if isinstance(g, str)]
    except (OSError, ValueError, KeyError, TypeError):
        return []


def review_read(diff: str, folder: Path, send: Optional[Chat] = None) -> dict:
    """The record entry of a review's UI-copy read, or {} when the setting is off or no file of the diff matches the
    profile's prose.ui_sources. Up to ATTEMPTS calls, a failed or refused one retried, as M-83's runner; status is
    "read" with the nits, or "failed" with none. Never raises: a call that raises is a failed read."""
    if not enabled():
        return {}
    user = narrow(diff, profile_globs(folder))
    if not user.strip():
        return {}
    calls: List[dict] = []
    nits = None
    try:
        for attempt in range(ATTEMPTS):
            reply, info = (send or chat)(SYSTEM, user)
            calls.append({"attempt": attempt, "reply": reply, "info": info})
            nits = None if info.get("error") else parse(reply)
            if nits is not None:
                break
    except Exception as exc:  # noqa: BLE001  # the review matters more than its extra read
        calls.append({"attempt": len(calls), "reply": "", "info": {"error": f"{type(exc).__name__}: {exc}"}})
        nits = None
    return {"label": LABEL, "model": MODEL, "status": "failed" if nits is None else "read",
            "nits": nits or [], "calls": calls}
