"""The weekly outcome report: quality, time and tokens per merged pull request from job records, stream logs, session transcripts, git and gh, one page and one stored JSON row, with the change from the last stored row (ADR-0195)."""

import json
import os
import sys
from datetime import datetime
from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple

from agent_tools import outcome_calc as calc
from agent_tools import outcome_install, outcome_read, review, schedule_os, usage_log
from agent_tools.outcome_read import Unread
from tasks.board import records_dir

EPSILON = 1e-9


def _source(call: Callable):
    try:
        return call()
    except Unread as exc:
        return exc


def gather(proj, since: datetime, until: datetime, args, run=outcome_read.default_run) -> Dict[str, object]:
    """Every source read once; a source that cannot be read is the Unread that says why."""
    from tasks import dispatch_config
    try:
        cfg = dispatch_config.load(proj.name)
        trunk, repo = args.base or cfg.trunk, args.repo or str(cfg.repo)
    except dispatch_config.DispatchError as exc:
        trunk, repo, cfg = args.base or "main", args.repo or str(proj.root), Unread(f"no dispatcher state: {exc}")
    ref = _source(lambda: outcome_read.trunk_ref(repo, trunk, run))
    return {"jobs": cfg if isinstance(cfg, Unread) else _source(lambda: outcome_read.job_records(proj.name)),
           "prs": _source(lambda: outcome_read.merged_prs(proj.github, trunk, since, until, run)),
           "commits": ref if isinstance(ref, Unread) else _source(lambda: outcome_read.trunk_commits(repo, ref, since, until, run)),
           "sessions": _source(lambda: outcome_read.session_usage(
               Path(args.transcripts) if args.transcripts else outcome_read.sessions_folder(proj.root), since, until)),
           "usage": _source(lambda: outcome_read.usage_calls(usage_log.log_path(), since, until)),
           "repo": repo, "own": Path(proj.root).resolve().name}


def culprit_reader(repo: str, run=outcome_read.default_run) -> Callable[[dict], List[Tuple[str, bool]]]:
    """For a fix commit, each commit that last wrote the lines it changed, with whether any of them is a code line, capped at
    HUNK_CAP hunks."""
    def culprits(fix: dict) -> List[Tuple[str, bool]]:
        found: Dict[str, bool] = {}
        left = outcome_read.HUNK_CAP
        for path, spans in outcome_read.old_ranges(repo, fix["sha"], run).items():
            for span in spans[:left]:
                for sha in outcome_read.blamed(repo, fix["sha"], path, span, run):
                    found[sha] = found.get(sha, False) or not outcome_read.is_docs_path(path)
            left -= min(len(spans), left)
            if not left:
                break
        return sorted(found.items())
    return culprits


def _cached(read: Callable[[dict], object]) -> Callable[[dict], object]:
    """A reader of one record's stream log that reads each log once; a log that cannot be read raises Unread each time."""
    seen: Dict[str, object] = {}

    def of(rec: dict):
        key = str(rec.get("log"))
        if key not in seen:
            try:
                seen[key] = read(rec)
            except Unread as exc:
                seen[key] = exc
        if isinstance(seen[key], Unread):
            raise seen[key]
        return seen[key]
    return of


def build(got: Dict[str, object], since: datetime, until: datetime, run=outcome_read.default_run,
          times_of: Optional[Callable] = None, denials_of: Optional[Callable] = None) -> Dict[str, dict]:
    """Each part of the report from the sources."""
    times_of = times_of or _cached(lambda rec: outcome_read.stream_times(outcome_read.log_path_of(rec)))
    denials_of = denials_of or _cached(lambda rec: outcome_read.stream_denials(outcome_read.log_path_of(rec)))
    jobs, prs = got["jobs"], got["prs"]
    merged_total = None if isinstance(prs, Unread) else len(prs)
    parts: Dict[str, dict] = {}
    if isinstance(prs, Unread) or isinstance(jobs, Unread):
        why = str(prs if isinstance(prs, Unread) else jobs)
        parts.update({name: calc.unread(why) for name in ("time", "cost", "fix")})
        parts["cost"]["sessions"] = (calc.unread(str(prs)) if merged_total is None else
                                     calc.session_part(got["sessions"], merged_total))
    else:
        rows = calc.merged_rows(jobs, prs)
        parts["time"] = calc.time_part(rows, times_of)
        parts["fix"] = calc.fix_part(rows)
        parts["cost"] = calc.cost_part(rows, got["sessions"], merged_total)
    parts["scope"] = calc.scope_part(got["commits"])
    parts["escape"] = (calc.unread(str(prs)) if isinstance(prs, Unread) else
                       calc.escape_part(prs, got["commits"], culprit_reader(got["repo"], run), merged_total))
    parts["refused"] = (calc.unread(str(jobs)) if isinstance(jobs, Unread) else
                        calc.refused_part(jobs, since, until, denials_of))
    parts["usage"] = calc.usage_part(got["usage"], got["own"])
    return parts


def fmt(value, unit: str = "", digits: int = 2) -> str:
    return "n/a" if value is None else f"{unit}{value:.{digits}f}"


def _row(label: str, stat: dict, unit: str = "", digits: int = 2) -> str:
    if not stat.get("n"):
        return f"  {label:<18} n/a (nothing read)"
    return (f"  {label:<18} median {fmt(stat['median'], unit, digits)}, p90 {fmt(stat['p90'], unit, digits)}, "
            f"mean {fmt(stat['mean'], unit, digits)} (n={stat['n']})")


def _time_lines(part: dict) -> List[str]:
    if not part["ok"]:
        return [f"Time: cannot read: {part['why']}"]
    out = [f"Start to merge, hours, {part['prs']} merged pull requests of {part['items']} job items:"]
    out += [_row(name, part[name], digits=2) for name in ("total", "model", "build", "queue", "wait")]
    out.append(_row("(CI wait in rounds)", part["ci"], digits=2))
    for why, count in part["unread"].items():
        lacking = "queue, build or wait" if why == calc.NO_QUEUE else "model, build or wait"
        out.append(f"  {count} pull requests have no {lacking}: {why}")
    return out


def _cost_lines(part: dict) -> List[str]:
    out = []
    if part["ok"]:
        out += [f"Cost and tokens per merged job item ({part['items']} items, records' own figures"
                + (f", {part['estimated']} rounds estimated" if part["estimated"] else "") + "):",
                _row("cost", part["cost"], "$"), _row("tokens", part["tokens"], digits=0),
                _row("cache-read tokens", part["cache_read"], digits=0)]
        out += [f"  {count} items left out of cost and tokens: {why}" for why, count in part["left_out"].items()]
    else:
        out.append(f"Cost and tokens per job item: cannot read: {part['why']}")
    sess = part.get("sessions")
    if sess is None:
        return out
    if not sess["ok"]:
        return out + [f"Main checkout sessions: cannot read: {sess['why']}"]
    out.append(f"Main checkout sessions, per merged pull request ({sess['sessions']} sessions, {sess['pr_count']} pull requests "
               f"of all kinds): cost {fmt(sess['cost_per_pr'], '$')}, tokens {sess['tokens_per_pr']:,.0f}, "
               f"cache-read {sess['cache_read_per_pr']:,.0f}" + (f" ({sess['why']})" if sess["why"] else ""))
    return out


def _fix_lines(part: dict) -> List[str]:
    if not part["ok"]:
        return [f"Fix rounds: cannot read: {part['why']}"]
    causes = ", ".join(f"{k} {v}" for k, v in part["causes"].items()) or "none"
    share = fmt(None if part["zero_share"] is None else 100 * part["zero_share"], digits=0)
    return [f"Fix rounds per merged item: mean {fmt(part['rounds'].get('mean'))}, p90 {fmt(part['rounds'].get('p90'), digits=0)}, "
            f"{share}% with none; started by: {causes}"]


def _scope_lines(part: dict) -> List[str]:
    if not part["ok"]:
        return [f"Fix commits by scope: cannot read: {part['why']}"]
    if not part["fixes"]:
        return [f"Fix commits by scope: none of {part['commits']} commits is a fix"]
    shown = ", ".join(f"{k} {100 * s:.0f}% ({n})" for k, (n, s) in list(part["scopes"].items())[:8])
    return [f"Fix commits by scope ({part['fixes']} of {part['commits']} commits): {shown}"]


def _escape_lines(part: dict) -> List[str]:
    if not part["ok"]:
        return [f"Escapes: cannot read: {part['why']}"]
    top = ", ".join(f"#{n} ({c})" for n, c in part["top"]) or "none"
    skipped = "".join(f"; {n} fix commits skipped: {why}" for why, n in part["skipped"].items())
    docs = f", and {part['docs_only']} more on docs lines only" if part["docs_only"] else ""
    return [f"Escapes (candidates: later fix commits on a pull request's code lines): {part['candidates']} on {part['prs_with']} of "
            f"{part['prs']} pull requests, {fmt(part['per_pr'])} per pull request{docs}; most: {top}{skipped}"]


def _refused_lines(part: dict) -> List[str]:
    if not part["ok"]:
        return [f"Refused commands: cannot read: {part['why']}"]
    ids = ", ".join(f"{k} {v}" for k, v in list(part["ids"].items())[:8]) or "none"
    tail = f"; {part['unnamed']} with no rule id in the record or its stream log" if part["unnamed"] else ""
    logs = f"; ids of {part['from_logs']} read from stream logs" if part["from_logs"] else ""
    return [f"Refused commands, {part['denials']} in {part['records']} job rounds ({fmt(part['per_record'])} a round) by rule id: "
            f"{ids}{tail}{logs}"]


def _usage_lines(part: dict) -> List[str]:
    if not part["ok"]:
        return [f"agent_tools exit-2 share: cannot read: {part['why']}"]
    who = ", ".join(f"{k} {v[1]}/{v[0]}" for k, v in part["callers"].items())
    mine = f"; {part['own']} alone {100 * part['own_share']:.1f}%" if part["own_share"] is not None else ""
    return [f"agent_tools exit-2 share: {100 * part['share']:.1f}% ({part['misuse']} of {part['calls']} calls{mine}; by caller {who})"]


def describe(row: dict) -> List[str]:
    parts = row["parts"]
    out = [f"Outcome report {row['project']}, {row['since'][:16]} to {row['until'][:16]}"]
    for lines in (_time_lines(parts["time"]), _cost_lines(parts["cost"]), _fix_lines(parts["fix"]), _scope_lines(parts["scope"]),
                  _escape_lines(parts["escape"]), _refused_lines(parts["refused"]), _usage_lines(parts["usage"])):
        out += lines
    return out


def store_path(project: str) -> Path:
    return records_dir() / "outcome_report" / f"{project}.jsonl"


def read_rows(path: Path) -> List[dict]:
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    rows = []
    for line in lines:
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if isinstance(row, dict) and "key" in row and isinstance(row.get("metrics"), dict):
            rows.append(row)
    return rows


def write_rows(path: Path, rows: List[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(f".{os.getpid()}.tmp")
    tmp.write_text("".join(json.dumps(r, sort_keys=True, separators=(",", ":")) + "\n" for r in rows), encoding="utf-8")
    os.replace(tmp, path)


def prior_row(rows: List[dict], key: str) -> Optional[dict]:
    """The latest stored row of another window."""
    other = [r for r in rows if r["key"] != key]
    return max(other, key=lambda r: r.get("generated") or "") if other else None


COUNTED_KEYS = (("fix_commits.share.", "scope"), ("refused.id.", "refused"))


def _figure(row: dict, name: str) -> Optional[float]:
    """A stored figure; a per-scope or per-rule one is only written when its count is not zero, so a missing one is 0 when its
    part was read and unread when the part was not."""
    value = row["metrics"].get(name)
    if value is not None:
        return value
    for prefix, part in COUNTED_KEYS:
        if name.startswith(prefix):
            parts = row.get("parts")
            if isinstance(parts, dict) and part in parts:
                read = bool(parts[part].get("ok"))
            else:
                read = part == "refused" and row["metrics"].get("refused.total") is not None
            return 0.0 if read else None
    return None


def change_lines(row: dict, prior: Optional[dict]) -> List[str]:
    """The change from the last stored row, one line per figure that moved; a figure unread in either is said so."""
    if prior is None:
        return ["Change: no earlier stored row to compare with"]
    out = [f"Change since the row of {prior['since'][:10]} to {prior['until'][:10]} (stored {prior['generated'][:16]}):"]
    now, then = row["metrics"], prior["metrics"]
    for name in sorted(set(now) | set(then)):
        new, old = _figure(row, name), _figure(prior, name)
        if new is None and old is None:
            continue
        if new is None or old is None:
            out.append(f"  {name}: {fmt(old, digits=3)} -> {fmt(new, digits=3)} (unread in one of the two)")
        elif abs(new - old) > EPSILON:
            out.append(f"  {name}: {old:.3f} -> {new:.3f} ({new - old:+.3f})")
    return out if len(out) > 1 else out + ["  no figure moved"]


def make_row(proj_name: str, parts: Dict[str, dict], since: datetime, until: datetime, now: datetime) -> dict:
    return {"key": f"{since:%Y-%m-%d}..{until:%Y-%m-%d}", "project": proj_name, "since": since.isoformat(timespec="seconds"),
            "until": until.isoformat(timespec="seconds"), "generated": now.isoformat(timespec="seconds"),
            "metrics": calc.metrics(parts), "parts": parts}


def install_command(args) -> int:
    try:
        proj = review.project(args.project, github=False)
        lines = outcome_install.describe(proj.name, os_name=args.os)
        if args.apply:
            try:
                lines += outcome_install.register(proj.name, os_name=args.os)
            except schedule_os.ScheduleError as exc:
                print(f"cannot register the weekly task: {exc}", file=sys.stderr)
                return 2
    except (review.ReviewError, ValueError, OSError) as exc:
        print(f"cannot plan the weekly task: {exc}", file=sys.stderr)
        return 2
    print("\n".join(lines))
    return 0


def main(args, now: Optional[datetime] = None, run=outcome_read.default_run) -> int:
    if args.install:
        return install_command(args)
    now = now or datetime.now().astimezone()
    try:
        since = outcome_read.parse_when(args.since, now)
        until = outcome_read.parse_when(args.until, now) if args.until else now
        proj = review.project(args.project)
    except (Unread, review.ReviewError) as exc:
        print(f"cannot make the outcome report: {exc}", file=sys.stderr)
        return 2
    if until <= since:
        print("cannot make the outcome report: --until is not after --since", file=sys.stderr)
        return 2
    parts = build(gather(proj, since, until, args, run), since, until, run)
    row = make_row(proj.name, parts, since, until, now)
    path = Path(args.store) if args.store else store_path(proj.name)
    rows = read_rows(path)
    changes = change_lines(row, prior_row(rows, row["key"]))
    if not args.no_store:
        try:
            write_rows(path, [r for r in rows if r["key"] != row["key"]] + [row])
        except OSError as exc:
            changes.append(f"the row was not stored: {exc}")
    if args.json:
        print(json.dumps({**row, "change": changes}, indent=1, sort_keys=True))
    else:
        print("\n".join(describe(row) + changes))
    return 1 if not any(p["ok"] for p in parts.values()) else 0
