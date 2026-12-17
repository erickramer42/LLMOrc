"""The reader router's table and what it would pick per class and today's reader, from stored records and git, no model (ADR-0128)."""

import json
import sys
from datetime import date
from pathlib import Path
from typing import List

from agent_tools import grades, review
from tasks import router, router_data
from tasks.board import Board, TaskError, records_dir
from tasks.projects import ProjectError


def describe(report: dict, rule: router.Rule) -> List[str]:
    since = f" since {report['since']}" if report["since"] else ""
    lines = [f"{report['project']} reader table on {report['ref']}{since}: each class and reader's reads, "
             f"valid blockers a read, escape candidates an approval of a merged PR, dollars a read",
             f"{'class':<10}{'reader':<28}{'reads':>6}{'blk/read':>10}{'approvals':>10}{'esc/appr':>10}{'$/read':>9}"]
    for c in report["cells"]:
        r = c["rates"]
        esc = "-" if r["escapes_per_approval"] is None else f"{r['escapes_per_approval']:.3f}"
        lines.append(f"{c['class']:<10}{c['reader']:<28}{c['reads']:>6}{r['valid_blockers_per_read']:>10.3f}"
                     f"{c['approvals']:>10}{esc:>10}{r['usd_per_read']:>9.3f}")
    lines.append(f"picks with today's reader as the row, needing {rule.min_reads} reads and "
                 f"{rule.min_approvals} approvals a cell, a saving of ${rule.min_saving_usd:.2f} a read, "
                 f"escapes within {rule.escape_slack} and blockers within {rule.blocker_slack} of today's:")
    for c in report["cells"]:
        got = router.pick(report, rule, c["class"], c["reader"])
        lines.append(f"  {c['class']:<10}{c['reader']:<28}-> {got['reader']:<28}{got['why']}")
    if report["not_fetched"]:
        lines.append(f"{report['ref']} not refreshed, escapes may be stale: {report['not_fetched']}")
    lines.append("escape candidates are not confirmed escapes; --explain CLASS lists the records, "
                 "blockers and fixes behind each cell")
    return lines


def explain(report: dict, cls: str) -> List[str]:
    cells = [c for c in report["cells"] if c["class"] == cls]
    if not cells:
        raise ValueError(f"no class {cls!r}: {', '.join(sorted({c['class'] for c in report['cells']}))}")
    lines = []
    for c in cells:
        t = c["trace"]
        lines.append(f"{cls} / {c['reader']}: {c['reads']} reads, ${c['usd']:.2f}")
        lines.append(f"  reads ({len(t['reads'])}): " + ", ".join(t["reads"]))
        lines.append(f"  blockers ({len(t['blockers'])}): record, pull request, file, how it ended")
        lines += [f"    {b['record']}  #{b['pr']}  {b['file']}  {b['state']}" for b in t["blockers"]]
        lines.append(f"  escape candidates ({len(t['escapes'])}): pull request, later fix commit, paths")
        lines += [f"    #{e['pr']}  {e['fix']}  {', '.join(e['paths'])}" for e in t["escapes"]]
    return lines


def main(args) -> int:
    try:
        proj = review.project(args.project)
        since = date.fromisoformat(args.since) if args.since else None
        report = router_data.collect(Board(projects_file=None), proj.name, since, args.ref,
                                     fetch=not args.no_fetch)
        areas = grades.load_config().areas or (proj.route.areas if proj.route else ())
        report["area_grades"] = router_data.area_grades(
            Path(args.grades) if args.grades else grades.default_path(proj.name), areas)
        rule = proj.router or router.Rule()
        text = "\n".join(explain(report, args.explain)) if args.explain else None
    except (grades.GradesError, review.ReviewError, ProjectError, TaskError, OSError, ValueError) as exc:
        print(f"cannot build the table: {exc}", file=sys.stderr)
        return 2
    if args.write is not None:
        path = Path(args.write) if args.write else router.table_path(records_dir(), proj.name)
        print(f"wrote {router_data.write(report, path)}", file=sys.stderr)
    if args.json:
        print(json.dumps(report, indent=1))
    else:
        print(text or "\n".join(describe(report, rule)))
    return 0
