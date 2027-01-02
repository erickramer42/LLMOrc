"""coord open, coord saved and coord restart (ADR-0206): the coordinator opened as a lane is, its record named to the session, the confirm of the save the Stop hook asks for, and the restart (coord_run)."""

import os
import sys
from pathlib import Path

from agent_tools import coord_save, lane_open, review, start
from tasks import pr_notify
from tasks.board import Board


def rule_of(proj):
    if proj.coordination is None:
        raise coord_save.SaveError(f"project {proj.name!r} has no coordination block")
    return proj.coordination


def digests_for(proj, rule):
    """The notes file's and the board's hashes, each None when it cannot be read."""
    def read():
        try:
            notes = coord_save.notes_file(proj, start.config)
        except start.StartError:
            notes = None
        return coord_save.digest(notes), coord_save.digest(coord_save.board_file(rule))
    return read


def pause_for(proj):
    """`start --pause`'s lines for the project's checkout, the worktrees the dispatcher or the run queue has a record of
    left out (start.pause_check), so a job running does not hold the save: empty when it passes, its error as one line
    when it cannot run."""
    def read():
        try:
            return start.pause(Path(proj.root), proj.name)
        except start.StartError as exc:
            return [str(exc)]
    return read


def tell_for(proj, projects_file=None):
    """Tells a person: a line in the inbox of the project as projects_file (the hook's --projects-file, None for the
    default) names it and a desktop notice; True unless the inbox line's send failed (pr_notify.note's "notify:"
    reason), which is then tried again. With no inbox configured the notice alone tells."""
    def tell(key: str, text: str, note=pr_notify.note) -> bool:
        from plugin.hooks import common

        out = note(Board(projects_file=projects_file), proj.name, key, text)
        common.desktop_notice(f"{proj.name} coordinator", text)
        return not out.startswith("notify:")
    return tell


def hold_lines(proj, rule, session_id: str, projects_file=None) -> str:
    """From the ask on, and again from a confirmed save on (a Stop between them may have sent the held lines to the
    session), the notifier's lines for the coordinator's inbox, and the dispatcher's for its named inbox when
    dispatch.report_to names it (pipe_inbox.report_inbox), are held (tasks/coord_hold.py), a line of a kind in
    notify.batch_now at most coordination.restart.batch_now_hold_min minutes. "" when held or the project has neither
    inbox, else why the hold did not open, which goes into the log and stops nothing."""
    from tasks import coord_hold, notice_level, pipe_inbox, projects

    try:
        board = Board(projects_file=projects_file)
        named = pipe_inbox.report_inbox(Path(board.projects_file or projects.projects_path()), proj.name,
                                        rule.coordinator, Path.home())
        inboxes = [b for b in (pr_notify.inbox_file(board, proj.name), named) if b is not None]
        if inboxes:
            coord_hold.open_window(proj.name, rule.coordinator, inboxes, session_id,
                                   notice_level.batch_now(pr_notify._entry(board, proj.name)),
                                   rule.restart.batch_now_hold_min)
        return ""
    except (projects.ProjectError, TimeoutError, OSError) as exc:
        why = str(exc) or type(exc).__name__
    coord_save.log(proj.name, rule.coordinator, "hold failed", "hook", why)
    return why


def saved(proj, questions: list, running: list, pause=None, environ=os.environ, tree=None, projects_file=None,
          readers=None) -> list:
    """The confirm, run from the coordinator's session: its record is the one LLMORCH_COORD_RECORD names, as the hook
    reads it, so a Sessions row keyed `name [..]` reads the record `coord open` wrote. The confirm holds the notifier's
    lines (hold_lines) through the idle wait before the restart."""
    rule = rule_of(proj)
    where = coord_save.save_path(proj.name, rule.coordinator)
    named = environ.get(coord_save.RECORD_ENV)
    if not named:
        raise coord_save.SaveError(f"{coord_save.RECORD_ENV} is not set: run `coord saved` from the coordinator's "
                                   "session, which `coord open` starts with it")
    record = coord_save.load_record(Path(named))
    from agent_tools import coord_checks

    out = coord_save.confirm(proj, rule, record, coord_save.read_json(where), digests_for(proj, rule),
                             pause or pause_for(proj), questions, running)
    try:
        left_out = coord_checks.unlisted(running, readers or coord_checks.LIVE)
    except coord_checks.Unread:
        left_out = None  # trap: the restart's check reads the markers again and refuses naming what it cannot read
    if left_out:
        name, pid = left_out.rsplit(" (pid ", 1)[0], left_out.rsplit(" ", 1)[1].rstrip(")")
        raise coord_save.SaveError(f"a measurement runs that the save does not list: {left_out}; add `{name}` (or "
                                   f"`pid {pid}`) to a --running item and run `coord saved` again")
    coord_save.write_json(where, {**out, "tree": (tree or coord_checks.tree_now)(record.get("pid"), os.getpid())})
    coord_save.log(proj.name, rule.coordinator, "saved", "hook",
                   "the ask's answer: the notes and the board are written" if not out.get("again") else
                   "the answer to an ask again after an agent's line", out.get("confirmed_utc"),
                   coord_save.context_size(record), again=bool(out.get("again")), owner=bool(out.get("owner")),
                   questions=len(questions),
                   running=len(running))
    hold_lines(proj, rule, record.get("session_id"), projects_file)
    wait = coord_checks.first_wait(rule.restart, record, readers or coord_checks.LIVE)
    return [f"{rule.coordinator}: save confirmed ({len(questions)} open questions, {len(running)} running items) in "
            f"{where}; end the turn with this one reply, word for word: "
            f"{coord_save.closing_reply(rule.restart, bool(out.get('owner')), wait)}"]


def main(args, load=review.project) -> int:
    """coord open|saved|restart: 0 done, 2 refused or not read, with the reason on stderr."""
    if args.action == "restart":
        from agent_tools import coord_run

        return coord_run.main(args, load)
    try:
        proj = load(args.project)
        if args.action == "open":
            rule = rule_of(proj)
            if rule.restart is None:
                raise coord_save.SaveError(f"project {proj.name!r} sets no coordination.restart, so no hook saves or "
                                           "restarts the coordinator: set coordination.restart in projects.json and "
                                           "apply the hooks with python plugin hooks <repo> --apply, or open it "
                                           "with `lane open`")
            missing = [f"--{n.replace('_', '-')}" for n in ("model", "effort", "start_file") if not getattr(args, n)]
            if missing:
                raise coord_save.SaveError(f"coord open takes {', '.join(missing)}")
            lines = lane_open.open_lane(proj, rule.coordinator, args.model, args.effort, args.start_file,
                                        args.task, args.cwd, args.dry_run, coord=True)
        else:
            lines = saved(proj, args.question or [], args.running or [])
    except (coord_save.SaveError, lane_open.LaneOpenError, *lane_open.ERRORS) as exc:
        print(f"coord {args.action}: {exc}", file=sys.stderr)
        return 2
    print(chr(10).join(lines))
    return 0
