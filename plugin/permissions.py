"""Merges the base permissions into a client's settings.json: the plugin's commands and read-only git allowed, secret files unreadable; entries already there stay."""

import copy
from typing import Dict, List, Optional, Tuple

from plugin import settings_hooks

ALLOW = ("Bash({python} {llmorch}/agent_tools:*)", "Bash(python -m pytest:*)", "Bash(pytest:*)",
         "Bash(git status:*)", "Bash(git diff:*)", "Bash(git log:*)", "Bash(git show:*)", "Bash(git blame:*)",
         "Bash(git ls-files:*)", "Bash(git rev-parse:*)")
DENY = ("Read(**/.env)", "Read(**/*.sqlite)")


def _list(data: dict, key: str) -> List[str]:
    found = data.get("permissions", {}).get(key, [])
    if not isinstance(found, list) or not all(isinstance(x, str) for x in found):
        raise settings_hooks.SettingsError(f"settings permissions.{key} must be a list of rule strings; fix it, then rerun")
    return found


def _allow(llmorch: str, absolute: Optional[str], python: str) -> List[str]:
    forms = [llmorch] if absolute is None or absolute == llmorch else [llmorch, absolute]
    out: List[str] = []
    for rule in ALLOW:
        rule = rule.replace("{python}", settings_hooks.shell_word(python))
        for made in [rule.replace("{llmorch}", f) for f in forms] if "{llmorch}" in rule else [rule]:
            if made not in out:
                out.append(made)
    return out


def merge(data: dict, llmorch: str, absolute: Optional[str] = None,
          python: Optional[str] = None) -> Tuple[dict, Dict[str, List[str]]]:
    """The settings with each wanted rule present, and the rules added under allow and deny; no rule is removed or reordered.
    The agent_tools rule is written for llmorch (relative to the target) and, when given, for absolute (a forward-slash path),
    behind python (the interpreter on PATH by default, settings_hooks.interpreter)."""
    if not isinstance(data.get("permissions", {}), dict):
        raise settings_hooks.SettingsError("settings permissions must be an object; fix it, then rerun")
    out, added = copy.deepcopy(data), {}
    allow = _allow(llmorch, absolute, python or settings_hooks.interpreter())
    for key, wanted in (("allow", allow), ("deny", list(DENY))):
        have = _list(data, key)
        added[key] = [r for r in wanted if r not in have]
        if added[key]:
            out.setdefault("permissions", {})[key] = [*have, *added[key]]
    return out, added


ATTRIBUTION = {"commit": "", "pr": "", "sessionUrl": False}


def with_attribution(data: dict) -> Tuple[dict, str]:
    """The settings with the attribution object that drops the commit trailer, the pull request text and the session link
    (never the bare false, which older versions reject along with the whole file); a value already there is kept:
    added, unchanged or kept."""
    if "attribution" in data:
        return data, "unchanged" if data["attribution"] == ATTRIBUTION else "kept"
    return {**copy.deepcopy(data), "attribution": dict(ATTRIBUTION)}, "added"
