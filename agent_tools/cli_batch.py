"""The batch command: a dry run naming what one integration verify would hold and why, or with --apply that verify, the members' passes on green and the breaking member on red."""

import os
import sys
from pathlib import Path
from typing import List

from agent_tools import (
    batch_pick,
    batch_run,
    cli_precheck,
    lane_config,
    lane_status,
    precheck,
    precheck_pass,
    trunk,
    turn,
)
from agent_tools.cli_lanes import _lane_project
from tasks import dispatch_config, pipe_inbox, pr_notify
from tasks.board import Board, records_dir

PRIORITY = "AGENT_TOOLS_TURN_PRIORITY"


def batch_command(args) -> int:
    try:
        proj = _lane_project(args.project, github=not args.lanes)
        ref = trunk_ref(proj)
        wanted = [f"#{n.strip().lstrip('#')}" for n in args.prs.split(",") if n.strip()] if args.prs else None
        found = batch_pick.read_lanes(proj, ref) if args.lanes else batch_pick.read_prs(proj)
        chosen = batch_pick.pick(found, wanted)
    except (batch_pick.BatchError, lane_config.LaneConfigError, precheck.PrecheckError, OSError, ValueError) as exc:
        print(f"cannot batch: {exc}", file=sys.stderr)
        return 2
    print("\n".join(describe(chosen, ref, args)))
    if len(chosen.chosen) < batch_pick.MIN:
        print(f"nothing to batch: fewer than {batch_pick.MIN} ready changes on disjoint areas")
        return 0 if not args.apply else 1
    if not args.apply:
        print("dry run: nothing merged or run; --apply merges them in a local worktree and verifies them once")
        return 0
    try:
        return apply(proj, chosen.chosen, ref, args)
    except (batch_run.RunError, turn.TurnError, lane_config.LaneConfigError, OSError) as exc:
        print(f"cannot batch: {exc}", file=sys.stderr)
        return 2


def trunk_ref(proj) -> str:
    """origin/<the dispatch config's trunk> when the project has one, else the trunk precheck reads."""
    try:
        return f"origin/{dispatch_config.load(proj.name).trunk}"
    except (dispatch_config.DispatchError, OSError, ValueError, KeyError):
        return trunk.base(precheck.run_process, str(proj.root))[0]


def describe(chosen: batch_pick.Pick, ref: str, args) -> List[str]:
    lines = [f"batch on {ref}: {len(chosen.chosen)} member(s)" + (", the verify with priority" if args.lanes else "")]
    for m in chosen.chosen:
        lines.append(f"  take {m.name} {m.branch}@{m.head[:12]}: areas {', '.join(sorted(m.areas))}")
    lines += [f"  leave {name}: {why}" for name, why in chosen.left]
    return lines


def apply(proj, members: List[batch_pick.Member], ref: str, args) -> int:
    """The members verified together once; exit 0 green, 1 red or too few merge."""
    root = lane_status.verify_dir(proj)
    if root is None:
        raise turn.TurnError("lanes.json has no status.verify_dir: set the state folder the integration worktree goes under")
    _, plan = turn.load(proj, None)
    extra = ["--changed"] if args.changed else []
    scope = turn.batch_scope(proj.name, plan, "split", extra)
    env = {**os.environ, PRIORITY: "1"} if args.lanes else None
    code, sha = batch_run.git(str(proj.root), ["rev-parse", "--verify", f"{ref}^{{commit}}"])
    if code != 0:
        raise batch_run.RunError(f"cannot read {ref}: git fetch origin, then run batch again")
    (root / "batch").mkdir(parents=True, exist_ok=True)
    whole = batch_run.Integration(str(proj.root), root / "batch", sha.strip(), batch_run.turn_runner(proj.name, extra, env))
    _say(batch_run.fetch(str(proj.root), members))
    result = whole.verify(members)
    _say(result.lines)
    if result.ok:
        _say(batch_run.record(result.merged, scope, _pre_push(proj)))
        print(f"batch green: {', '.join(m.name for m in result.merged)}; nothing pushed or armed")
        return 0
    if len(result.merged) < batch_pick.MIN:
        return 1

    def part(members_: List[batch_pick.Member]) -> bool:
        found = whole.verify(members_)
        _say(found.lines)
        return found.ok and len(found.merged) == len(members_)

    broken, why = batch_run.bisect(result.merged, part, batch_run.known_pass(scope, plan.pass_s))
    print(f"batch red: {why}")
    for m in broken:
        print(tell(proj.name, m, f"batch verify on {ref}: {why}; {m.branch}@{m.head[:12]} needs its own verify"))
    return 1


def _say(lines: List[str]) -> None:
    for line in lines:
        print(line)


def _pre_push(proj):
    def run(member: batch_pick.Member):
        try:
            scope, checked = cli_precheck.pre_push_check(proj, member.top)
            with lane_status.marked(member.top, "push", ""):
                return precheck_pass.guarded(member.top, [batch_run.push_line(member)], checked, scope=scope)
        except (precheck.PrecheckError, lane_config.LaneConfigError) as exc:
            return 2, [str(exc)]
    return run


def tell(project: str, member: batch_pick.Member, text: str, send=pr_notify.note, home: Path | None = None) -> str:
    """The line for a member that breaks the batch, sent to its lane's inbox when it is a lane; the line itself."""
    if member.kind == "lane":
        lane = pipe_inbox.lane_name(Path(member.top)) or member.lane
        said = send(Board(records_dir() / "tasks"), project, f"batch {member.head} {text}", text,
                    to=lambda _board, name: pipe_inbox.lane_inbox(name, lane, home or Path.home()))
        if said.startswith("notify:"):
            return f"{member.name}: {text} (not sent: {said})"
    return f"{member.name}: {text}"
