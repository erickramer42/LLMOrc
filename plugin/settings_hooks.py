"""Merges the coordination hooks into a client's settings.json and takes them out again; hooks it does not own stay."""

import copy
import json
import os
import re
import shutil
import sys
from pathlib import Path
from typing import Callable, List, NamedTuple, Optional, Tuple

SCRIPTS = ("start_gate", "clear_gate", "deny_commands", "state_check", "ci_inbox", "premise_loop", "root_clutter", "where_hint", "message_shape", "prompt_alert", "model_gate", "context_warn", "job_hook", "coord_restart", "wait_loop")
OURS = re.compile(r"plugin/hooks/(" + "|".join(SCRIPTS) + r")\.py\b")
EDITS = "Bash|PowerShell|Edit|Write|NotebookEdit|MultiEdit"
SHELLS = "Bash|PowerShell"
WAITERS = "Bash|PowerShell|Monitor"
MAIN_ROOT = '$(git -C "$CLAUDE_PROJECT_DIR" rev-parse --path-format=absolute --git-common-dir)/..'


class SettingsError(ValueError):
    """A settings file the merge cannot work with; the message says why."""


class Hook(NamedTuple):
    event: str
    matcher: Optional[str]
    script: str
    command: str


def interpreter(which: Callable[[str], Optional[str]] = shutil.which, nt: bool = os.name == "nt",
                executable: Optional[str] = sys.executable) -> str:
    """The Python command an installed entry, hook, skill and allow rule name: the first of python, python3 on PATH on
    Windows (where python3 can be the store's stub), of python3, python elsewhere (stock macOS and Debian have no python);
    else this interpreter's path. Raises SettingsError when there is none."""
    for name in ("python", "python3") if nt else ("python3", "python"):
        if which(name):
            return name
    if executable:
        return Path(executable).as_posix()
    raise SettingsError("neither python3 nor python is on PATH: install Python 3 or put it on PATH, then rerun")


def shell_word(python: str) -> str:
    """The interpreter as one shell word: quoted when its path holds a space."""
    return f'"{python}"' if " " in python else python


def wanted(llmorch: str, args: str, deny: bool, inbox: bool, python: str = "python", matcher: str = EDITS,
           restart: bool = False) -> List[Hook]:
    """The hooks an install merges; restart (the project sets coordination.restart) adds the coordinator's SessionStart
    and Stop hook of ADR-0206, which nothing installs otherwise."""
    base = llmorch if re.match(r"(/|[A-Za-z]:)", llmorch) else f"{MAIN_ROOT}/{llmorch}"

    def command(script: str, extra: str = "") -> str:
        return f'{shell_word(python)} -I "{base}/plugin/hooks/{script}.py" {args}{extra}'

    out = [Hook("PreToolUse", "SendMessage", "start_gate", command("start_gate")),
           Hook("PreToolUse", "Edit|Write|MultiEdit", "clear_gate", command("clear_gate")),
           Hook("PreToolUse", "SendMessage|Agent|Task", "message_shape", command("message_shape")),
           Hook("PreToolUse", "Write|Bash|PowerShell", "root_clutter", command("root_clutter")),
           Hook("PreToolUse", SHELLS, "where_hint", command("where_hint")),
           Hook("PreToolUse", WAITERS, "wait_loop", command("wait_loop")),
           Hook("PreToolUse", None, "model_gate", command("model_gate")),
           Hook("UserPromptSubmit", None, "model_gate", command("model_gate"))]
    if deny:
        out.append(Hook("PreToolUse", matcher, "deny_commands", command("deny_commands")))
    out += [Hook("PostToolUse", "Edit|Write", "state_check", command("state_check", " --hook")),
            Hook("SessionStart", None, "state_check", command("state_check", " --session")),
            Hook("PostToolUse", None, "context_warn", command("context_warn")),
            Hook("PostToolUse", SHELLS, "premise_loop", command("premise_loop")),
            Hook("PostToolUseFailure", SHELLS, "premise_loop", command("premise_loop"))]
    if inbox:
        out.append(Hook("SessionStart", None, "ci_inbox", command("ci_inbox")))
        out.append(Hook("Notification", "permission_prompt", "prompt_alert", command("prompt_alert")))
    if restart:
        out += [Hook("SessionStart", None, "coord_restart", command("coord_restart")),
                Hook("Stop", None, "coord_restart", command("coord_restart"))]
    return out


def job_wanted(llmorch: str, args: str, python: str = "python", matcher: str = EDITS) -> List[Hook]:
    """A dispatcher job's hooks: its tool calls are headless, so the lane gates a job cannot trigger (start_gate, clear_gate,
    model_gate) are left out; message_shape stays on SendMessage, Agent and Task, as a job's message to its coordinator can run
    over its lines, and starts on those calls alone; the rest run as one process per event (plugin/hooks/job_hook.py): the
    deny rules, the root clutter check and the where hint before a call, the context, premise and state checks after it."""
    base = llmorch if re.match(r"(/|[A-Za-z]:)", llmorch) else f"{MAIN_ROOT}/{llmorch}"

    def command(script: str, extra: str = "") -> str:
        return f'{shell_word(python)} -I "{base}/plugin/hooks/{script}.py" {args}{extra}'

    return [Hook("PreToolUse", "SendMessage|Agent|Task", "message_shape", command("message_shape")),
            Hook("PreToolUse", matcher, "job_hook", command("job_hook", " pre")),
            Hook("SessionStart", None, "state_check", command("state_check", " --session")),
            Hook("PostToolUse", None, "job_hook", command("job_hook", " post")),
            Hook("PostToolUseFailure", SHELLS, "premise_loop", command("premise_loop"))]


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


def remove(data: dict, replaces: Optional[List[str]] = None) -> Tuple[dict, List[dict]]:
    """The settings without any hook this plugin owns (or, given replaces, any other hook whose command
    matches one of those expressions), and the ones taken out."""
    out, report = copy.deepcopy(data), []

    def drop(hook) -> bool:
        if replaces is None:
            return _ours(hook)
        return isinstance(hook, dict) and not _ours(hook) and any(
            re.search(p, hook.get("command") or "") for p in replaces)

    for event in list(out.get("hooks", {})):
        kept = []
        for group in _groups(out, event):
            mine = [h for h in group.get("hooks", []) if drop(h)]
            report += [{"event": event, "state": "removed" if replaces is None else "replaced",
                        "hook": OURS.search(h["command"]).group(1) if replaces is None else h["command"]}
                       for h in mine]
            group["hooks"] = [h for h in group.get("hooks", []) if not drop(h)]
            if group["hooks"] or not mine:
                kept.append(group)
        if kept:
            out["hooks"][event] = kept
        else:
            del out["hooks"][event]
    if report and not out["hooks"]:
        del out["hooks"]
    return out, report


def plan(path: Path, hooks: Optional[List[Hook]], replaces: Tuple[str, ...] = ()) -> Tuple[dict, dict, List[dict]]:
    """The file's settings now, after, and the report: the hooks replaces matches taken out, then ours
    merged in; no hooks means remove ours and nothing else."""
    before = read(path)
    if hooks is None:
        after, report = remove(before)
        return before, after, report
    mid, gone = remove(before, list(replaces)) if replaces else (before, [])
    after, report = merge(mid, hooks)
    return before, after, gone + report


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
