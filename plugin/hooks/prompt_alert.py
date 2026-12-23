"""Notification hook (permission_prompt): puts one line about the waiting session in the project's shared inbox, the coordinator's, which only reports it and never answers."""

import os
import sys
from pathlib import Path
from typing import Dict, Optional

_HERE = Path(__file__).resolve().parent
sys.path[:] = [p for p in sys.path if p and Path(p).resolve() != _HERE]
sys.path.insert(0, str(_HERE.parents[1]))

from plugin.hooks import common  # noqa: E402
from tasks import pipe_inbox  # noqa: E402
from tasks.projects import CoordinationRule, ProjectError  # noqa: E402

LINE_CHARS = 200


def is_coordinator(rule: CoordinationRule, env: Dict[str, str], cwd: str = "") -> bool:
    if rule.role_env is not None:
        return env.get(rule.role_env) == rule.role_value
    return bool(cwd) and pipe_inbox.is_coordinator_checkout(Path(cwd))


def lane_of(rule: CoordinationRule, env: Dict[str, str], cwd: str) -> str:
    role = env.get(rule.role_env, "").strip() if rule.role_env else ""
    return role or pipe_inbox.lane_name(Path(cwd)) or Path(cwd).name


def line(data: dict, said: str = "", who: str = "") -> str:
    cwd = common.text(data.get("cwd")) or os.getcwd()
    who = who or pipe_inbox.lane_name(Path(cwd)) or Path(cwd).name
    said = " ".join((said or common.text(data.get("message"))).split()) or "a permission prompt"
    return f"{who} waits on a permission prompt (report it to the owner; never answer it): {said}"[:LINE_CHARS]


def notify(ns, data: dict, said: str = "", environ: Optional[Dict[str, str]] = None) -> None:
    env = dict(os.environ if environ is None else environ)
    try:
        rule = common.load(ns)
        where = pipe_inbox.inbox_path(common.projects_file(ns), ns.project)
    except (ProjectError, OSError) as exc:
        print(f"prompt_alert: not sent: {exc}", file=sys.stderr)
        return
    cwd = common.text(data.get("cwd")) or os.getcwd()
    if is_coordinator(rule, env, cwd):
        return
    text = line(data, said, lane_of(rule, env, cwd))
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
