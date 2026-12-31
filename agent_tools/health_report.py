"""The health digest's problems, one OK/WARN/FAIL verdict, and its text and JSON, each problem naming the file to read and the fix (ADR-0120)."""

from datetime import datetime
from pathlib import Path
from typing import Optional

from agent_tools import health
from agent_tools.health import FAIL, OK, WARN, Problem, Report, Row
from tasks import service_restart

LOOK = {
    health.PR_WATCH: "pr_watch/{p}.health.json",
    health.POOL: "worker_pool/{p}.health.json",
    health.TRIBUNAL: "tribunal",
    health.CI_WATCH: "pr_watch/{p}.ci_watch.json",
    health.WEBHOOK: "pr_watch/{p}.webhook_service.log",
    health.KEEPER: "keeper/actions.jsonl",
    health.MCP: "mcp_http-*.err",
}
FILES = {service: (name, service_restart.command_line(service, "{p}")) for service, name in LOOK.items()}
PASSES = (health.PR_WATCH, health.POOL)
RESULTS_OK = ("ok", "ran", "up", "answers /healthz", "answered", "none")


def _n(count: int, noun: str) -> str:
    return f"{count} {noun}{'' if count == 1 else 's'}"


def _rel(report: Report, path: str) -> str:
    try:
        return "mcp_records/" + Path(path).relative_to(report.records).as_posix()
    except ValueError:
        return path


def _where(report: Report, service: str) -> tuple:
    name, fix = FILES[service]
    return f"mcp_records/{name.format(p=report.project)}", fix.format(p=report.project)


def _level(service: str) -> str:
    return FAIL if service in health.CRITICAL else WARN


def _row_problems(report: Report, row: Row) -> list:
    where, fix = _where(report, row.service)
    age = health._age(report.now, row.last)
    if row.state in (health.STATE_STOPPED, health.STATE_OFF):
        return []
    if row.state == health.STATE_ABSENT:
        return [Problem(_level(row.service), row.service, f"no record yet: {row.detail}", where, fix)]
    if row.state == health.STATE_STALE:
        gone = f"last pass {age} min ago" if age is not None else "no pass recorded"
        text = row.detail if row.service in (health.WEBHOOK, health.KEEPER) and row.detail else (
            f"{gone}, past its {row.period:g} min period" if row.period else "does not answer")
        return [Problem(_level(row.service), row.service, text, where, fix)]
    out = []
    if row.service in PASSES and row.result not in RESULTS_OK:
        out.append(Problem(WARN, row.service, f"last pass result {row.result}", where, fix))
    if row.service in PASSES and row.detail:
        out.append(Problem(FAIL, row.service, row.detail, where, fix))
    return out


def _read_problems(report: Report, down: set, off: frozenset = frozenset()) -> list:
    """Problems of the real reads only: a shadow copy is listed apart and never warns (ADR-0056)."""
    real = [r for r in report.reads if not r["shadow"]]
    old = [r for r in real if (r["age_minutes"] or 0) > report.cfg.read_minutes]
    out = []
    if old:
        first = max(old, key=lambda r: r["age_minutes"] or 0)
        fix = (service_restart.command_line(first["services"][0], report.project) if first["services"]
               else f"python -m tasks pr-actions --project {report.project}")
        out.append(Problem(WARN, "reads", f"{len(old)} of {_n(len(real), 'read')} wait past {report.cfg.read_minutes:g} min; "
                           f"oldest {first['task_id']} {first['age_minutes']} min", f"mcp_records/tasks/{first['task_id']}.json", fix))
    for service in sorted(down | off):
        held = [r for r in real if service in r["services"]]
        if held:
            where, fix = _where(report, service)
            why = "whose task is disabled" if service in off else "which is down"
            out.append(Problem(WARN, "reads", f"{_n(len(held), 'read')} held for {service}, {why}", where, fix))
    return out


def _budget_problem(report: Report) -> Optional[Problem]:
    stage = (report.budget or {}).get("stage")
    if stage in (None, "open"):
        return None
    where = f"mcp_records/worker_pool/{report.project}.costs.jsonl"
    fix = "raise pool.daily_usd in projects.json, or wait for the local day to roll"
    return Problem(FAIL if stage == "budget reached" else WARN, "pool-budget", report.budget["line"], where, fix)


def problems(report: Report) -> list:
    """Every WARN and FAIL, FAIL first."""
    out = [p for row in report.rows for p in _row_problems(report, row)]
    down = {r.service for r in report.rows if r.state in (health.STATE_STALE, health.STATE_STOPPED)}
    out += _read_problems(report, down, frozenset(r.service for r in report.rows if r.detail == health.TASK_DISABLED) - down)
    stop = report.keeper_stop
    if stop:
        out.append(Problem(WARN, "lumo-keeper", f"STOP file takes out reader route {stop['route']} (Lumo)"
                           + (f": {stop['text']}" if stop["text"] else ""), _rel(report, stop["file"]),
                           "delete the file when Lumo is back; while it is off, drop the route from split.workers and "
                           "shadow_readers in projects.json"))
    if report.stop_writes:
        out.append(Problem(WARN, "stop-writes", report.stop_writes, "mcp_records/STOP_WRITES", "python -m tasks stop-writes off"))
    out += [Problem(WARN, "lane-docs", f"agent_tools {tool} is named in no lane doc", file,
                    f"add {tool} to {file}, or list it in lane_docs.exclude in projects.json")
            for tool, file in report.unnamed_tools]
    out += [p for p in [_budget_problem(report)] if p]
    if report.state_backup:
        out.append(Problem(WARN, "state-backup", report.state_backup, f"mcp_records/state_backup/{report.project}.json",
                           f"python -m agent_tools state-backup --project {report.project} --apply"))
    out += [Problem(WARN, "notify-held", line, f"mcp_records/pr_watch/{report.project}.held.json",
                    "start the session that inbox is for again so its ci_inbox hook saves its live pipe there, or run "
                    f"`python -m tasks pr-notify-inbox --project {report.project} --to <inbox file>` in a live session")
            for line in report.stuck_held]
    return sorted(out, key=lambda p: p.level != FAIL)


def analyze(report: Report) -> Report:
    report.problems = problems(report)
    return report


def _clock(when: Optional[datetime], now: datetime) -> str:
    if when is None:
        return "never"
    return when.astimezone(now.tzinfo).strftime("%m-%d %H:%M" if when.date() != now.date() else "%H:%M")


def _row_line(report: Report, row: Row) -> str:
    age = health._age(report.now, row.last)
    period = f"{row.period:g}m" if row.period else "-"
    return (f"  {row.service:<16}{row.state:<8}{_clock(row.last, report.now):<12}"
            f"{(str(age) + 'm') if age is not None else '-':<8}{period:<8}{row.result}")


def _read_line(r: dict) -> str:
    who = f"#{r['pr']}" if r["pr"] is not None else r["poster"]
    held = ",".join(r["workers"]) or "any"
    return f"  {r['task_id']} {who} at {r['head']} {r['age_minutes']}m, held for {held}"


def shadows(report: Report) -> dict:
    """The shadow copies waiting, apart from the real reads: count, oldest and the route's hourly cap (ADR-0056)."""
    copies = [r for r in report.reads if r["shadow"]]
    oldest = max(copies, key=lambda r: r["age_minutes"] or 0, default=None)
    return {"count": len(copies), "oldest_task_id": oldest["task_id"] if oldest else None,
            "oldest_minutes": oldest["age_minutes"] if oldest else None, "route": report.shadow_cap}


def shadow_line(report: Report) -> str:
    info, cap = shadows(report), report.shadow_cap
    text = f"shadow copies waiting: {info['count']}"
    if info["count"]:
        text += f", oldest {info['oldest_task_id']} {info['oldest_minutes']}m"
    if cap:
        text += f"; route {cap['route']} {cap['used']} of {cap['max']} actions this hour" + (", at its cap" if cap["at_cap"] else "")
    return text + "; withdrawn by pr-watch after shadow_minutes"


def describe(report: Report) -> list:
    lines = [f"health {report.project} {report.now.strftime('%Y-%m-%d %H:%M %z')}",
             f"  {'service':<16}{'state':<8}{'last pass':<12}{'age':<8}{'period':<8}result"]
    lines += [_row_line(report, row) for row in report.rows]
    real = [r for r in report.reads if not r["shadow"]]
    held = [r for r in real if (r["age_minutes"] or 0) > report.cfg.read_minutes]
    lines.append(f"reads waiting: {len(real)}, {len(held)} past {report.cfg.read_minutes:g} min")
    lines += [_read_line(r) for r in real[:5]]
    lines += [f"  ... {len(real) - 5} more" for _ in real[5:6]]
    lines.append(shadow_line(report))
    stop = report.keeper_stop
    lines.append("keeper STOP: " + (f"set, takes out {stop['route']}" + (f" ({stop['text']})" if stop["text"] else "") if stop else "none"))
    b = report.budget
    lines.append(b["line"] if b else "pool budget: no pool")
    lines.append("holds: " + ("; ".join(f"#{n} {why[:80]}" for n, why in sorted(report.holds.items())) or "none"))
    lines += [f"{p.level} {p.where}: {p.text} | look: {p.file} | fix: {p.fix}" for p in report.problems]
    n = len(report.problems)
    lines.append(OK if not n else f"{report.verdict}: {_n(n, 'problem')}")
    return lines


def as_json(report: Report) -> dict:
    return {"project": report.project, "time": report.now.isoformat(), "verdict": report.verdict,
            "services": [{"service": r.service, "state": r.state, "last": r.last.isoformat() if r.last else None,
                          "age_minutes": health._age(report.now, r.last), "period_minutes": r.period,
                          "result": r.result, "detail": r.detail} for r in report.rows],
            "reads": [r for r in report.reads if not r["shadow"]], "shadows": shadows(report), "keeper_stop": report.keeper_stop, "stop_writes": report.stop_writes,
            "budget": report.budget, "holds": {str(n): why for n, why in report.holds.items()},
            "problems": [p.__dict__ for p in report.problems]}
