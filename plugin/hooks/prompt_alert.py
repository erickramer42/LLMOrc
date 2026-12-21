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


def is_coordinator(rule: CoordinationRule, env: Dict[str, str]) -> bool:
    return rule.role_env is not None and env.get(rule.role_env) == rule.role_value


def line(data: dict) -> str:
    cwd = common.text(data.get("cwd")) or os.getcwd()
    who = pipe_inbox.lane_name(Path(cwd)) or Path(cwd).name
    said = " ".join(common.text(data.get("message")).split()) or "a permission prompt"
    return f"{who} waits on a permission prompt (report it to the owner; never answer it): {said}"[:LINE_CHARS]


def main(argv=None, environ: Optional[Dict[str, str]] = None) -> int:
    ns = common.parse(argv)
    data = common.stdin_json()
    env = dict(os.environ if environ is None else environ)
    if data.get("notification_type", "permission_prompt") != "permission_prompt" or not data.get("message"):
        return 0
    try:
        rule = common.load(ns)
        where = pipe_inbox.inbox_path(common.projects_file(ns), ns.project)
    except (ProjectError, OSError) as exc:
        print(f"prompt_alert: not sent: {exc}", file=sys.stderr)
        return 0
    if where is None or is_coordinator(rule, env):
        return 0
    from tasks import pr_ci

    why = pr_ci.send_texts(where, [line(data)])
    if why:
        print(f"prompt_alert: not sent: {why}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
