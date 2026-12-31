"""Splits each week's list-price spend by project and kind (session, delegate, job, pool read, measurement), with the share spent above 200k context and the spend by model, beside the weekly spend before the limits doubled; reads files only."""

import argparse
import importlib.util
import json
import re
import sys
from collections import Counter
from datetime import datetime, timedelta
from pathlib import Path
from typing import Dict, Iterator, List, NamedTuple, Optional, Tuple

_spec = importlib.util.spec_from_file_location("token_burn", Path(__file__).resolve().with_name("token_burn.py"))
token_burn = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(token_burn)

SESSION, DELEGATE, JOB, POOL, MEASUREMENT = "session", "delegate", "job", "pool read", "measurement"
KINDS = (SESSION, DELEGATE, JOB, POOL, MEASUREMENT)
OTHER = "other"
BIG = 200_000
WEEK = timedelta(days=7)
REPLAY_ROUTE = "m60"
MEASURE_DEFAULT = r"(?:^|/)(?:m\d+-|[^/]*measure)"
JOB_DEFAULT = "dispatch"
CONTEXT_KEYS = ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens")


class Call(NamedTuple):
    when: datetime
    project: str
    kind: str
    model: str
    tokens: dict
    fast: bool
    context: int


def classify(cwd: str, nested: bool, projects: Dict[str, List[str]], measure: "re.Pattern", job: "re.Pattern") -> Tuple[str, str]:
    """A call's project (the first whose marker is in its working folder, else other) and kind: a measurement's
    folder first, then a delegate's transcript (nested: below its session's folder), then a dispatcher job's
    folder, else a session."""
    where = cwd.replace("\\", "/").lower()
    project = next((name for name, marks in projects.items() if any(m.lower() in where for m in marks)), OTHER)
    if measure.search(where):
        return project, MEASUREMENT
    if nested:
        return project, DELEGATE
    return project, JOB if job.search(where) else SESSION


def calls(root: Path, since: datetime, until: Optional[datetime], projects: Dict[str, List[str]],
          measure: "re.Pattern", job: "re.Pattern") -> Iterator[Call]:
    """Each model call of every transcript under root once, by message id, the copy with the most output kept,
    inside the window. A transcript more than two levels below root (root, a project's folder, the file) is a
    delegate's, kept in a folder of its session."""
    seen: Dict[str, tuple] = {}
    for path in sorted(root.rglob("*.jsonl")):
        try:
            if datetime.fromtimestamp(path.stat().st_mtime).astimezone() < since:
                continue
            handle = path.open(encoding="utf-8", errors="replace")
        except OSError:
            continue
        with handle:
            for n, line in enumerate(handle):
                if '"usage"' not in line or '"assistant"' not in line:
                    continue
                try:
                    entry = json.loads(line)
                    message = entry["message"]
                    usage = message["usage"]
                    when = token_burn.parse_time(entry["timestamp"])
                except (ValueError, KeyError, TypeError, AttributeError):
                    continue
                if entry.get("type") != "assistant" or not isinstance(usage, dict) or when < since \
                        or (until is not None and when >= until):
                    continue
                key = message.get("id") or f"{path}:{n}"
                held = seen.get(key)
                if held and (held[1].get("output_tokens") or 0) >= (usage.get("output_tokens") or 0):
                    continue
                seen[key] = (when, usage, message.get("model") or "", entry.get("cwd") or "",
                             len(path.relative_to(root).parts) > 2)
    for when, usage, model, cwd, nested in seen.values():
        project, kind = classify(cwd, nested, projects, measure, job)
        yield Call(when, project, kind, model, token_burn.buckets(usage), usage.get("speed") == "fast",
                   sum(usage.get(k) or 0 for k in CONTEXT_KEYS))


def pool_rows(project: str, path: Path, since: datetime, until: Optional[datetime]) -> Tuple[List[tuple], int]:
    """The pool ledger's reads in the window as (time, project, kind, model, dollars), and the lines that were not a
    ledger entry; a read on the replay route is a measurement."""
    rows, bad = [], 0
    if not path.is_file():
        return rows, bad
    for text in path.read_text(encoding="utf-8", errors="replace").splitlines():
        try:
            item = json.loads(text)
            when = token_burn.parse_time(item["time"])
            dollars = float(item["cost_usd"])
        except (ValueError, KeyError, TypeError):
            bad += 1
            continue
        if when >= since and (until is None or when < until):
            rows.append((when, project, MEASUREMENT if item.get("route") == REPLAY_ROUTE else POOL,
                         item.get("model") or "", dollars))
    return rows, bad


def week_start(when: datetime, anchor: datetime) -> datetime:
    """The start of the 7-day window of when, the windows running from anchor in both directions."""
    return anchor + ((when - anchor) // WEEK) * WEEK


class Cell:
    def __init__(self) -> None:
        self.usd = self.sized_usd = self.big_usd = 0.0
        self.calls = self.big_calls = 0
        self.sized = False


def tally(found: List[Call], pool: List[tuple], prices: dict, anchor: datetime):
    """Dollars per (week start, project, kind) as cells, per (week start, project, model) and the calls of a model with
    no price (their tokens are not dollars); a pool read has dollars and no context size."""
    cells: Dict[tuple, Cell] = {}
    models: Dict[tuple, float] = {}
    unpriced: Counter = Counter()
    for call in found:
        dollars = token_burn.estimate_usd(prices, call.model, call.tokens, call.fast)
        if dollars is None:
            unpriced[call.model or "?"] += 1
            continue
        week = week_start(call.when, anchor)
        cell = cells.setdefault((week, call.project, call.kind), Cell())
        cell.usd += dollars
        cell.calls += 1
        cell.sized = True
        cell.sized_usd += dollars
        if call.context > BIG:
            cell.big_usd += dollars
            cell.big_calls += 1
        models[(week, call.project, call.model or "?")] = models.get((week, call.project, call.model or "?"), 0.0) + dollars
    for when, project, kind, model, dollars in pool:
        week = week_start(when, anchor)
        cell = cells.setdefault((week, project, kind), Cell())
        cell.usd += dollars
        cell.calls += 1
        models[(week, project, model or "?")] = models.get((week, project, model or "?"), 0.0) + dollars
    return cells, models, unpriced


def share(cell: Cell) -> str:
    """The share of a cell's sized dollars (a pool or replay read has none) spent in calls above 200k context; n/a where
    no call's size is known."""
    if not cell.sized:
        return "n/a"
    return f"{100 * cell.big_usd / cell.sized_usd:.0f}%" if cell.sized_usd else "0%"


def report(cells: dict, models: dict, unpriced: Counter, before: Dict[str, Tuple[float, float]],
           now: datetime, used: List[str]) -> List[str]:
    lines = ["list-price estimate (USD; not a bill: no discounts or plan pricing), weeks of 7 days"]
    weeks = sorted({key[0] for key in cells})
    for week in weeks:
        days = min(7.0, (now - week).total_seconds() / 86400)
        lines.append(f"week from {week.strftime('%Y-%m-%d %H:%M')}" + (f" ({days:.1f} of 7 days so far)" if days < 7 else ""))
        for project in sorted({key[1] for key in cells if key[0] == week}):
            mine = {kind: cells[(week, project, kind)] for kind in KINDS if (week, project, kind) in cells}
            total = sum(c.usd for c in mine.values())
            line = f"  {project}: ${total:,.0f}"
            if project in before:
                low, high = before[project]
                line += f" (before the limits doubled ${low:,.0f} to ${high:,.0f} a week: {total / high:.1f}x its top)"
            lines.append(line)
            for kind in KINDS:
                if kind in mine:
                    c = mine[kind]
                    lines.append(f"    {kind:<12} ${c.usd:>9,.0f} {100 * c.usd / total if total else 0:>4.0f}%  "
                                 f"{c.calls:>6} calls  above 200k context: {share(c)}")
            sized = [c for c in mine.values() if c.sized]
            if sized:
                usd = sum(c.sized_usd for c in sized)
                lines.append(f"    {'all sized':<12} ${usd:>9,.0f}        above 200k context: "
                             f"{100 * sum(c.big_usd for c in sized) / usd if usd else 0:.0f}%")
            by_model = sorted(((m, v) for (w, p, m), v in models.items() if w == week and p == project),
                              key=lambda item: -item[1])
            lines.append("    by model: " + ", ".join(f"{m} ${v:,.0f}" for m, v in by_model))
    if used:
        lines.append("priced at (list prices per million tokens, input/output/cache read, by the longest id prefix): "
                     + "; ".join(used))
    if unpriced:
        lines.append("no price (calls counted, no dollars): " + ", ".join(f"{m} {n}" for m, n in unpriced.most_common()))
    return lines


def price_notes(models: Iterator[str], prices: dict) -> List[str]:
    out = []
    for model in sorted(set(models)):
        price = token_burn.price_of(prices, model)
        if price is not None:
            prefix = max((n for n in prices if model.startswith(n)), key=len)
            out.append(f"{model} as {prefix} {'/'.join(f'{x:g}' for x in price)}")
    return out


def pair(text: str, what: str) -> Tuple[str, str]:
    name, sep, value = text.partition("=")
    if not sep or not name or not value:
        raise ValueError(f"{what} takes NAME=VALUE, not {text!r}")
    return name, value


def parse_before(texts: List[str]) -> Dict[str, Tuple[float, float]]:
    """--before NAME=LOW-HIGH: a project's weekly spend range in USD before the limits doubled."""
    out = {}
    for text in texts:
        name, value = pair(text, "--before")
        low, sep, high = value.partition("-")
        try:
            out[name] = (float(low), float(high if sep else low))
        except ValueError:
            raise ValueError(f"--before takes NAME=LOW-HIGH dollars, not {text!r}") from None
        if not 0 < out[name][0] <= out[name][1]:
            raise ValueError(f"--before {name}: LOW must be above 0 and not above HIGH")
    return out


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("anchor", help="the start of a week's window, ISO (no offset means local); weeks run in 7-day steps from it")
    parser.add_argument("--since", help="the first time counted, ISO (default: the anchor)")
    parser.add_argument("--until", help="the last time counted, exclusive (default: now)")
    parser.add_argument("--transcripts", type=Path, default=Path.home() / ".claude" / "projects",
                        help="the folder of every project's transcripts (default: the client's, under the home folder)")
    parser.add_argument("--project", action="append", default=[], metavar="NAME=MARKER[,MARKER]",
                        help="a project and the text its transcripts' working folder holds (repeat); the rest is 'other'")
    parser.add_argument("--pool", action="append", default=[], metavar="NAME=LEDGER",
                        help="a project's pool cost ledger (worker_pool/<project>.costs.jsonl in the board's state; repeat)")
    parser.add_argument("--before", action="append", default=[], metavar="NAME=LOW-HIGH",
                        help="a project's weekly USD range before the limits doubled (repeat)")
    parser.add_argument("--measure", default=MEASURE_DEFAULT, help="a regex over the lowercase working folder: a measurement")
    parser.add_argument("--job", default=JOB_DEFAULT, help="a regex over the lowercase working folder: a dispatcher job")
    parser.add_argument("--prices", type=Path, default=None, help="the prices file (default: as token_burn.py)")
    args = parser.parse_args(argv)
    try:
        anchor = token_burn.parse_time(args.anchor)
        since = token_burn.parse_time(args.since) if args.since else anchor
        until = token_burn.parse_time(args.until) if args.until else None
        projects = {name: value.split(",") for name, value in (pair(t, "--project") for t in args.project)}
        ledgers = {name: Path(value) for name, value in (pair(t, "--pool") for t in args.pool)}
        before = parse_before(args.before)
        measure, job = re.compile(args.measure), re.compile(args.job)
        prices = token_burn.load_prices(args.prices or token_burn.prices_path())
    except (ValueError, OSError, re.error) as exc:
        parser.error(str(exc))
    if not args.transcripts.is_dir():
        parser.error(f"{args.transcripts} is not a folder")
    found = list(calls(args.transcripts, since, until, projects, measure, job))
    pool, bad = [], 0
    for name, path in ledgers.items():
        rows, skipped = pool_rows(name, path, since, until)
        pool += rows
        bad += skipped
    cells, models, unpriced = tally(found, pool, prices, anchor)
    now = until or datetime.now().astimezone()
    out = report(cells, models, unpriced, before, now, price_notes((c.model for c in found), prices))
    if bad:
        out.append(f"{bad} pool ledger lines were not entries and are left out")
    print("\n".join(out))
    return 0


if __name__ == "__main__":
    sys.exit(main())
