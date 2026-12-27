"""The worker pool's entry in projects.json, its cost ledger and the stage of a local day's spend (ADR-0006); files only, no network."""

import json
import math
import re
from datetime import date, datetime
from pathlib import Path
from typing import Dict, List, NamedTuple, Optional, Tuple

from tasks import profile_pin
from tasks.board import Board, TaskError
from tasks.projects import ProjectError, projects_path

OPEN, WARNING, LIGHT_ONLY, REACHED = "open", "warning", "light only", "budget reached"
WARN_SHARE = 0.8
MODEL_SLOT = "{model}"
TOP_PRS = 3
MAX_TOKENS_FLAG = "--max-tokens"
ROUTE = "uncopied"
ROUTE_KEY = "uncopied_route"
MERGE_ROUTE = MERGE_KEY = "merge_review"
REPLAY_ROUTE = "m60"
FAULT_CREDIT, FAULT_FAILURE = "credit", "failure"
ROUTE_FAILURES = 2
CREDIT_ERROR = re.compile(r"\bHTTP (?:402|429)\b")
WHY_CHARS = 200


class Limits(NamedTuple):
    daily_usd: float
    light_overflow_usd: float
    pr_daily_usd: Optional[float] = None

    @property
    def cap_usd(self) -> float:
        return self.daily_usd + self.light_overflow_usd


def _dollars(v) -> bool:
    """A finite number, never a bool: NaN and the infinities fail every cap's
    comparison, so they would read as room under it."""
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)


def limits(project: str, entry: dict) -> Limits:
    """The pool entry's day cap, light overflow and per pull request flag
    line (none when absent); raises ProjectError."""
    daily, overflow = entry.get("daily_usd"), entry.get("light_overflow_usd", 0)
    if not all(_dollars(v) for v in (daily, overflow)) or daily <= 0 or overflow < 0:
        raise ProjectError(f"project {project!r}: pool takes daily_usd, a positive number of "
                           "dollars, and light_overflow_usd, zero or more")
    per_pr = entry.get("pr_daily_usd")
    if per_pr is not None and (not _dollars(per_pr) or per_pr <= 0):
        raise ProjectError(f"project {project!r}: pool.pr_daily_usd takes a positive number "
                           "of dollars, or leave it out for no per pull request flag")
    return Limits(float(daily), float(overflow), None if per_pr is None else float(per_pr))


class Sample(NamedTuple):
    """The shadow-only mode (ADR-0072): from since, the pool reads only heads
    with a tribunal shadow copy, until its done reads cost usd."""
    since: datetime
    usd: float


def sample(project: str, entry: dict) -> Optional[Sample]:
    """The pool entry's shadow-only mode, None when off; raises ProjectError."""
    on = entry.get("only_shadow_copied", False)
    if not isinstance(on, bool):
        raise ProjectError(f"project {project!r}: pool.only_shadow_copied takes true or false")
    if not on:
        return None
    usd, since = entry.get("sample_usd"), entry.get("sample_since")
    try:
        start = datetime.fromisoformat(since)
    except (TypeError, ValueError):
        start = None
    if not _dollars(usd) or usd <= 0 or start is None or start.tzinfo is None:
        raise ProjectError(f"project {project!r}: pool.only_shadow_copied takes sample_usd, a "
                           "positive number of dollars, and sample_since, a time with its UTC "
                           "offset")
    return Sample(start, float(usd))


def sample_spent(rows: List[dict], since: datetime) -> float:
    """The dollars of the ledger's done reads of the pool's own route at or
    after since (a side route's rows, ADR-0077, are not the sample); raises
    TaskError on a done read with no time, so an unreadable ledger claims nothing."""
    total = 0.0
    for e in rows:
        if e.get("outcome") != "done":
            continue
        try:
            when = datetime.fromisoformat(e["time"])
            later = when >= since
        except (KeyError, TypeError, ValueError):
            raise TaskError(f"ledger entry of {e.get('task_id')} has no time with its UTC "
                            "offset") from None
        total += e["cost_usd"] if later and not e.get("route") else 0.0
    return round(total, 4)


class Price(NamedTuple):
    """Dollars per million tokens."""
    input: float
    output: float
    cache_read: float


def prices(project: str, entry: dict, strong: str, light: str,
           where: str = "pool") -> Tuple[Tuple[str, Price], ...]:
    """The pool entry's price table by model id prefix, () when it has none;
    raises ProjectError on a bad price or a table that leaves the strong or
    light model unpriced, so no call goes unpriced."""
    table = entry.get("prices")
    if table is None:
        return ()
    if not isinstance(table, dict) or not table:
        raise ProjectError(f"project {project!r}: {where}.prices takes a table of model id "
                           "prefixes to prices")
    out = []
    for name, row in table.items():
        cache = row.get("cache_read", row.get("input")) if isinstance(row, dict) else None
        if not isinstance(row, dict) or not all(
                _dollars(v) and v >= 0 for v in (row.get("input"), row.get("output"), cache)):
            raise ProjectError(f"project {project!r}: {where}.prices[{name!r}] takes input and "
                               "output, and optionally cache_read, each zero or more dollars "
                               "per million tokens")
        out.append((name, Price(float(row["input"]), float(row["output"]), float(cache))))
    for role, model in (("strong_model", strong), ("light_model", light)):
        if price_of(tuple(out), model) is None:
            raise ProjectError(f"project {project!r}: {where}.prices names no price for {role} "
                               f"{model!r}")
    return tuple(out)


def price_of(table: Tuple[Tuple[str, Price], ...], model: str) -> Optional[Price]:
    """The price of the longest prefix of the model id in the table, or None."""
    named = [(len(name), price) for name, price in table if model.startswith(name)]
    return max(named, key=lambda m: m[0])[1] if named else None


def usd(price: Price, usage) -> Optional[float]:
    """The dollars of a model usage's token counts (inputTokens without the
    cached ones, outputTokens, cacheReadInputTokens), None when they are not
    counts."""
    if not isinstance(usage, dict):
        return None
    counts = [usage.get(k, 0 if k == "cacheReadInputTokens" else None)
              for k in ("inputTokens", "outputTokens", "cacheReadInputTokens")]
    if not all(isinstance(c, int) and not isinstance(c, bool) and c >= 0 for c in counts):
        return None
    return round((counts[0] * price.input + counts[1] * price.output
                  + counts[2] * price.cache_read) / 1_000_000, 6)


class Route(NamedTuple):
    """The side route (ADR-0077): the command with MODEL_SLOT, its model, its
    price table, the output figure of its --max-tokens and its own day cap."""
    command: Tuple[str, ...]
    model: str
    prices: Tuple[Tuple[str, Price], ...]
    max_output_tokens: int
    daily_usd: float


def command_of(project: str, entry: dict, where: str) -> List[str]:
    """The entry's command, checked: a list of strings with MODEL_SLOT once;
    raises ProjectError."""
    command = entry.get("command") if isinstance(entry, dict) else None
    if (not isinstance(command, list) or not command
            or not all(isinstance(a, str) for a in command)
            or sum(a.count(MODEL_SLOT) for a in command) != 1):
        raise ProjectError(f"project {project!r}: {where}.command takes a list of strings "
                           f"with {MODEL_SLOT} once")
    return command


def route(project: str, entry: dict) -> Optional[Route]:
    """The pool entry's side route for heads with no tribunal shadow copy, None
    when it has none; raises ProjectError on one without a model, a price for
    it, estimate_from_prompt true with a positive --max-tokens, or a positive
    daily_usd."""
    raw = entry.get(ROUTE_KEY)
    if raw is None:
        return None
    where = f"pool.{ROUTE_KEY}"
    if not isinstance(raw, dict):
        raise ProjectError(f"project {project!r}: {where} takes an object")
    command = command_of(project, raw, where)
    model, daily = raw.get("model"), raw.get("daily_usd")
    if not isinstance(model, str) or not model.strip():
        raise ProjectError(f"project {project!r}: {where}.model takes a non-empty string")
    if not _dollars(daily) or daily <= 0:
        raise ProjectError(f"project {project!r}: {where}.daily_usd takes a positive number "
                           "of dollars")
    if raw.get("prices") is None:
        raise ProjectError(f"project {project!r}: {where}.prices takes a price for {model!r}")
    table = prices(project, raw, model, model, where)
    max_out = max_output_tokens(command)
    if raw.get("estimate_from_prompt") is not True or not max_out:
        raise ProjectError(f"project {project!r}: {where} takes estimate_from_prompt true and "
                           "a positive --max-tokens N in its command, to price a failed call")
    return Route(tuple(command), model, table, max_out, float(daily))


def merge_cap(project: str, entry: dict) -> float:
    """The day cap of merge-review's reads (ADR-0080); raises ProjectError
    when the pool entry has none."""
    raw = entry.get(MERGE_KEY)
    daily = raw.get("daily_usd") if isinstance(raw, dict) else None
    if not _dollars(daily) or daily <= 0:
        raise ProjectError(f"project {project!r}: pool.{MERGE_KEY} takes "
                           "{\"daily_usd\": <a positive number of dollars>}")
    return float(daily)


class PoolSpec(NamedTuple):
    """A project's pool from projects.json: the command, with MODEL_SLOT
    where the model goes; the strong and light models; the paths that take
    the strong one; the prefix of each worker's name; the day's limits; and
    whether a second model checks each blocker (pr_verify); and the
    shadow-only mode, or None; the price table by model id prefix, empty
    when the command reports its own cost; and, for a single-call command,
    estimate_from_prompt with the output figure of its --max-tokens; and the
    side route, or None (ADR-0077); and cache_order, whether a pass orders
    each read's prompt and runs the reads of one commit in turn so a later
    read hits the prompt cache, and cache_days, the local dates it is on
    for whatever cache_order says (ADR-0130)."""
    command: Tuple[str, ...]
    strong: str
    light: str
    strong_paths: Tuple[str, ...]
    prefix: str
    limits: Limits
    check_blockers: bool = False
    sample: Optional[Sample] = None
    prices: Tuple[Tuple[str, Price], ...] = ()
    estimate_from_prompt: bool = False
    max_output_tokens: int = 0
    route: Optional[Route] = None
    cache_order: bool = False
    cache_days: Tuple[str, ...] = ()


def pool_entry(board: Board, project: str):
    """The project's pool entry as written; raises ProjectError when it has none."""
    path = Path(board.projects_file or projects_path())
    try:
        entry = json.loads(profile_pin.read_path(path).read_text(encoding="utf-8"))["projects"][project]["pool"]
    except (OSError, ValueError, KeyError, TypeError):
        entry = None
    if entry is None:
        raise ProjectError(f"project {project!r} has no pool in {path.name}")
    return entry


def cache_switch(project: str, value) -> Tuple[bool, Tuple[str, ...]]:
    """pool.cache_order: true or false, or {"on_days": [local dates]} for the
    days it is on; raises ProjectError."""
    if isinstance(value, bool):
        return value, ()
    days = value.get("on_days") if isinstance(value, dict) and set(value) == {"on_days"} else None
    try:
        if not isinstance(days, list):
            raise ValueError
        return False, tuple(date.fromisoformat(d).isoformat() for d in days)
    except (TypeError, ValueError):
        raise ProjectError(f"project {project!r}: pool.cache_order takes true or false, or "
                           '{"on_days": ["YYYY-MM-DD", ...]}') from None


def ordered_on(spec: PoolSpec, when: datetime) -> PoolSpec:
    """The spec with cache_order on when its on_days name the local date of when."""
    return spec._replace(cache_order=spec.cache_order or day_of(when) in spec.cache_days)


def pool_spec(board: Board, project: str) -> PoolSpec:
    """The project's pool entry, checked; raises ProjectError."""
    entry = pool_entry(board, project)
    command = command_of(project, entry, "pool")
    texts = [entry.get(k) for k in ("strong_model", "light_model", "workers")]
    if not all(isinstance(t, str) and t.strip() for t in texts):
        raise ProjectError(f"project {project!r}: pool takes strong_model, light_model and "
                           "workers, each a non-empty string")
    strong_paths = entry.get("strong_paths", [])
    if not isinstance(strong_paths, list) or not all(isinstance(p, str) for p in strong_paths):
        raise ProjectError(f"project {project!r}: pool.strong_paths takes a list of paths")
    check = entry.get("check_blockers", False)
    if not isinstance(check, bool):
        raise ProjectError(f"project {project!r}: pool.check_blockers takes true or false")
    from_prompt = entry.get("estimate_from_prompt", False)
    if not isinstance(from_prompt, bool):
        raise ProjectError(f"project {project!r}: pool.estimate_from_prompt takes true or false")
    table = prices(project, entry, texts[0], texts[1])
    max_out = max_output_tokens(command)
    if from_prompt and table and not max_out:
        raise ProjectError(f"project {project!r}: pool.estimate_from_prompt needs a positive "
                           "output cap to price a failed call; add --max-tokens N to pool.command")
    ordered, days = cache_switch(project, entry.get("cache_order", False))
    shadow_only = sample(project, entry)
    return PoolSpec(tuple(command), texts[0], texts[1], tuple(strong_paths), texts[2],
                    limits(project, entry), check, shadow_only, table, from_prompt, max_out,
                    route(project, entry) if shadow_only else None, ordered, days)


def max_output_tokens(command: List[str]) -> int:
    """The positive number after --max-tokens (or --max-tokens=N) in the
    command, else 0."""
    for i, arg in enumerate(command):
        value = (arg.split("=", 1)[1] if arg.startswith(MAX_TOKENS_FLAG + "=")
                 else command[i + 1] if arg == MAX_TOKENS_FLAG and i + 1 < len(command) else "")
        if value.isascii() and value.isdigit() and int(value) > 0:
            return int(value)
    return 0


def with_max_tokens(command: List[str], n: int) -> List[str]:
    """The command with the number after --max-tokens (or --max-tokens=N) set to n."""
    out = list(command)
    for i, arg in enumerate(out):
        if arg.startswith(MAX_TOKENS_FLAG + "="):
            out[i] = f"{MAX_TOKENS_FLAG}={n}"
        elif arg == MAX_TOKENS_FLAG and i + 1 < len(out):
            out[i + 1] = str(n)
    return out


def prompt_bound(text: str, max_output: int) -> dict:
    """Token counts no read of this prompt can exceed: its UTF-8 bytes as
    the input (a token is at least a byte), max_output as the output."""
    return {"inputTokens": len(text.encode("utf-8")), "outputTokens": max_output}


def configured(projects_file: Path, project: str) -> Optional[Limits]:
    """The project's pool limits in the projects file; None when it has no
    pool; raises ProjectError on a pool whose limits are not numbers."""
    try:
        entry = json.loads(profile_pin.read_path(projects_file).read_text(encoding="utf-8"))["projects"][project]["pool"]
    except (OSError, ValueError, KeyError, TypeError):
        return None
    return limits(project, entry) if isinstance(entry, dict) else None


def folder(board: Board) -> Path:
    return board.dir.parent / "worker_pool"


def ledger_path(board: Board, project: str) -> Path:
    return folder(board) / f"{project}.costs.jsonl"


def health_path(board: Board, project: str) -> Path:
    return folder(board) / f"{project}.health.json"


def day_of(when: datetime) -> str:
    return when.astimezone().date().isoformat()


def entry(read: dict, when: datetime) -> dict:
    """The ledger line for one read: its calls' turns, cost and time summed,
    estimated when a failed call's cost was not reported."""
    calls = read.get("calls") or []
    return {"time": when.astimezone().isoformat(timespec="seconds"), "day": day_of(when),
            "task_id": read["task_id"], "pr": read["pr"], "poster": read.get("poster"),
            "side": read.get("side"),
            "worker": read["worker"], "model": read.get("model"), "outcome": read["outcome"],
            "calls": len(calls), "turns": sum(c.get("num_turns") or 0 for c in calls),
            "cost_usd": round(sum(c["total_cost_usd"] for c in calls), 4),
            "estimated": any(c.get("estimated") for c in calls),
            "duration_ms": sum(c.get("duration_ms") or 0 for c in calls),
            "secs": read.get("secs"), "commit": read.get("commit"),
            **({"route": read["route"]} if read.get("route") else {}),
            **_replays(calls),
            **_token_sums(calls), **({"cache_order": True} if read.get("cache_order") else {}),
            **({"fault": read["fault"], "why": " ".join(read["why"].split())[:WHY_CHARS]}
               if read.get("fault") else {})}


def _replays(calls: List[dict]) -> dict:
    """A read's replayed calls (ADR-0110), cost 0 each: replayed true, their count and the cost
    their originals reported, so a cost-per-read figure can drop or keep them."""
    again = [c for c in calls if c.get("replayed")]
    return ({"replayed": True, "replayed_calls": len(again),
             "replayed_original_usd": round(sum(c.get("original_cost_usd") or 0 for c in again), 4)}
            if again else {})


def _token_sums(calls: List[dict]) -> dict:
    """A read's token counts summed over its calls, as ledger fields, none
    when no call reported any."""
    counts = [c["tokens"] for c in calls if isinstance(c.get("tokens"), dict)]
    names = {"inputTokens": "input_tokens", "outputTokens": "output_tokens",
             "cacheReadInputTokens": "cache_read_tokens",
             "cacheCreationInputTokens": "cache_write_tokens"}
    return {field: sum(c.get(key, 0) for c in counts) for key, field in names.items()
            if any(key in c for c in counts)}


def append(path: Path, entries: List[dict]) -> None:
    if not entries:
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a", encoding="utf-8", newline="\n") as f:
        f.writelines(json.dumps(e, ensure_ascii=False) + "\n" for e in entries)


def spend(value) -> bool:
    """Whether a value is a spend: a finite number of zero or more (_dollars);
    a negative would read as room under a cap."""
    return _dollars(value) and value >= 0


def entries(path: Path) -> List[dict]:
    """Every ledger entry, cost as a float; raises TaskError on a line that
    is not a ledger entry or whose cost is not a spend, so an
    unreadable ledger claims nothing."""
    rows = []
    if not path.is_file():
        return rows
    for n, text in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        try:
            item = json.loads(text)
            item["cost_usd"] = float(item["cost_usd"])
            if not isinstance(item["day"], str) or not spend(item["cost_usd"]):
                raise TypeError
        except (ValueError, KeyError, TypeError, OverflowError):
            raise TaskError(f"{path.name} line {n} is not a ledger entry") from None
        rows.append(item)
    return rows


def spent_by_pr(rows: List[dict], when: datetime) -> Dict[int, float]:
    """Each pull request's dollars on the day of when, from ledger rows."""
    day, out = day_of(when), {}
    for e in rows:
        if e["day"] == day and isinstance(e.get("pr"), int):
            out[e["pr"]] = out.get(e["pr"], 0.0) + e["cost_usd"]
    return out


def costliest(rows: List[dict], n: int = TOP_PRS) -> List[dict]:
    """The n pull requests the rows spent most on, each with its dollars and reads."""
    per_pr: dict = {}
    for e in rows:
        if isinstance(e.get("pr"), int):
            dollars, reads = per_pr.get(e["pr"], (0.0, 0))
            per_pr[e["pr"]] = (dollars + e["cost_usd"], reads + 1)
    top = sorted(per_pr.items(), key=lambda kv: (-kv[1][0], kv[0]))[:n]
    return [{"pr": pr, "spent_usd": round(dollars, 2), "reads": reads}
            for pr, (dollars, reads) in top]


def stage(dollars: float, limits: Limits) -> str:
    if dollars >= limits.cap_usd:
        return REACHED
    if dollars >= limits.daily_usd:
        return LIGHT_ONLY
    if dollars >= WARN_SHARE * limits.daily_usd:
        return WARNING
    return OPEN


def today(path: Path, when: datetime, limits: Limits) -> dict:
    """The day's spend, reads, dollars per read, stage, limits and costliest
    pull requests, for the health file."""
    day = day_of(when)
    rows = [e for e in entries(path) if e["day"] == day and not e.get("route")]
    dollars, reads = round(sum(e["cost_usd"] for e in rows), 4), len(rows)
    return {"day": day, "spent_usd": dollars, "reads": reads,
            "usd_per_read": round(dollars / reads, 2) if reads else None,
            "stage": stage(dollars, limits), "daily_usd": limits.daily_usd,
            "light_overflow_usd": limits.light_overflow_usd, "top_prs": costliest(rows)}


def route_spent(rows: List[dict], when: datetime, name: str = ROUTE) -> float:
    """The day's dollars of the named route's rows, failed reads included."""
    day = day_of(when)
    return round(sum(e["cost_usd"] for e in rows
                     if e.get("route") == name and e["day"] == day), 4)


def describe(budget: dict) -> str:
    """The budget line: the cap is the daily cap plus the light overflow."""
    daily, light = budget["daily_usd"], budget["light_overflow_usd"]
    top = budget.get("top_prs") or []
    return (f"pool budget {budget['stage']}: ${budget['spent_usd']:.2f} of "
            f"${daily + light:g} cap" + (f" (${daily:g} + ${light:g} light)" if light else "")
            + f" spent {budget['day']}, {budget['reads']} reads"
            + (f" at ${budget['usd_per_read']:.2f} each" if budget["usd_per_read"] else "")
            + ("; most on " + ", ".join(f"#{p['pr']} ${p['spent_usd']:.2f} ({p['reads']} reads)"
                                         for p in top) if top else ""))


def current(board: Board, project: str, when: datetime) -> Optional[dict]:
    """The budget the pool's last pass found, when it is today's and past the warning share."""
    try:
        health = json.loads(health_path(board, project).read_text(encoding="utf-8"))
        budget = health["budget"]
        late = budget["day"] == day_of(when) and budget["stage"] != OPEN
    except (OSError, ValueError, KeyError, TypeError):
        return None
    return budget if late else None


def fault_of(why: str) -> str:
    """The credit fault for an HTTP 402 or 429 reply (no credit or quota, as
    ADR-0077 reads them), else a failure."""
    return FAULT_CREDIT if CREDIT_ERROR.search(why) else FAULT_FAILURE


def route_off(rows: List[dict], when: datetime) -> Optional[str]:
    """The error that turned the side route off for the local day of when: the
    first credit fault of its rows that day, else None."""
    day = day_of(when)
    for e in rows:
        if e.get("route") == ROUTE and e.get("fault") == FAULT_CREDIT and e["day"] == day:
            return e.get("why") or "a credit error"
    return None


def head_failures(rows: List[dict], pr: Optional[int], commit: str) -> int:
    """The side route's failed reads, credit faults aside, at the head of a
    pull request (pr) at the commit, on any day."""
    return sum(1 for e in rows if e.get("route") == ROUTE and e.get("fault") == FAULT_FAILURE
               and e.get("pr") == pr and e.get("commit") == commit)
