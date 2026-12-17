"""SessionStart hook: saves this session's messaging pipe, to its own inbox and, for the coordinator, where the project's CI lines and pull request notices go (tasks.pr_notify, ADR-0013, ADR-0134)."""

import os
import re
import sys
from datetime import datetime
from pathlib import Path
from typing import Dict, Optional

_HERE = Path(__file__).resolve().parent
sys.path[:] = [p for p in sys.path if p and Path(p).resolve() != _HERE]
sys.path.insert(0, str(_HERE.parents[1]))

from plugin.hooks import common  # noqa: E402
from tasks import pr_notify  # noqa: E402
from tasks.board import Board  # noqa: E402
from tasks.projects import CoordinationRule, ProjectError  # noqa: E402


def session_inbox(project: str, session: str, home: Path) -> Path:
    return home / ".claude" / f"{project}-inbox" / (re.sub(r"[^\w.-]", "_", session) + ".json")


def env_name(project: str) -> str:
    return re.sub(r"[^A-Za-z0-9]", "_", project).upper() + "_INBOX"


def may_write_shared(where: Path, rule: CoordinationRule, env: Dict[str, str]) -> bool:
    """Whether this session may write the project's shared inbox: it is the coordinator's, or it holds the
    pipe already saved there; with no role configured, also when nothing is saved yet."""
    saved, _ = pr_notify.read_inbox(where)
    if saved is not None and saved["socket"] == env.get(pr_notify.SOCKET_VAR):
        return True
    if rule.role_env is not None:
        return env.get(rule.role_env) == rule.role_value
    return saved is None and not where.exists()


def export(path: Path, project: str, env: Dict[str, str]) -> None:
    target = env.get("CLAUDE_ENV_FILE")
    if target:
        with open(target, "a", encoding="utf-8") as f:
            f.write("export %s='%s'\n" % (env_name(project), str(path).replace("\\", "/")))


def main(argv=None, environ: Optional[Dict[str, str]] = None, home: Optional[Path] = None) -> int:
    ns = common.parse(argv)
    data = common.stdin_json()
    env = dict(os.environ if environ is None else environ)
    session = common.text(data.get("session_id")) or str(os.getpid())
    try:
        rule = common.load(ns)
        mine = session_inbox(ns.project, session, home or Path.home())
        pr_notify.write_inbox(mine, env, datetime.now())
        export(mine, ns.project, env)
        where = pr_notify.inbox_file(Board(projects_file=common.projects_file(ns)), ns.project)
        if where is not None and may_write_shared(where, rule, env):
            pr_notify.write_inbox(where, env, datetime.now())
    except (ProjectError, OSError) as exc:
        print(f"ci_inbox: the session's pipe was not saved: {exc}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
