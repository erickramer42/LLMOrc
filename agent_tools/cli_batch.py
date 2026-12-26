"""The batch command: a dry run naming what one integration verify would hold and why, or with --apply that verify for pull requests, the members' passes on green and the breaking members on red."""

import sys
from typing import List, Tuple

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
from tasks import dispatch_config

LANES_APPLY = ("cannot batch: --lanes is a dry run only, since a lane has no gate on its own last verify the way a "
               "pull request has its CI; batch pull requests with --apply")


def batch_command(args) -> int:
    if args.lanes and args.apply:
        print(LANES_APPLY, file=sys.stderr)
        return 2
    try:
        proj = _lane_project(args.project, github=not args.lanes)
        ref = trunk_ref(proj)
        wanted = [f"#{n.strip().lstrip('#')}" for n in args.prs.split(",") if n.strip()] if args.prs else None
        found = batch_pick.read_lanes(proj, ref) if args.lanes else batch_pick.read_prs(proj, ref)
        chosen = batch_pick.pick(batch_pick.guard(found, verify_paths(proj)), wanted)
    except (batch_pick.BatchError, lane_config.LaneConfigError, precheck.PrecheckError, OSError, ValueError) as exc:
        print(f"cannot batch: {exc}", file=sys.stderr)
        return 2
    print("\n".join(describe(chosen, ref)))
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


def verify_paths(proj) -> Tuple[str, ...]:
    """The paths the project's default turn queue runs from the tree, then its turn.batch_guard paths; none when it
    has no turn section."""
    try:
        plan = turn.load(proj, None)[1]
        return (*batch_pick.verify_paths(plan.commands.values()), *plan.guard_paths)
    except turn.TurnError:
        return ()


def describe(chosen: batch_pick.Pick, ref: str) -> List[str]:
    lines = [f"batch on {ref}: {len(chosen.chosen)} member(s)"]
    for m in chosen.chosen:
        lines.append(f"  take {m.name} {m.branch}@{m.head[:12]}: areas {', '.join(sorted(m.areas))}")
    lines += [f"  leave {name}: {why}" for name, why in chosen.left]
    return lines


def apply(proj, members: List[batch_pick.Member], ref: str, args, runner=None, control=None) -> int:
    """The members verified together; exit 0 green, 1 red, flaky or too few merge, 2 when a verify could not run."""
    root = lane_status.verify_dir(proj)
    if root is None:
        raise turn.TurnError("lanes.json has no status.verify_dir: set the state folder the integration worktree goes under")
    _, plan = turn.load(proj, None)
    extra = ["--changed"] if args.changed else []
    scope = turn.batch_scope(proj.name, plan, "split", extra)
    code, sha = batch_run.git(str(proj.root), ["rev-parse", "--verify", f"{ref}^{{commit}}"])
    if code != 0:
        raise batch_run.RunError(f"cannot read {ref}: git fetch origin, then run batch again")
    (root / "batch").mkdir(parents=True, exist_ok=True)
    whole = batch_run.Integration(str(proj.root), root / "batch", sha.strip(),
                                  runner or batch_run.turn_runner(proj.name, extra),
                                  control=control or batch_run.control_runner(proj.name))
    _say(batch_run.fetch(str(proj.root), members))
    result = whole.verify(members)
    _say(result.lines)
    if result.ok:
        _say(batch_run.record(result.merged, scope, _pre_push(proj), result.batch, whole.trunk))
        print(f"batch {result.batch} green: {', '.join(m.name for m in result.merged)}; nothing pushed or armed")
        return 0
    if result.state == batch_run.ERROR:
        print("batch not verified: no member is named and no pass is written")
        return 2
    _say(batch_run.forget(result.merged, scope))
    return red(whole, result.merged)


def red(whole: batch_run.Integration, merged: List[batch_pick.Member]) -> int:
    """A red batch run again once; still red, the trunk verified alone, and with the trunk green its breaking members
    found by halves, each named by a red run."""
    again = whole.verify(merged)
    _say(again.lines)
    if again.state != batch_run.FAIL:
        print("batch red, then " + ("green on a rerun: flaky, so no member is named and no pass is written"
                                    if again.ok else "could not run on a rerun: no member is named"))
        return 1 if again.ok else 2
    trunk = whole.verify([])
    _say(trunk.lines)
    if not trunk.ok:
        print(f"batch could not run: the trunk {whole.trunk[:12]} alone is {'red' if trunk.state == batch_run.FAIL else 'not verified'},"
              " so no member is named")
        return 2

    def part(members_: List[batch_pick.Member]) -> str:
        found = whole.verify(members_)
        _say(found.lines)
        return found.state if len(found.merged) == len(members_) else batch_run.ERROR

    try:
        found = batch_run.bisect(merged, part)
    except batch_run.CannotRun as exc:
        print(f"batch red, and the bisect stopped: {exc}; no member is named")
        return 2
    for members_, why in found:
        print(f"batch red: {why}; " + ", ".join(f"{m.branch}@{m.head[:12]}" for m in members_) + " need their own verify")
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
