"""Notification hook (permission_prompt): puts one line about the waiting session in the project's shared inbox, the coordinator's, which only reports it and never answers."""

import os
import re
import sys
from pathlib import Path
from typing import Dict, Optional, Tuple

_HERE = Path(__file__).resolve().parent
sys.path[:] = [p for p in sys.path if p and Path(p).resolve() != _HERE]
sys.path.insert(0, str(_HERE.parents[1]))

from plugin.hooks import common, lane_session  # noqa: E402
from tasks import pipe_inbox  # noqa: E402
from tasks.projects import CoordinationRule, ProjectError  # noqa: E402

LINE_CHARS = 360
COMMAND_CHARS = 160
WHO_CHARS = 40
PATH_KEYS = ("file_path", "notebook_path", "path")


def is_coordinator(rule: CoordinationRule, env: Dict[str, str], cwd: str = "") -> bool:
    if rule.role_env is not None:
        return env.get(rule.role_env) == rule.role_value
    return bool(cwd) and pipe_inbox.is_coordinator_checkout(Path(cwd))


def session_lane(rule: CoordinationRule, transcript: str) -> str:
    """The session's name from its transcript, a lane's without its dash ("lane-2" is lane2), or ""."""
    name = lane_session.session_name(Path(transcript)) if transcript else ""
    bare = name.replace("-", "")
    return bare if re.fullmatch(re.escape(rule.lane_prefix) + r"\d+", bare) else name


def lane_of(rule: CoordinationRule, env: Dict[str, str], cwd: str, transcript: str = "") -> str:
    role = env.get(rule.role_env, "").strip() if rule.role_env else ""
    return role or pipe_inbox.lane_name(Path(cwd)) or session_lane(rule, transcript) or Path(cwd).name


def call_text(tool: str, given: dict) -> str:
    """What a prompt is for: a shell call's command, else the tool and the path it names."""
    command = common.text(given.get("command"))
    if command:
        return command
    path = next((common.text(given.get(key)) for key in PATH_KEYS if common.text(given.get(key))), "")
    return f"{tool} {path}".replace("\\", "/").strip()


def line(data: dict, said: str = "", who: str = "", command: str = "") -> str:
    """The alert in at most LINE_CHARS: the reason is cut to fit, never the command, which is cut only past COMMAND_CHARS."""
    cwd = common.text(data.get("cwd")) or os.getcwd()
    who = who or pipe_inbox.lane_name(Path(cwd)) or Path(cwd).name
    said = " ".join((said or common.text(data.get("message"))).split()) or "a permission prompt"
    command = " ".join(command.split())
    if len(command) > COMMAND_CHARS:
        command = command[:COMMAND_CHARS - 3] + "..."
    head = f"{who[:WHO_CHARS]} waits on a permission prompt (report it to the owner; never answer it): "
    tail = f" [{command}]" if command else ""
    return head + said[:LINE_CHARS - len(head) - len(tail)] + tail


def notify(ns, data: dict, said: str = "", environ: Optional[Dict[str, str]] = None,
           call: Optional[Tuple[str, dict]] = None) -> None:
    env = dict(os.environ if environ is None else environ)
    try:
        rule = common.load(ns)
        where = pipe_inbox.inbox_path(common.projects_file(ns), ns.project)
    except Exception as exc:  # trap: a malformed config raises more than ProjectError, and the deny hook's ask must still be answered
        why = str(exc) if isinstance(exc, (ProjectError, OSError)) else f"{type(exc).__name__}: {exc}"
        print(f"prompt_alert: not sent: {why}", file=sys.stderr)
        return
    cwd = common.text(data.get("cwd")) or os.getcwd()
    if is_coordinator(rule, env, cwd):
        return
    transcript = common.text(data.get("transcript_path"))
    call = call or (lane_session.open_call(Path(transcript)) if transcript else None)
    text = line(data, said, lane_of(rule, env, cwd, transcript), call_text(*call) if call else "")
    common.desktop_notice(f"{ns.project}: a session waits", text)
    if where is None:
        return
    why = pipe_inbox.send_texts(where, [text])
    if why:
        print(f"prompt_alert: not sent: {why}", file=sys.stderr)


def main(argv=None, environ: Optional[Dict[str, str]] = None) -> int:
    ns = common.parse(argv)
    data = common.stdin_json()
    if data.get("notification_type", "permission_prompt") != "permission_prompt" or not data.get("message"):
        return 0
    notify(ns, data, environ=environ)
    return 0


if __name__ == "__main__":
    sys.exit(main())
