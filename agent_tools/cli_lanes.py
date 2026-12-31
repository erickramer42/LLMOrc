"""The lane commands' handlers: brief, board, owner, lane-status, lanes, prune, tidy, turn and round."""

import json
import sys
from datetime import datetime
from pathlib import Path

from agent_tools import (
    VERSION,
    board_cli,
    board_rows,
    brief,
    capacity,
    health,
    health_digest,
    health_report,
    lane_cleanup,
    lane_config,
    lane_gates,
    lane_status,
    lanes,
    owner,
    prune,
    prune_install,
    reap,
    review,
    round_digest,
    round_packet,
    schedule_os,
    start,
    tidy,
    tidy_schedule,
    turn,
    turn_route,
    ui_run,
)
from tasks.board import records_dir
from tasks.projects import ProjectError, projects_path


def _lane_project(name, github=True):
    try:
        return review.project(name, github)
    except review.ReviewError as exc:
        raise lane_config.LaneConfigError(str(exc)) from None


def project_ui_sources(name):
    """The project's prose.ui_sources; none when no project is named and none is the default."""
    try:
        proj = _lane_project(name, github=False)
    except lane_config.LaneConfigError:
        if name:
            raise
        return []
    return lane_config.ui_sources(proj)


def brief_command(args) -> int:
    try:
        footer = brief.build(_lane_project(args.project), args.lane, args.task_file, args.pr)
    except lane_config.LaneConfigError as exc:
        print(f"cannot brief: {exc}", file=sys.stderr)
        return 2
    if args.json:
        return _json({"lane": args.lane, "footer": footer} | ({"pr": args.pr} if args.pr else {}), 0)
    print(footer)
    return 0


def board_command(args) -> int:
    if args.board_command not in ("set-row", "check", "session", "replace", "add-line", "pr"):
        print("board takes a subcommand: set-row, check, session, replace, add-line or pr", file=sys.stderr)
        return 2
    try:
        proj = _lane_project(args.project)
        if args.board_command == "pr":
            return board_cli.pr(args, proj)
        if args.board_command != "set-row":
            return (board_cli.check if args.board_command == "check" else board_cli.edit)(args, proj)
        edit = board_rows.plan(proj.root, lane_config.board(lane_config.load(proj)), args.key, args.text,
                              args.field)
        if args.apply or not (args.dry_run or edit.tracked):
            why = lane_gates.set_row_problem(proj, edit.key, edit.old, edit.new)
            if why:
                print(why, file=sys.stderr)
                return 2
            board_rows.write(edit)
    except (lane_config.LaneConfigError, lane_status.LaneStatusError, OSError, UnicodeDecodeError) as exc:
        what = "set the row" if args.board_command == "set-row" else f"{args.board_command} the board"
        print(f"cannot {what}: {exc}", file=sys.stderr)
        return 2
    if edit.dropped:
        print(f"cut {len(edit.dropped)} characters to fit the line cap: {edit.dropped}")
    held = "" if edit.written else (
        "dry run: nothing written" + ("" if args.dry_run else "; the file is tracked, pass --apply to write it"))
    if args.json:
        return _json({"key": edit.key, "line": edit.line_no, "old": edit.old, "new": edit.new,
                      "written": edit.written, "dropped": edit.dropped, "diff": board_rows.diff(edit), "note": held}, 0)
    if edit.written:
        return 0
    print("\n".join(board_rows.diff(edit) + ([held] if held else [])))
    return 0


def owner_command(args) -> int:
    try:
        answer = owner.find(review.project(args.project), args.pr)
    except (owner.OwnerError, review.ReviewError, OSError, ValueError, KeyError, TypeError) as exc:
        print(f"cannot find the owner: {exc}", file=sys.stderr)
        return 2
    if args.json:
        return _json(owner.as_json(answer) | {"digest": owner.describe(answer)}, 0)
    print("\n".join(owner.describe(answer)))
    return 0


def lane_status_command(args) -> int:
    try:
        proj = review.project(args.project)
        status = lane_status.find(proj, args.lane, branch_of=lane_status.gh_branch(proj.github, None, proj.github_host))
    except (lane_status.LaneStatusError, lane_config.LaneConfigError, owner.OwnerError, review.ReviewError,
            OSError, UnicodeDecodeError) as exc:
        print(f"cannot read the lane: {exc}", file=sys.stderr)
        return 2
    code = 0 if status.tree else 1
    if args.json:
        return _json(lane_status.as_json(status), code)
    print(lane_status.describe(status))
    return code


def lanes_command(args) -> int:
    if args.lane:
        return lane_status_command(args)
    if args.cleanup or args.apply:
        return lane_cleanup.main(args, review.project)
    try:
        answer = lanes.read(review.project(args.project), show_all=args.all)
    except (lane_status.LaneStatusError, lane_config.LaneConfigError, owner.OwnerError, review.ReviewError,
            OSError, UnicodeDecodeError) as exc:
        print(f"cannot read the lanes: {exc}", file=sys.stderr)
        return 2
    if args.json:
        return _json(lanes.as_json(answer), 0)
    print("\n".join(lanes.describe(answer)))
    return 0


def prune_command(args) -> int:
    proj = None
    try:
        proj = review.project(args.project)
        if args.install:
            lines = prune_install.describe(proj.name, os_name=args.os)
            if args.apply:
                try:
                    lines += prune_install.register(proj.name, os_name=args.os)
                except schedule_os.ScheduleError as exc:
                    print(f"cannot register the nightly task: {exc}", file=sys.stderr)
                    return 2
            print("\n".join(lines))
            return 0
        answer = prune.plan(proj, only=args.branch, remote=args.remote, auto=True, scan_copies=True,
                            purge_copies=args.orphans)
        lines = prune.describe(answer, args.apply)
        failed = 0
        if args.apply:
            done, failed = prune.apply(answer)
            lines += done
            prune.log(proj.name, done)
    except (prune.PruneError, review.ReviewError, OSError, UnicodeDecodeError) as exc:
        print(f"cannot prune: {exc}", file=sys.stderr)
        if args.apply and proj is not None:
            prune.log(proj.name, [f"cannot prune: {exc}"])
        return 2
    if args.json:
        return _json({"project": proj.name, "lines": lines, "failed": failed}, 1 if failed else 0)
    print("\n".join(lines))
    return 1 if failed else 0


def _reap_section(proj, do_apply: bool, verbose: bool) -> tuple[list[str], int]:
    """tidy's reap section: the dry run's lines, stops only with --apply --reap; a table that cannot be read is one line."""
    try:
        return reap.run(proj, do_apply, verbose)
    except reap.ReapError as exc:
        return [f"reap: skipped, {exc}"], 0


def scheduled_command(args) -> int:
    proj = None
    try:
        proj = review.project(args.project)
        lines, failed = tidy_schedule.run_pass(proj, args.apply, args.verbose)
    except (tidy_schedule.ScheduleError, review.ReviewError, OSError, UnicodeDecodeError) as exc:
        print(f"cannot run the scheduled tidy: {exc}", file=sys.stderr)
        if args.apply and proj is not None:
            prune.log(proj.name, [f"scheduled tidy: cannot run: {exc}"])
        return 2
    if args.json:
        return _json({"project": proj.name, "lines": lines, "failed": failed}, 1 if failed else 0)
    print("\n".join(lines))
    return 1 if failed else 0


def tidy_command(args) -> int:
    if args.scheduled and args.reap:
        print("--scheduled never reaps: drop --reap", file=sys.stderr)
        return 2
    if args.scheduled:
        return scheduled_command(args)
    if args.prune or args.install:
        return prune_command(args)
    try:
        proj = review.project(args.project)
        answer = tidy.plan(proj, days=args.days, force=args.force, purge=args.orphans)
        lines = tidy.describe(answer, args.apply, args.verbose)
        failed = 0
        if args.apply:
            done, failed = tidy.apply(answer)
            lines += done
            prune.log(proj.name, [f"tidy {text}" for text in done])
    except (tidy.TidyError, review.ReviewError, OSError, UnicodeDecodeError) as exc:
        print(f"cannot tidy: {exc}", file=sys.stderr)
        return 2
    reaped, bad = _reap_section(proj, args.apply and args.reap, args.verbose)
    lines += reaped
    failed += bad
    if args.json:
        return _json({"project": proj.name, "lines": lines, "failed": failed}, 1 if failed else 0)
    print(chr(10).join(lines))
    return 1 if failed else 0


def turn_command(args) -> int:
    try:
        return turn_route.command(args, _lane_project(args.project))
    except (turn.TurnError, lane_config.LaneConfigError, OSError) as exc:
        print(f"cannot take a turn: {exc}", file=sys.stderr)
        return 2


def _ui_run_envs(args, proj) -> dict:
    """ui_run.env for a --build run: from --project, else from the project whose checkout holds the worktree, a lookup
    that fails counting as no setting; a run with no --build reads none."""
    if not getattr(args, "build", False):
        return {}
    if not proj:
        try:
            proj = review.project_of_checkout(args.repo or ".")
        except (review.ReviewError, OSError):
            return {}
    return lane_config.ui_run_env(proj) if proj else {}


def ui_run_command(args) -> int:
    try:
        proj = _lane_project(args.project) if args.project else None
        return ui_run.main(args, proj, envs=_ui_run_envs(args, proj))
    except (lane_config.LaneConfigError, OSError) as exc:
        print(f"cannot run: {exc}", file=sys.stderr)
        return 2


def packet_command(args, proj) -> int:
    """round --pr N: the packet printed; with --checked, its head recorded as hand-checked once it was read."""
    lines, pull = round_packet.build(proj, records_dir(), args.pr)
    marked = None
    if args.checked and pull is not None:
        marked = pull["headRefOid"]
        round_packet.mark(records_dir(), proj.github, args.pr, marked)
        lines.append(f"checked: #{args.pr} head {marked[:8]} recorded")
    if args.json:
        return _json({"pr": args.pr, "head": (pull or {}).get("headRefOid"), "lines": lines,
                      "bytes": round_packet.size(lines), "checked": marked}, 0 if pull else 2)
    print("\n".join(lines))
    if args.checked and pull is None:
        print("refused: --checked needs the pull request's head: nothing recorded", file=sys.stderr)
    return 0 if pull else 2


def round_command(args) -> int:
    if getattr(args, "checked", False) and not args.pr:
        print("--checked goes with --pr N", file=sys.stderr)
        return 2
    try:
        proj = review.project(args.project)
        if args.pr:
            return packet_command(args, proj)
        digest = round_digest.build(proj, records_dir(), board=args.board, readers=capacity.live_readers(proj))
    except (review.ReviewError, OSError) as exc:
        print(f"cannot start the round: {exc}", file=sys.stderr)
        return 2
    if args.json:
        return _json(round_digest.as_json(digest), 0)
    print("\n".join(digest.lines()))
    return 0


def health_command(args) -> int:
    try:
        report = health_report.analyze(health.build(review.project(args.project).name, records_dir(),
                                                    disabled=health_digest.disabled_tasks()))
    except (review.ReviewError, ProjectError, OSError, ValueError, KeyError) as exc:
        print(f"cannot read the health: {exc}", file=sys.stderr)
        return 2
    if args.json:
        return _json(health_report.as_json(report), report.code)
    print("\n".join(health_report.describe(report)))
    return report.code


def health_digest_command(args) -> int:
    try:
        states = health_digest.task_states()
        lines = health_digest.run(records_dir(), projects_path(), args.to, datetime.now().astimezone(),
                                  registered=None if states is None else set(states), dry_run=args.dry_run,
                                  disabled=None if states is None else {n for n, off in states.items() if off})
    except (ProjectError, OSError, ValueError, KeyError) as exc:
        print(f"cannot build the health digest: {exc}", file=sys.stderr)
        return 2
    print("\n".join(lines))
    return 0


def start_command(args) -> int:
    if args.health:
        return health_command(args)
    if args.pause:
        try:
            checked = start.pause_check(Path.cwd(), args.project, fetch=not args.no_fetch)
        except (start.StartError, OSError) as exc:
            print(f"cannot check the pause: {exc}", file=sys.stderr)
            return 2
        n, b = checked.left_out, checked.left_branches
        what = [f"{n} worktree{'' if n == 1 else 's'}"] * bool(n) + [f"{b} branch{'' if b == 1 else 'es'}"] * bool(b)
        lines = checked.lines + ([f"left out {' and '.join(what)} the dispatcher or the run queue has a record of"] if what else [])
        if lines:
            print(chr(10).join(lines))
        return 1 if checked.lines else 0
    try:
        report = start.build(Path.cwd(), args.project, fetch=not args.no_fetch)
    except (start.StartError, OSError) as exc:
        print(f"cannot start: {exc}", file=sys.stderr)
        return 2
    if args.json:
        return _json(start.as_json(report), report.code)
    lines = start.describe(report)
    if lines:
        print("\n".join(lines))
    return report.code


def _json(payload: dict, status: int) -> int:
    payload["version"] = VERSION
    print(json.dumps(payload, indent=1, default=str))
    return status
