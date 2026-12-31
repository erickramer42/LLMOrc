"""SessionStart and Stop hook of a coordinator `coord open` started, installed only under coordination.restart (ADR-0206): the session into a file beside its record, past the size one ask for the save, and on a confirmed save the handoff to the detached restart."""

import json
import os
import sys
from pathlib import Path

_HERE = Path(__file__).resolve().parent
sys.path[:] = [p for p in sys.path if p and Path(p).resolve() != _HERE]
sys.path.insert(0, str(_HERE.parents[1]))

from plugin.hooks import common  # noqa: E402
from tasks import projects  # noqa: E402
from tasks.coord_restart_config import RECORD_ENV  # noqa: E402


def run(ns, data: dict, environ=os.environ, owns=None, handoff_env=None) -> str:
    """The text to print, "" for none. The session goes into a file beside the record, never the record `lane open`
    writes the pid's start time into; owns (coord_save.own_session) says whether the record's pid is this process's.
    On a Stop with a confirmed save that holds, the handoff to the detached run (coord_run.handoff), then return. An
    ask opens the hold on the coordinator's notifier lines (hold_lines); a Stop that neither asks nor hands off sends
    them to this session, and one of a session other than the hold's sends them to it once its inbox is new.
    Every lane runs this hook, so the variable comes first, then the rule, and only past both the heavy imports."""
    where = environ.get(RECORD_ENV)
    if not where or not Path(where).is_file():
        return ""
    rule = common.load(ns)
    if rule.restart is None:
        return ""
    from agent_tools import coord, coord_save

    event = data.get("hook_event_name")
    if event == "SessionStart":
        session = coord_save.session_path(Path(where))
        took = coord_save.take_session(coord_save.read_json(Path(where)), coord_save.read_json(session), data,
                                       owns or coord_save.own_session)
        if took is not None:
            coord_save.write_json(session, took)
        return ""
    record = coord_save.load_record(Path(where))
    if event != "Stop" or record.get("session_id") != data.get("session_id"):
        return ""
    proj = projects.load_project(ns.project, common.projects_file(ns))
    path = coord_save.save_path(proj.name, rule.coordinator)
    save = coord_save.read_json(path)
    reason, fresh = coord_save.on_stop(proj, rule, data, record, save, coord.digests_for(proj, rule),
                                       coord.tell_for(proj, common.projects_file(ns)), coord.pause_for(proj))
    if fresh is not None:
        coord_save.write_json(path, fresh)
    kept = save if fresh is None else fresh
    from agent_tools import coord_run
    from tasks import coord_hold

    make = handoff_env or coord_run.env_for
    shut = coord_hold.window(proj.name, rule.coordinator)
    if shut.get("session_id") not in (None, record["session_id"]):
        coord_run.release(proj, rule, make(proj, rule, common.projects_file(ns)), fresh=True)
        shut = coord_hold.window(proj.name, rule.coordinator)
    if reason:
        coord_save.log(proj.name, rule.coordinator, "ask", again=bool(kept.get("again")), asks=kept.get("asks", 0),
                       reasks=kept.get("reasks", 0))
        hold_lines(proj, rule, ns, record)
    elif kept.get("confirmed_utc"):
        coord_run.handoff(proj, rule, Path(where), kept, make(proj, rule, common.projects_file(ns)))
    elif shut.get("session_id") == record["session_id"]:
        coord_run.release(proj, rule, make(proj, rule, common.projects_file(ns)))
    return json.dumps({"decision": "block", "reason": reason}) if reason else ""


def hold_lines(proj, rule, ns, record: dict) -> None:
    """From the ask on, the notifier's lines for the coordinator's inbox are held (tasks/coord_hold.py)."""
    from tasks import coord_hold, pr_notify
    from tasks.board import Board

    try:
        inbox = pr_notify.inbox_file(Board(projects_file=common.projects_file(ns)), proj.name)
    except projects.ProjectError:
        return
    if inbox is not None:
        coord_hold.open_window(proj.name, rule.coordinator, inbox, record["session_id"])


def main(argv=None) -> int:
    ns = common.parse(argv)
    data = common.stdin_json()
    try:
        out = run(ns, data)
    except Exception:  # trap: a broken entry, record or transcript must never stop the session
        return 0
    if out:
        print(out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
