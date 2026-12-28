"""M-83's separate UI-copy read (ui-copy-read1): the +ui-copy1 note and a JSON-list ask on the diff narrowed to prose.ui_sources, no reviewer template."""

import json
import re
from pathlib import Path
from typing import List, Optional, Tuple

from llmorch import ui_copy_prompt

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
