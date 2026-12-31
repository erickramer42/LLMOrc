"""Counts an agent project's model calls, context, tool traffic and list-price cost estimate from its main-session transcripts; reads files only."""

import argparse
import json
import os
import re
import sys
from collections import Counter
from datetime import datetime
from pathlib import Path
from typing import Iterator, List, Optional

READ_BASH = re.compile(r"(?:^|[\s;&|(])(?:sed\s+-n|grep|cat)\b")
WHERE = re.compile(r"agent_tools\S*\s+where\b")
TOOL_RESULT, PEER, NOTICE, OTHER = "tool result", "peer message", "task notification", "user or other"
BUCKETS = ("input", "cache_write_5m", "cache_write_1h", "cache_read", "output")
WRITE_5M, WRITE_1H, FAST = 1.25, 2.0, 2.0
UNBILLED = "<synthetic>"


def parse_time(text: str) -> datetime:
    """An ISO date or time; one without an offset is local time."""
    stamp = datetime.fromisoformat(text.replace("Z", "+00:00"))
    return stamp if stamp.tzinfo else stamp.astimezone()


def _entries(path: Path) -> Iterator[dict]:
    with path.open(encoding="utf-8", errors="replace") as handle:
        for line in handle:
            try:
                entry = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(entry, dict) and not entry.get("isSidechain"):
                yield entry


def _text_len(content) -> int:
    if isinstance(content, str):
        return len(content)
    if isinstance(content, list):
        return sum(len(b.get("text", "")) if isinstance(b, dict) and b.get("type") == "text"
                   else len(json.dumps(b)) for b in content)
    return len(json.dumps(content))


def _trigger(content) -> str:
    text = content if isinstance(content, str) else json.dumps(content)
    if "cross-session-message" in text:
        return PEER
    if "task-notification" in text:
        return NOTICE
    return OTHER


def _tool_kind(block: dict) -> str:
    name, given = block.get("name"), block.get("input") or {}
    if name == "Read":
        return "Read"
    if name == "Bash":
        command = given.get("command", "")
        if WHERE.search(command):
            return "where"
        if READ_BASH.search(command):
            return "Bash read"
    return "other"


def _blocks(content, kind: str) -> List[dict]:
    return [b for b in content if isinstance(b, dict) and b.get("type") == kind] \
        if isinstance(content, list) else []


def prices_path() -> Path:
    return Path(os.environ.get("LLMORCH_PRICES_FILE")
                or Path(__file__).resolve().parent.parent / "prices.json")


def load_prices(path: Path) -> dict:
    """{model id prefix: (input, output, cache read)} list dollars per million
    tokens from the prices file (examples/prices.example.json shows the shape); raises
    ValueError on a file that does not hold them."""
    try:
        given = json.loads(path.read_text(encoding="utf-8"))["prices"]
        return {name: tuple(float(row[k]) for k in ("input", "output", "cache_read"))
                for name, row in given.items()}
    except (KeyError, TypeError, AttributeError, json.JSONDecodeError) as exc:
        raise ValueError(f"{path.name} holds no prices: {type(exc).__name__} {exc}") from None


def price_of(prices: dict, model: Optional[str]) -> Optional[tuple]:
    """The model's prices by its longest listed id prefix; None for a model not listed."""
    names = [name for name in prices if (model or "").startswith(name)]
    return prices[max(names, key=len)] if names else None


def buckets(usage: dict) -> dict:
    """A call's tokens by billing bucket; cache writes without a TTL split count as 5-minute."""
    split = usage.get("cache_creation") or {}
    hour = split.get("ephemeral_1h_input_tokens") or 0
    five = split.get("ephemeral_5m_input_tokens")
    if five is None:
        five = (usage.get("cache_creation_input_tokens") or 0) - hour
    return {"input": usage.get("input_tokens") or 0, "cache_write_5m": five,
            "cache_write_1h": hour, "cache_read": usage.get("cache_read_input_tokens") or 0,
            "output": usage.get("output_tokens") or 0}


def estimate_usd(prices: dict, model: Optional[str], tokens: dict,
                 fast: bool = False) -> Optional[float]:
    """The call's cost at list prices, an estimate: no discounts, batch or
    regional pricing; fast mode at twice the standard rates. The client's own
    placeholder turns (model "<synthetic>", no tokens, no request) cost nothing."""
    if model == UNBILLED:
        return 0.0
    price = price_of(prices, model)
    if price is None:
        return None
    given, output, read = price
    per_million = (tokens["input"] * given + tokens["cache_write_5m"] * given * WRITE_5M
                   + tokens["cache_write_1h"] * given * WRITE_1H
                   + tokens["cache_read"] * read + tokens["output"] * output)
    return per_million / 1e6 * (FAST if fast else 1.0)


class Tally:
    def __init__(self, since: datetime, until: Optional[datetime]):
        self.since, self.until = since, until
        self.calls, self.tools, self.result_chars = {}, {}, Counter()
        self.sessions = set()
        self.usage = {}

    def inside(self, entry: dict) -> bool:
        try:
            stamp = parse_time(entry.get("timestamp") or "")
        except ValueError:
            return False
        return stamp >= self.since and (self.until is None or stamp < self.until)

    def session(self, path: Path) -> None:
        trigger = OTHER
        for n, entry in enumerate(_entries(path)):
            message = entry.get("message")
            if not isinstance(message, dict):
                message = {}
            content = message.get("content")
            inside = self.inside(entry)
            if entry.get("type") == "user":
                results = _blocks(content, "tool_result")
                trigger = TOOL_RESULT if results else _trigger(content)
                for block in results if inside else []:
                    kind = self.tools.get(block.get("tool_use_id"), "other")
                    self.result_chars[kind] += _text_len(block.get("content"))
            elif entry.get("type") == "assistant" and message.get("usage") and inside:
                usage = message["usage"]
                context = sum(usage.get(k) or 0 for k in (
                    "input_tokens", "cache_read_input_tokens", "cache_creation_input_tokens"))
                key = message.get("id") or f"{path.name}:{n}"
                self.calls[key] = (context, self.calls.get(key, (0, trigger))[1])
                day = parse_time(entry["timestamp"]).astimezone().date().isoformat()
                self.usage[key] = (day, path.stem, message.get("model"), buckets(usage),
                                   usage.get("speed") == "fast")
                self.sessions.add(path.stem)
                for block in _blocks(content, "tool_use"):
                    self.tools[block.get("id")] = _tool_kind(block)


def _at(ordered: List[int], q: float) -> int:
    return ordered[min(len(ordered) - 1, int(len(ordered) * q))] if ordered else 0


def _pct(part: float, whole: float) -> str:
    return f"{100 * part / whole:.1f}%" if whole else "0.0%"


def report(tally: Tally) -> List[str]:
    contexts = sorted(c for c, _ in tally.calls.values())
    total = sum(contexts)
    by_trigger, tokens = Counter(), Counter()
    for context, trigger in tally.calls.values():
        by_trigger[trigger] += 1
        tokens[trigger] += context
    kinds = Counter(tally.tools.values())
    reads = kinds["Read"] + kinds["Bash read"]
    chars = sum(tally.result_chars.values())
    read_chars = tally.result_chars["Read"] + tally.result_chars["Bash read"]
    until = tally.until.isoformat() if tally.until else "now"
    return [f"window {tally.since.isoformat()} to {until}; {len(tally.sessions)} main sessions",
            f"calls {len(contexts)}; context per call median {_at(contexts, 0.5)}, "
            f"p90 {_at(contexts, 0.9)}; total input {total}",
            "calls by trigger: " + "; ".join(
                f"{t} {n} ({_pct(tokens[t], total)} of input)" for t, n in by_trigger.most_common()),
            f"tool calls {sum(kinds.values())}; file reading {reads} ({_pct(reads, sum(kinds.values()))}"
            f": Read {kinds['Read']}, Bash sed -n/grep/cat {kinds['Bash read']}); "
            f"agent_tools where {kinds['where']}",
            f"tool result text {chars} chars; file reading {_pct(read_chars, chars)}"]


def totals(tally: Tally, by: str, prices: dict) -> List[dict]:
    """Calls, tokens by bucket and the list-price estimate per local day
    (by "day") or per session (by "session"), oldest first; a model with no
    listed price adds its tokens and its calls to unpriced_calls, not dollars."""
    rows = {}
    for day, session, model, tokens, fast in tally.usage.values():
        key = day if by == "day" else session
        row = rows.setdefault(key, {by: key, "first_day": day, "calls": 0,
                                    **{b: 0 for b in BUCKETS},
                                    "estimate_usd": 0.0, "unpriced_calls": 0})
        row["first_day"] = min(row["first_day"], day)
        row["calls"] += 1
        for b in BUCKETS:
            row[b] += tokens[b]
        dollars = estimate_usd(prices, model, tokens, fast)
        if dollars is None:
            row["unpriced_calls"] += 1
        else:
            row["estimate_usd"] += dollars
    ordered = sorted(rows.values(), key=lambda r: (r["first_day"], r[by]))
    for row in ordered:
        row["estimate_usd"] = round(row["estimate_usd"], 2)
        if by == "day":
            del row["first_day"]
    return ordered


def totals_report(tally: Tally, prices: dict) -> List[str]:
    lines = ["list-price estimate (USD; not a bill: no discounts or plan pricing)"]
    for by in ("day", "session"):
        lines.append(f"per {by}: calls, input, cache write 5m, cache write 1h, cache read, "
                     "output, estimate")
        for row in totals(tally, by, prices):
            unpriced = f" ({row['unpriced_calls']} calls unpriced)" if row["unpriced_calls"] else ""
            lines.append(f"  {row[by]} {row['calls']} " + " ".join(str(row[b]) for b in BUCKETS)
                         + f" ${row['estimate_usd']:.2f}{unpriced}")
    return lines


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="Count main-session model calls and tool traffic in an agent "
                    "project's transcripts between two times (ISO; no offset means local).")
    parser.add_argument("transcripts", type=Path, help="the folder of one project's session transcripts")
    parser.add_argument("since")
    parser.add_argument("until", nargs="?")
    parser.add_argument("--totals", action="store_true",
                        help="also print per-day and per-session tokens and a list-price estimate")
    parser.add_argument("--prices", type=Path, default=None,
                        help="the prices file for --totals (default: LLMORCH_PRICES_FILE, "
                             "else prices.json at the repo root)")
    args = parser.parse_args(argv)
    try:
        tally = Tally(parse_time(args.since), parse_time(args.until) if args.until else None)
        prices = load_prices(args.prices or prices_path()) if args.totals else {}
    except (ValueError, OSError) as exc:
        parser.error(str(exc))
    if not args.transcripts.is_dir():
        parser.error(f"{args.transcripts} is not a folder")
    for path in sorted(args.transcripts.glob("*.jsonl")):
        if datetime.fromtimestamp(path.stat().st_mtime).astimezone() >= tally.since:
            tally.session(path)
    print("\n".join(report(tally) + (totals_report(tally, prices) if args.totals else [])))
    return 0


if __name__ == "__main__":
    sys.exit(main())
