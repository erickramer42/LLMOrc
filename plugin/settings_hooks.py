"""Merges the coordination hooks into a client's settings.json and takes them out again; hooks it does not own stay."""

import copy
import json
import re
from pathlib import Path
from typing import Dict, List, NamedTuple, Optional, Tuple

SCRIPTS = ("start_gate", "deny_commands", "state_check", "ci_inbox")
OURS = re.compile(r"plugin/hooks/(" + "|".join(SCRIPTS) + r")\.py\b")
EDITS = "Bash|PowerShell|Edit|Write|NotebookEdit|MultiEdit"


class SettingsError(ValueError):
    """A settings file the merge cannot work with; the message says why."""


class Hook(NamedTuple):
    event: str
    matcher: Optional[str]
    script: str
    command: str


def wanted(llmorch: str, args: str, deny: bool, inbox: bool) -> List[Hook]:
    base = llmorch if re.match(r"(/|[A-Za-z]:)", llmorch) else f"$CLAUDE_PROJECT_DIR/{llmorch}"

    def command(script: str, extra: str = "") -> str:
        return f'python "{base}/plugin/hooks/{script}.py" {args}{extra}'

    out = [Hook("PreToolUse", "SendMessage", "start_gate", command("start_gate"))]
    if deny:
        out.append(Hook("PreToolUse", EDITS, "deny_commands", command("deny_commands")))
    out += [Hook("PostToolUse", "Edit|Write", "state_check", command("state_check", " --hook")),
            Hook("SessionStart", None, "state_check", command("state_check", " --session"))]
    if inbox:
        out.append(Hook("SessionStart", None, "ci_inbox", command("ci_inbox")))
    return out


def read(path: Path) -> dict:
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise SettingsError(f"cannot read {path}: {exc}; fix or remove the file, then rerun") from None
    if not isinstance(data, dict) or not isinstance(data.get("hooks", {}), dict):
        raise SettingsError(f"{path} must be a JSON object whose \"hooks\" is an object; fix it, then rerun")
    return data


def render(data: dict) -> str:
    return json.dumps(data, indent=2, ensure_ascii=False) + "\n"


def _groups(data: dict, event: str) -> List[dict]:
    groups = data.get("hooks", {}).get(event, [])
    if not isinstance(groups, list) or not all(isinstance(g, dict) and isinstance(g.get("hooks", []), list)
                                               for g in groups):
        raise SettingsError(f"settings hooks.{event} must be a list of {{matcher, hooks}} objects; fix it, then rerun")
    return groups


def _ours(hook, script: Optional[str] = None) -> bool:
    found = OURS.search(hook.get("command") or "") if isinstance(hook, dict) else None
    return bool(found) and script in (None, found.group(1))


def _find(groups: List[dict], script: str) -> Optional[Tuple[dict, dict]]:
    for g in groups:
        for h in g.get("hooks", []):
            if _ours(h, script):
                return g, h
    return None


def merge(data: dict, hooks: List[Hook]) -> Tuple[dict, List[dict]]:
    """The settings with each hook present once, and what happened to each: added, updated or unchanged."""
    out, report = copy.deepcopy(data), []
    for hook in hooks:
        groups = _groups(out, hook.event)
        found = _find(groups, hook.script)
        state = "added"
        if found and found[0].get("matcher") == hook.matcher:
            state = "unchanged" if found[1].get("command") == hook.command else "updated"
            found[1].update({"type": "command", "command": hook.command})
        else:
            if found:
                found[0]["hooks"].remove(found[1])
                if not found[0]["hooks"]:
                    groups.remove(found[0])
                state = "updated"
            entry = {"type": "command", "command": hook.command}
            group = {"hooks": [entry]} if hook.matcher is None else {"matcher": hook.matcher, "hooks": [entry]}
            out.setdefault("hooks", {}).setdefault(hook.event, []).append(group)
        report.append({"event": hook.event, "hook": hook.script, "state": state})
    return out, report


def remove(data: dict) -> Tuple[dict, List[dict]]:
    """The settings without any hook this plugin owns, and the ones taken out."""
    out, report = copy.deepcopy(data), []
    for event in list(out.get("hooks", {})):
        kept = []
        for group in _groups(out, event):
            mine = [h for h in group.get("hooks", []) if _ours(h)]
            report += [{"event": event, "hook": OURS.search(h["command"]).group(1), "state": "removed"} for h in mine]
            group["hooks"] = [h for h in group.get("hooks", []) if not _ours(h)]
            if group["hooks"] or not mine:
                kept.append(group)
        if kept:
            out["hooks"][event] = kept
        else:
            del out["hooks"][event]
    if report and not out["hooks"]:
        del out["hooks"]
    return out, report


def plan(path: Path, hooks: Optional[List[Hook]]) -> Tuple[dict, dict, List[dict]]:
    """The file's settings now, after, and the report; no hooks means remove ours."""
    before = read(path)
    after, report = remove(before) if hooks is None else merge(before, hooks)
    return before, after, report


def apply(path: Path, before: dict, after: dict) -> str:
    """Writes the settings, or removes a file that is left empty; returns written, removed or unchanged."""
    if after == before:
        return "unchanged"
    if not after:
        path.unlink()
        try:
            path.parent.rmdir()
        except OSError:
            pass
        return "removed"
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        f.write(render(after))
    return "written"
