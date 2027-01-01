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
    ask opens the hold on the coordinator's notifier lines (coord.hold_lines, which a hold that cannot open only logs,
    so the ask still goes out), as `coord saved` does again on its confirm; a Stop that neither asks nor hands off sends
    them to this session, and one of a session other than the hold's sends them to it once its inbox is new; a Stop of
    the hold's session first sends the lines of a batch_now kind past their limit (coord_run.release_due). At
    max_per_day on_stop asks nothing and drops a confirmed save, so this Stop sends the held lines at once.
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
    elif shut.get("session_id"):
        coord_run.release_due(proj, rule, make(proj, rule, common.projects_file(ns)))
    if reason:
        coord.hold_lines(proj, rule, record["session_id"], common.projects_file(ns))
    elif kept.get("confirmed_utc"):
        coord_run.handoff(proj, rule, Path(where), kept, make(proj, rule, common.projects_file(ns)))
    elif shut.get("session_id") == record["session_id"]:
        coord_run.release(proj, rule, make(proj, rule, common.projects_file(ns)))
    return json.dumps({"decision": "block", "reason": reason}) if reason else ""


def error_log(where: Path) -> Path:
    """The file beside the coordinator's record that a hook's swallowed exception goes to."""
    return where.with_name(where.stem + "-hook-error.log")


def note_failure(data: dict, environ=os.environ) -> None:
    """Appends the exception being handled, with the event, to error_log: with no session file written, no ask and no
    save follows, so a broken hook has to leave a trace. Standard library only, as the import that broke may be the
    one the rest of the hook needs; a log that cannot be written stops nothing."""
    where = environ.get(RECORD_ENV)
    if not where:
        return
    try:
        import traceback
        from datetime import datetime, timezone

        stamp = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        path = error_log(Path(where))
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "a", encoding="utf-8") as out:
            out.write(f"{stamp} {data.get('hook_event_name')} {traceback.format_exc()}\n")
    except Exception:  # trap: a trace that cannot be written (a full disk, a locked file) stops nothing
        pass


def main(argv=None) -> int:
    ns = common.parse(argv)
    data = common.stdin_json()
    try:
        out = run(ns, data)
    except Exception:  # trap: a broken entry, record or transcript must never stop the session
        note_failure(data)
        return 0
    if out:
        print(out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
