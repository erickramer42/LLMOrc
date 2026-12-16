"""Quality grades per area from fixed thresholds over data alone: blockers, escape candidates, churn and reverts; no model (ADR-0126)."""

import json
import os
import sys
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Dict, List, Optional

from agent_tools import grades_data, review
from tasks.board import Board, TaskError, records_dir
from tasks.projects import Project, ProjectError

DEFAULT_FILE = Path(__file__).with_name("grades.json")
LETTERS = "ABCD"
THIN = "n/a"
RATES = {"valid_blockers_per_100_commits": "valid_blockers", "escapes_per_100_commits": "escapes",
         "reverts_per_100_commits": "reverts"}
METRICS = (*RATES, "churn_lines")
KNOWN = {"window_days", "min_commits", "metrics", "areas"}


class GradesError(ValueError):
    """A grades config or window the command cannot use; the message says why."""


@dataclass(frozen=True)
class Config:
    window_days: int
    min_commits: int
    bounds: Dict[str, tuple]
    areas: grades_data.Areas


def load_config(path: Optional[Path] = None) -> Config:
    path = path or DEFAULT_FILE
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise GradesError(f"grades config {path} is not readable JSON: {exc}") from None
    if not isinstance(raw, dict) or set(raw) - KNOWN:
        raise GradesError(f"grades config {path.name} takes {', '.join(sorted(KNOWN))} only")
    for key in ("window_days", "min_commits"):
        if isinstance(raw.get(key), bool) or not isinstance(raw.get(key), int) or raw[key] < 1:
            raise GradesError(f"grades config {key} takes a whole number from 1")
    metrics = raw.get("metrics")
    if not isinstance(metrics, dict) or set(metrics) != set(METRICS):
        raise GradesError(f"grades config metrics names exactly {', '.join(METRICS)}")
    for name, bounds in metrics.items():
        if (not isinstance(bounds, list) or len(bounds) != len(LETTERS) - 1
                or not all(isinstance(b, (int, float)) and not isinstance(b, bool) for b in bounds)
                or bounds != sorted(bounds)):
            raise GradesError(f"grades config {name} takes {len(LETTERS) - 1} numbers, smallest first: "
                              f"the highest value that still earns {', '.join(LETTERS[:-1])}")
    areas = raw.get("areas", {})
    if not isinstance(areas, dict) or not all(
            isinstance(v, list) and v and all(isinstance(p, str) and p for p in v) for v in areas.values()):
        raise GradesError("grades config areas maps an area name to a list of path prefixes")
    return Config(raw["window_days"], raw["min_commits"], {k: tuple(v) for k, v in metrics.items()},
                  tuple((k, tuple(v)) for k, v in areas.items()))


def letter(value: float, bounds: tuple) -> str:
    """The best letter whose bound the value does not pass."""
    return next((LETTERS[i] for i, b in enumerate(bounds) if value <= b), LETTERS[-1])


def _rate(count: int, commits: int) -> float:
    return round(count * 100 / commits, 2)


def row(area: str, facts: dict, config: Config) -> dict:
    """One area's counts, rates, a letter per metric and the worst letter as its grade."""
    log = [c for c in facts["commits"] if area in c["lines"]]
    blockers = facts["blockers"].get(area, [])
    stored = {e: sum(b["state"] == e for b in blockers)
              for e in ("refuted_by_hand", "dropped_at_later_head", "still_open")}
    counts = {"valid_blockers": len(blockers) - stored["refuted_by_hand"],
              "escapes": len(facts["escapes"].get(area, [])),
              "reverts": sum(c["revert"] for c in log)}
    churn = sum(c["lines"][area] for c in log)
    out = {"area": area, "commits": len(log), "churn_lines": churn,
           "blockers": {"stored": len(blockers), **stored, "valid": counts["valid_blockers"]},
           "escape_candidates": counts["escapes"], "reverts": counts["reverts"],
           "rates": {}, "letters": {}, "grade": THIN}
    if len(log) < config.min_commits:
        out["why_not_graded"] = f"{len(log)} commits, fewer than min_commits {config.min_commits}"
        return out
    out["rates"] = {name: _rate(counts[key], len(log)) for name, key in RATES.items()}
    values = {**out["rates"], "churn_lines": churn}
    out["letters"] = {name: letter(values[name], config.bounds[name]) for name in METRICS}
    out["grade"] = max(out["letters"].values())
    return out


def build(board, project: Project, since: Optional[date], ref: str, config: Config,
          fetch: bool = True, today: Optional[date] = None) -> dict:
    today = today or date.today()
    since = since or today - timedelta(days=config.window_days)
    areas = config.areas or (project.route.areas if project.route else ())
    facts = grades_data.collect(board, project.name, since, ref, areas, fetch)
    names = [name for name, _ in areas] if areas else facts["folders"]
    seen = {a for c in facts["commits"] for a in c["lines"]} | set(facts["blockers"]) | set(facts["escapes"])
    ordered = names + sorted(seen - set(names))
    rows = [row(a, facts, config) for a in ordered]
    trace = {a: {"blockers": facts["blockers"].get(a, []), "escapes": facts["escapes"].get(a, []),
                 "commits": [{"sha": c["sha"][:12], "subject": c["subject"], "lines": c["lines"][a]}
                             for c in facts["commits"] if a in c["lines"]]} for a in ordered}
    return {"project": project.name, "repo": project.github, "ref": ref, "since": since.isoformat(),
            "generated_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "areas_from": "grades config" if config.areas else "route areas" if areas else "top folders",
            "min_commits": config.min_commits, "thresholds": {k: list(v) for k, v in config.bounds.items()},
            "approved_by_pool": facts["approved_by_pool"], "not_fetched": facts["not_fetched"],
            "areas": rows, "trace": trace}


def describe(report: dict) -> List[str]:
    lines = [f"{report['project']} quality grades on {report['ref']} since {report['since']} "
             f"({report['areas_from']}); worst letter of valid blockers, escape candidates and reverts per "
             "100 commits and churn lines, n/a under min_commits "
             f"{report['min_commits']}",
             f"{'area':<24}{'grade':>6}{'commits':>9}{'churn':>9}{'blockers':>14}{'escapes':>9}{'reverts':>9}"]
    for r in report["areas"]:
        b = r["blockers"]
        lines.append(f"{r['area']:<24}{r['grade']:>6}{r['commits']:>9}{r['churn_lines']:>9}"
                     f"{str(b['valid']) + '/' + str(b['stored']):>14}{r['escape_candidates']:>9}{r['reverts']:>9}")
    lines.append("blockers are valid/stored (stored minus refuted by hand); escapes are candidates, not "
                 "confirmed escapes; --explain AREA lists the records and commits")
    if report["not_fetched"]:
        lines.append(f"{report['ref']} not refreshed, the window may be stale: {report['not_fetched']}")
    return lines


def explain(report: dict, area: str) -> List[str]:
    rows = {r["area"]: r for r in report["areas"]}
    if area not in rows:
        raise GradesError(f"no area {area!r}: {', '.join(rows)}")
    r, t = rows[area], report["trace"][area]
    lines = [f"{area}: grade {r['grade']}" + (f" ({r['why_not_graded']})" if "why_not_graded" in r else "")]
    for name in METRICS:
        if name in r["letters"]:
            value = r["rates"].get(name, r["churn_lines"])
            lines.append(f"  {name} {value} -> {r['letters'][name]} (bounds {report['thresholds'][name]})")
    lines.append(f"blockers ({len(t['blockers'])}): record, pull request, file, how it ended")
    lines += [f"  {b['record']}  #{b['pr']}  {b['file']}  {b['state']}" for b in t["blockers"]]
    lines.append(f"escape candidates ({len(t['escapes'])}): later fix commit, the pull request its lines blame to")
    lines += [f"  {e['fix']}  #{e['pr']}  {', '.join(e['paths'])}" for e in t["escapes"]]
    lines.append(f"commits ({len(t['commits'])}, {r['churn_lines']} lines, {r['reverts']} reverts)")
    lines += [f"  {c['sha']}  {c['lines']:>6}  {c['subject']}" for c in t["commits"]]
    return lines


def write(report: dict, path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(f".{os.getpid()}.tmp")
    tmp.write_text(json.dumps({k: v for k, v in report.items() if k != "trace"}, indent=1) + "\n",
                   encoding="utf-8")
    os.replace(tmp, path)
    return path


def default_path(project: str) -> Path:
    return records_dir() / "grades" / f"{project}.json"


def main(args) -> int:
    try:
        proj = review.project(args.project)
        config = load_config(Path(args.config) if args.config else None)
        since = date.fromisoformat(args.since) if args.since else None
        report = build(Board(projects_file=None), proj, since, args.ref, config, fetch=not args.no_fetch)
        text = "\n".join(explain(report, args.explain)) if args.explain else None
    except (GradesError, review.ReviewError, ProjectError, TaskError, OSError, ValueError) as exc:
        print(f"cannot grade: {exc}", file=sys.stderr)
        return 2
    if args.write is not None:
        print(f"wrote {write(report, Path(args.write) if args.write else default_path(proj.name))}", file=sys.stderr)
    if args.json:
        print(json.dumps(report if args.explain else {k: v for k, v in report.items() if k != "trace"}, indent=1))
    else:
        print(text or "\n".join(describe(report)))
    return 0
