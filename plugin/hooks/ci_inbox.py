"""SessionStart hook: saves this session's messaging pipe, to its own inbox and, for the coordinator, where the project's CI lines and pull request notices go (tasks.pr_notify, ADR-0013, ADR-0134)."""

import json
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
from tasks import pipe_inbox, profile_pin  # noqa: E402
from tasks.projects import CoordinationRule, ProjectError  # noqa: E402


def session_inbox(project: str, session: str, home: Path) -> Path:
    return pipe_inbox.session_inbox(project, session, home)


def env_name(project: str) -> str:
    return re.sub(r"[^A-Za-z0-9]", "_", project).upper() + "_INBOX"


def may_write_shared(where: Path, rule: CoordinationRule, env: Dict[str, str], cwd: str) -> bool:
    """Whether this session may write the project's shared inbox: it holds the pipe already saved there, or it is
    the coordinator's (role_env set: its variable equals role_value; else it sits in the main checkout with no lane
    mark) and, with no role_env, nothing is saved yet or the saved pipe is dead."""
    saved, _ = pipe_inbox.read_inbox(where)
    if saved is not None and saved["socket"] == env.get(pipe_inbox.SOCKET_VAR):
        return True
    if rule.role_env is not None:
        return env.get(rule.role_env) == rule.role_value
    if not pipe_inbox.is_coordinator_checkout(Path(cwd)):
        return False
    if saved is not None:
        return not pipe_inbox.pipe_alive(saved["socket"])
    return not where.exists()


def missing_role_notice(rule: CoordinationRule, env: Dict[str, str], cwd: str) -> str:
    """The SessionStart line for a main-checkout session with no lane mark that lacks the configured role variable."""
    if rule.role_env is None or env.get(rule.role_env) == rule.role_value:
        return ""
    if not pipe_inbox.is_coordinator_checkout(Path(cwd)):
        return ""
    return (f"This session is in the main checkout with no lane mark, but {rule.role_env} is not {rule.role_value}, so it is "
            f"not treated as the coordinator: CI lines and prompt alerts go elsewhere. Restart it with "
            f"{rule.role_env}={rule.role_value} to be the coordinator.")


def is_coordinator(rule: CoordinationRule, env: Dict[str, str], cwd: str) -> bool:
    """Whether this session is the project's coordinator: its role variable is the role value, else with no role variable
    it sits in the main checkout with no lane mark."""
    if rule.role_env is not None:
        return env.get(rule.role_env) == rule.role_value
    return pipe_inbox.is_coordinator_checkout(Path(cwd))


def saver_notice(project: str, projects_file: Path, rule: CoordinationRule, env: Dict[str, str], cwd: str) -> str:
    """The one SessionStart line a coordinator gets while the project's token saver is on (ADR-0212): no helper sessions, few turns.
    None of the saver's failures reaches the session: a project with no dispatch block, a file that cannot be read, or a
    saver that is off says nothing. The dispatcher's modules load only for a coordinator of a project that has a dispatch block:
    every other session start stays on the hook's light imports."""
    if not is_coordinator(rule, env, cwd) or not has_dispatch(project, projects_file):
        return ""
    from tasks import dispatch_config, dispatch_saver

    try:
        return dispatch_saver.session_line(dispatch_config.load(project, projects_file))
    except (dispatch_config.DispatchError, ProjectError, OSError, ValueError):
        return ""


def has_dispatch(project: str, projects_file: Path) -> bool:
    """Whether the project's entry in the projects file has a dispatch block, read as the dispatcher reads it, with no module of
    the dispatcher loaded."""
    try:
        entry = json.loads(profile_pin.read_path(projects_file).read_text(encoding="utf-8"))["projects"][project]
        return isinstance(entry, dict) and entry.get("dispatch") is not None
    except (OSError, ValueError, KeyError, TypeError):
        return False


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
        pipe_inbox.write_inbox(mine, env, datetime.now())
        export(mine, ns.project, env)
        cwd = common.text(data.get("cwd")) or os.getcwd()
        write_lane(ns.project, cwd, env, home or Path.home())
        where = pipe_inbox.inbox_path(common.projects_file(ns), ns.project)
        if where is not None and may_write_shared(where, rule, env, cwd):
            write_shared(where, env)
        write_named(ns.project, rule, env, cwd, home or Path.home())
        notice = " ".join(n for n in (missing_role_notice(rule, env, cwd),
                                      saver_notice(ns.project, common.projects_file(ns), rule, env, cwd)) if n)
        if notice:
            print(json.dumps({"hookSpecificOutput": {"hookEventName": "SessionStart", "additionalContext": notice}}))
    except (ProjectError, OSError) as exc:
        print(f"ci_inbox: the session's pipe was not saved: {exc}", file=sys.stderr)
    return 0


def write_lane(project: str, cwd: str, env: Dict[str, str], home: Path) -> None:
    """Writes the lane's own inbox when the session's worktree is marked with a lane; no mark, no file."""
    lane = pipe_inbox.lane_name(Path(cwd))
    if lane:
        pipe_inbox.write_inbox(pipe_inbox.lane_inbox(project, lane, home), env, datetime.now())


def write_named(project: str, rule: CoordinationRule, env: Dict[str, str], cwd: str, home: Path) -> None:
    """Writes the inbox named for coordination.coordinator, where the dispatcher's lines go, when this session is the
    coordinator, under may_write_shared's rule: a fresh coordinator session takes it from one whose pipe is closed, and a
    lane or a helper session in the main checkout never takes a live one."""
    if not rule.coordinator or not is_coordinator(rule, env, cwd):
        return
    named = pipe_inbox.lane_inbox(project, rule.coordinator, home)
    if may_write_shared(named, rule, env, cwd):
        write_shared(named, env)


def write_shared(where: Path, env: Dict[str, str]) -> None:
    """Writes the shared inbox (or the coordinator's named one); one another tool has locked is left alone, untouched and unreported."""
    if where.exists() and not os.access(where, os.W_OK):
        return
    try:
        pipe_inbox.write_inbox(where, env, datetime.now())
    except OSError:
        return


if __name__ == "__main__":
    sys.exit(main())
