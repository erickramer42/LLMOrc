"""Optional OpenTelemetry traces of the board's pull request reads, built after the fact from the board, the pull request records and the pool ledger (ADR-0010)."""

import argparse
import hashlib
import json
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from mcp_server import __version__, tracing
from tasks import pool_budget, pr_review
from tasks.board import Board, TaskError
from tasks.board_records import STAMP, _finished_utc

if tracing.available():
    from opentelemetry import trace
    from opentelemetry.sdk.resources import Resource
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import BatchSpanProcessor, ConsoleSpanExporter
    from opentelemetry.sdk.trace.id_generator import IdGenerator
else:
    IdGenerator = object

LEDGER_ATTRS = (("model", "gen_ai.request.model"), ("route", "llmorch.route"),
                ("outcome", "llmorch.ledger_outcome"), ("calls", "llmorch.calls"),
                ("turns", "llmorch.turns"), ("duration_ms", "llmorch.duration_ms"))


class _Ids(IdGenerator):
    """Trace and span ids derived from the head and a span's key, so the same
    head exported twice is the same trace and a late span lands in it."""

    def __init__(self):
        self.head = ""
        self.key = ""

    def _digest(self, text: str, size: int) -> int:
        return int.from_bytes(hashlib.sha256(text.encode("utf-8")).digest()[:size], "big") or 1

    def generate_trace_id(self) -> int:
        return self._digest(self.head, 16)

    def generate_span_id(self) -> int:
        return self._digest(f"{self.head}/{self.key}", 8)


class Read(dict):
    """One board task of a head: its role there, the stored task and its ledger rows."""


def _ns(stamp: Optional[str]) -> Optional[int]:
    if not stamp:
        return None
    try:
        when = (datetime.strptime(stamp, STAMP).replace(tzinfo=timezone.utc)
                if stamp.endswith("Z") else datetime.fromisoformat(stamp))
    except ValueError:
        return None
    return int(when.timestamp() * 1_000_000_000)


def _roles(record: dict) -> List[Tuple[str, Optional[str]]]:
    shadow = (record.get("tribunal_shadow") or {}).get("task_id")
    out = [("read", record.get("task_id")), ("pair", record.get("pair_task")),
           ("full", (record.get("full_read") or {}).get("task_id"))]
    out += [("reread", r.get("task_id")) for r in record.get("rereads") or []]
    for e in record.get("earlier_reads") or []:
        out += [("replaced", e.get("task_id")), ("replaced", e.get("pair_task"))]
    out += [("shadow", c.get("task_id")) for c in record.get("shadow_copies") or []]
    return out + [("shadow", shadow)]


def collect(board: Board, project: str, record: dict) -> List[Read]:
    """The reads of one pull request head that the board and the ledger still hold."""
    rows: Dict[str, List[dict]] = {}
    for row in pool_budget.entries(pool_budget.ledger_path(board, project)):
        rows.setdefault(row["task_id"], []).append(row)
    reads = []
    for role, task_id in _roles(record):
        path = board.dir / f"{task_id}.json"
        if task_id and path.is_file() and all(r["task"]["task_id"] != task_id for r in reads):
            reads.append(Read(role=role, task=json.loads(path.read_text(encoding="utf-8")),
                              rows=rows.get(task_id, [])))
    return reads


def posts(record: dict) -> List[dict]:
    return [*(record.get("earlier") or []), *([record["review"]] if record.get("review") else [])]


class PullTracer:
    """One trace per pull request head: the head, each read (queued, each claim,
    the ledger's model, cost and turns) and each review posted."""

    def __init__(self, exporter, processor=None):
        self.ids = _Ids()
        provider = TracerProvider(resource=Resource.create(
            {"service.name": "llm-orchestrator", "service.version": __version__}),
            id_generator=self.ids)
        provider.add_span_processor(processor or BatchSpanProcessor(exporter))
        self.provider = provider
        self.tracer = provider.get_tracer("llmorch.pulls", __version__)
        self.spans = 0

    def _span(self, key: str, name: str, start: Optional[int], end: Optional[int],
              attrs: dict, parent=None):
        self.ids.key = key
        span = self.tracer.start_span(name, context=parent, start_time=start,
                                      attributes={k: v for k, v in attrs.items()
                                                  if v not in (None, "")})
        self.spans += 1
        if end is not None:
            span.end(end_time=max(end, start or end))
        return span

    def head(self, record: dict, reads: List[Read]) -> None:
        self.ids.head = f"{record['repo']}#{record['pr']}@{record['head']}"
        start = _ns(record["created_utc"])
        sent = posts(record)
        times = [_ns(p.get("posted_utc")) for p in sent]
        times += [_end(r["task"]) for r in reads]
        end = max([t for t in times if t] + [start])
        root = self._span("head", "pull request head", start, None, {
            "llmorch.repo": record["repo"], "llmorch.pr": record["pr"],
            "llmorch.head": record["head"], "llmorch.base": record.get("base"),
            "llmorch.read": record.get("read"), "llmorch.round": record.get("round"),
            "llmorch.labels": ",".join(record.get("labels") or []),
            "llmorch.reader": record.get("worker"),
            "llmorch.final_verdict": (record.get("review") or {}).get("event")})
        context = trace.set_span_in_context(root)
        for read in reads:
            self._read(read, context)
        for n, post in enumerate(sent):
            when = _ns(post.get("posted_utc"))
            self._span(f"post/{n}", "review posted", when, when, {
                "llmorch.review_event": post.get("event"), "llmorch.verdict": post.get("event"),
                "llmorch.review_id": post.get("id")}, context)
        root.end(end_time=end)

    def _read(self, read: Read, parent) -> None:
        task, rows = read["task"], read["rows"]
        key = f"read/{task['task_id']}"
        start, end = _ns(task["created_utc"]), _end(task)
        claim = task.get("claim") or {}
        attrs = {"llmorch.task_id": task["task_id"], "llmorch.role": read["role"],
                 "llmorch.kind": task["kind"], "llmorch.state": task["state"],
                 "llmorch.side": (task.get("pair") or {}).get("side"),
                 "llmorch.reader": claim.get("worker"), "llmorch.attempts": len(task["attempts"]),
                 "llmorch.claim_chars": (task.get("cost") or {}).get("claim_chars"),
                 "llmorch.worker_chars": (task.get("cost") or {}).get("worker_chars")}
        for ledger_key, name in LEDGER_ATTRS:
            values = [r[ledger_key] for r in rows if r.get(ledger_key) is not None]
            attrs[name] = (sum(values) if values and isinstance(values[0], (int, float))
                           else (values[-1] if values else None))
        if rows:
            attrs["llmorch.cost_usd"] = round(sum(r["cost_usd"] for r in rows), 4)
            attrs["llmorch.cost_estimated"] = any(r.get("estimated") for r in rows)
        result = task.get("result") or {}
        for part in ("blockers", "concerns"):
            if part in result:
                attrs[f"llmorch.{part}"] = len(result[part])
        span = self._span(key, f"read {read['role']}", start, None, attrs, parent)
        context = trace.set_span_in_context(span)
        claims = _claims(task)
        self._span(f"{key}/queued", "queued", start, _ns(claims[0]["claimed_utc"])
                   if claims else end, {}, context)
        for n, c in enumerate(claims):
            self._span(f"{key}/claim/{n}", "claim", _ns(c["claimed_utc"]), _ns(c["ended_utc"]),
                       {"llmorch.worker": c.get("worker"), "llmorch.claim_end": c["how"]}, context)
        span.end(end_time=max(end or start, start))

    def shutdown(self) -> None:
        self.provider.shutdown()


def _end(task: dict) -> Optional[int]:
    return _ns(_finished_utc(task)) or _ns(task["created_utc"])


def _claims(task: dict) -> List[dict]:
    """Every claim of the task in order, each with when and how it ended."""
    held = [(c, c.get("expired_utc"), "expired") for c in task.get("claims") or []]
    held += [(c, c.get("withdrawn_utc"), "withdrawn") for c in task.get("withdrawn_claims") or []]
    held += [(c, c.get("superseded_utc"), "superseded")
             for c in task.get("superseded_claims") or []]
    if task.get("claim"):
        done = task["attempts"][-1]["submitted_utc"] if task["attempts"] else None
        held.append((task["claim"], task["claim"].get("expired_utc") or done
                     or task["claim"]["claimed_utc"], "answered" if done else "held"))
    return sorted(({**c, "ended_utc": ended or c["claimed_utc"], "how": how}
                   for c, ended, how in held), key=lambda c: c["claimed_utc"])


def select(records: List[dict], number: Optional[int] = None, head: Optional[str] = None,
           seen: Optional[Dict[str, str]] = None) -> List[dict]:
    """The reviewed heads to export. With seen (head to the posted time already
    exported), those with a newer review; with a head (prefix), those; with a
    pull request or nothing, the one most recently reviewed."""
    reviewed = [r for r in records if r.get("review")]
    if seen is not None:
        return [r for r in reviewed if seen.get(r["head"]) != r["review"].get("posted_utc")]
    if head:
        return [r for r in reviewed if (number is None or r["pr"] == number)
                and r["head"].startswith(head)]
    pool = [r for r in reviewed if number is None or r["pr"] == number]
    return sorted(pool, key=lambda r: r["review"].get("posted_utc") or "")[-1:]


def _state_path(board: Board, project: str) -> Path:
    return board.dir.parent / "pr_traces" / f"{project}.json"


def main(argv: Optional[List[str]] = None, board: Optional[Board] = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m mcp_server.tracing_prs",
        description="Export pull request reads as OpenTelemetry traces (LLMORCH_OTEL, or --console).")
    parser.add_argument("project")
    parser.add_argument("--pr", type=int)
    parser.add_argument("--head", help="a head sha or its prefix")
    parser.add_argument("--new", action="store_true",
                        help="every head reviewed since the last --new export")
    parser.add_argument("--console", action="store_true", help="print the spans, as LLMORCH_OTEL=console")
    args = parser.parse_args(argv)
    exporter = (ConsoleSpanExporter() if args.console and tracing.available()
                else tracing.exporter_from_env())
    if exporter is None:
        print("tracing is off: install the otel extra (pip install .[otel]) and set LLMORCH_OTEL to otlp or "
              "console, or pass --console", file=sys.stderr)
        return 2
    board = board or Board()
    try:
        repo = pr_review.github_project(board, args.project).github
        records = [r for _, r in pr_review.pr_records(board, repo, args.pr)]
        state = _state_path(board, args.project)
        seen = (json.loads(state.read_text(encoding="utf-8")) if state.is_file() else {}) \
            if args.new else None
        chosen = select(records, args.pr, args.head, seen)
        tracer = PullTracer(exporter)
        for record in chosen:
            before = tracer.spans
            tracer.head(record, collect(board, args.project, record))
            print(f"exported #{record['pr']} {record['head'][:12]}: {tracer.spans - before} spans")
            if seen is not None:
                seen[record["head"]] = record["review"].get("posted_utc")
        tracer.shutdown()
    except TaskError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    if seen is not None and chosen:
        state.parent.mkdir(parents=True, exist_ok=True)
        state.write_text(json.dumps(seen, indent=2), encoding="utf-8")
    if not chosen:
        print("no reviewed head to export")
    return 0


if __name__ == "__main__":
    sys.exit(main())
