"""One digest of a coordinator round from the coordination file, the action queue, GitHub and the review records, read only (ADR-0081)."""

import json
import re
import subprocess
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from agent_tools import board_rows, capacity, ci, lane_config, owner, prompt_wait, prs, prune, review, round_orphans
from agent_tools.logtext import shorten
from tasks import dispatch_config, dispatch_pace, dispatch_state, pr_actions, pr_service, profile_pin
from tasks.board import Board, TaskError
from tasks.projects import projects_path

BUDGET = 1536
LINE_CHARS = 110
NOW_CHARS = 100
SESSION_CHARS = 72
ERROR_CHARS = 70
NOW_HEADING = "## Now"
NOW_LINES = 3
SESSION_LINES = 6
ITEMS_SHOWN = 3
DRIFT_LOOKUPS = 8
MAIN = "main"
QUIET = ("questions", "prompts", "capacity", "pace")
QUESTION_CHARS = 90
BOARD_PARTS = ("now", "sessions")
CUT_ORDER = ("now", "sessions", "queue", "prs", "main", "orphans", "drift")
FAILS = (prune.PruneError, ci.CiError, review.ReviewError, prs.PrsError, owner.OwnerError, lane_config.LaneConfigError,
         TaskError, OSError, ValueError, KeyError, TypeError, json.JSONDecodeError)
REF = re.compile(r"(?<![\w/#])#(\d+)(?!\d)")
BEFORE_REF = re.compile(r"\b(?:since|after|from|by|via|of|before)\s+$")
CLOSED = re.compile(r"\b(?:merged|closed)\b", re.IGNORECASE)
PARENS = re.compile(r"\([^)]*\)")
SEGMENT = re.compile(r";\s*|\.\s+")
IDLE = re.compile(r"(?:cleared|idle|done)\b", re.IGNORECASE)
CONFLICT = "DIRTY"
SINCE = re.compile(r" \(since [^)]*\)")
EVENTS = {"APPROVE": "APPROVE", "REQUEST_CHANGES": "CHANGES", "COMMENT": "COMMENT"}


@dataclass
class Section:
    name: str
    lines: list[str] = field(default_factory=list)
    error: str = ""
    cut: int = 0
    full: list[str] = field(default_factory=list)

    def render(self) -> list[str]:
        if self.name in QUIET and not self.lines and not self.error:
            return []
        if self.error:
            return [f"{self.name}: not read ({self.error})"]
        if not self.lines and not self.cut:
            return [f"{self.name}: none"]
        if len(self.lines) == 1 and not self.cut:
            return [f"{self.name}: {self.lines[0]}"]
        more = [f"  ... {self.cut} more: --json lists all"] if self.cut else []
        return [f"{self.name}:"] + [f"  {x}" for x in self.lines] + more


@dataclass
class Digest:
    project: str
    when: datetime
    sections: list[Section]

    def lines(self) -> list[str]:
        return [f"round {self.project} {self.when:%m-%d %H:%M}"] + [x for s in self.sections for x in s.render()]


@dataclass
class Context:
    proj: object
    records: Path
    run: object
    now: datetime
    board_lines: list[str] = field(default_factory=list)
    board_config: dict = field(default_factory=dict)
    board_error: str = ""
    pulls: list[dict] = field(default_factory=list)
    pulls_error: str = ""
    no_lane: list[int] = field(default_factory=list)
    ci_gh: object = None
    capacity: object = None


def _board(ctx: Context) -> None:
    try:
        ctx.board_config = lane_config.board(lane_config.load(ctx.proj))
        path = ctx.proj.root / ctx.board_config["file"]
        ctx.board_lines = path.read_text(encoding="utf-8").splitlines()
    except FAILS as exc:
        ctx.board_error = _why(exc)


def _why(exc: Exception) -> str:
    return shorten(" ".join(str(exc).split()) or type(exc).__name__, ERROR_CHARS)


def _need_board(ctx: Context) -> None:
    if ctx.board_error:
        raise ValueError(ctx.board_error)


def now_lines(ctx: Context) -> list[str]:
    _need_board(ctx)
    lines = ctx.board_lines
    start = next((i for i, x in enumerate(lines) if x.startswith(NOW_HEADING)), None)
    if start is None:
        raise lane_config.LaneConfigError(f"no {NOW_HEADING} heading in the coordination file")
    out = []
    for text in lines[start + 1:]:
        if text.startswith("#"):
            break
        if text.startswith("- "):
            out.append(shorten(text[2:].strip(), NOW_CHARS))
    return out


def session_lines(ctx: Context) -> list[str]:
    _need_board(ctx)
    out = []
    for numbers in board_rows.table_rows(ctx.board_lines, ctx.board_config["section"]).values():
        for n in numbers:
            cells = board_rows.cells(ctx.board_lines[n - 1])
            out.append(shorten(f"{cells[0]}: {cells[-1]}", SESSION_CHARS))
    return out


def queue_lines(ctx: Context) -> list[str]:
    board = Board(ctx.records / "tasks")
    actions = pr_actions.read(pr_actions.path(board, ctx.proj.name))
    shown = pr_actions.show(actions, ctx.now, None, False, pr_service.STALE_MINUTES)
    if not actions:
        raise ValueError(shown[0])
    kept = shown[1:] if "minutes old" not in shown[0] else shown
    return [shorten(SINCE.sub("", x).replace(" waits on the ", " on "), LINE_CHARS) for x in kept]


def _review_state(ctx: Context, row: dict) -> str:
    posted = review.posted(ctx.proj.github, int(row["number"]), ctx.records / "pr_reviews")
    if not posted:
        return "no review"
    event = EVENTS.get(posted[-1]["review"]["event"], posted[-1]["review"]["event"])
    return f"{event} at head" if posted[-1]["head"] == row["headRefOid"] else f"{event} at {posted[-1]['head'][:8]}"


def holding(ctx: Context, row: dict) -> str:
    """The standing review items that hold at the head as file:line, or why they were not read."""
    try:
        repo = review.repo_at(ctx.proj, row["headRefOid"])
        rep = review.report(ctx.proj.github, int(row["number"]), "open", repo)
    except FAILS as exc:
        return f"items not read ({shorten(' '.join(str(exc).split()), 40)})"
    where = [f"{i.file}:{i.line}" for i in sorted(rep.items, key=lambda i: i.severity != "blocker") if i.state == review.HOLDS]
    stale = sum(i.state == review.STALE for i in rep.items)
    said = f", {stale} stale at head" if stale else ""
    if not where:
        return f"no items hold{said}"
    more = f" +{len(where) - ITEMS_SHOWN}" if len(where) > ITEMS_SHOWN else ""
    return "holds " + ", ".join(where[:ITEMS_SHOWN]) + more + said


def _ci(ctx: Context, row: dict) -> tuple[str, str]:
    """(a word for the line, the first error line or "")."""
    try:
        rep = ci.report(ctx.ci_gh, int(row["number"]))
    except FAILS as exc:
        return "ci not read", shorten(" ".join(str(exc).split()), LINE_CHARS - 6)
    red = next((f for f in rep.flows if f.red_now), None)
    if red is None:
        running = any(f.newest.get("status") != "completed" for f in rep.flows)
        return ("ci running" if running else "ci ok" if rep.flows else "ci none"), ""
    job = red.jobs[0] if red.jobs else None
    first = f"{job.name}: {job.line}" if job else f"{red.name} red, jobs not read"
    return "ci red", shorten(first, LINE_CHARS - 6)


def pull_lines(ctx: Context) -> list[str]:
    if ctx.pulls_error:
        raise ValueError(ctx.pulls_error)
    out = []
    for row in ctx.pulls:
        word, error = _ci(ctx, row)
        try:
            state = _review_state(ctx, row)
        except FAILS as exc:
            state = f"review not read ({shorten(' '.join(str(exc).split()), 40)})"
        items = holding(ctx, row) if state != "no review" and not state.startswith("review not") else ""
        out.append(shorten(f"#{row['number']} {row['headRefOid'][:8]} {state}; {items + '; ' if items else ''}{word}",
                           LINE_CHARS + 30))
        if error:
            out.append(f"  {error}")
    return out


def _run_state(run: dict) -> str:
    return (run.get("conclusion") if run.get("status") == "completed" else run.get("status")) or "?"


def main_lines(ctx: Context) -> list[str]:
    runs = (ctx.ci_gh.json(f"actions/runs?branch={MAIN}&event=push&per_page=30") or {}).get("workflow_runs") or []
    flows = ci.flows(runs)
    if not flows:
        raise ci.CiError(f"no push runs on {MAIN}")
    newest = max(flows, key=lambda f: f.newest.get("created_at") or "").newest
    bad = [f"{f.name} {_run_state(f.newest)} at {_sha(f.newest)}" + _last_done(f, runs)
           for f in flows if _run_state(f.newest) != "success"]
    if not bad:
        return [f"all {len(flows)} workflows success at {_sha(newest)}"]
    return [shorten("; ".join(bad), LINE_CHARS + 30)]


def _sha(run: dict) -> str:
    return (run.get("head_sha") or "")[:8]


def _last_done(flow: ci.Flow, runs: list[dict]) -> str:
    """For a workflow still running, the newest finished run's result."""
    if flow.newest.get("status") == "completed":
        return ""
    done = [r for r in runs if r.get("name") == flow.newest.get("name") and r.get("status") == "completed"]
    last = max(done, key=lambda r: r.get("created_at") or "", default=None)
    return f" (last done: {_run_state(last)} at {_sha(last)})" if last else ""


def listed_open(text: str) -> list[int]:
    """The pull request numbers a coordination text lists as open: not in parentheses, not in a clause that says merged or closed, and not after since, after, from, by, via, of or before."""
    found = set()
    for segment in SEGMENT.split(PARENS.sub("", text)):
        if CLOSED.search(segment):
            continue
        found |= {int(m.group(1)) for m in REF.finditer(segment) if not BEFORE_REF.search(segment[:m.start()])}
    return sorted(found)


def _claimed(ctx: Context) -> list[int]:
    texts = [owner.OPEN_PREFIX.sub("", x.strip()) for x in ctx.board_lines if x.lstrip().startswith("- Open")][:1]
    for numbers in board_rows.table_rows(ctx.board_lines, ctx.board_config["section"]).values():
        texts += [board_rows.cells(ctx.board_lines[n - 1])[-1] for n in numbers]
    return sorted({n for text in texts for n in listed_open(text)})


def drift_lines(ctx: Context) -> list[str]:
    _need_board(ctx)
    if ctx.pulls_error:
        raise ValueError("the open pull requests were not read")
    open_now = {int(r["number"]) for r in ctx.pulls}
    unlisted = [n for n in _claimed(ctx) if n not in open_now]
    gone, unread, unchecked = [], [], len(unlisted[DRIFT_LOOKUPS:])
    for n in unlisted[:DRIFT_LOOKUPS]:
        try:
            state = owner.pull(ctx.proj.github, n, ctx.run, ctx.proj.github_host)["state"].lower()
        except FAILS:
            unread.append(f"#{n}")
            continue
        if state != "open":
            gone.append(f"#{n} {state}")
    out = []
    if gone:
        out.append("listed open, on GitHub " + ", ".join(gone))
    if unread or unchecked:
        out.append("listed open, not looked up: " + ", ".join(unread + ([f"{unchecked} more"] if unchecked else [])))
    if ctx.no_lane:
        out.append("open, no lane: " + ", ".join(f"#{n}" for n in ctx.no_lane))
        out += [x for x in [assign_line(ctx, open_now)] if x]
    return out


def orphan_lines(ctx: Context) -> list[str]:
    pulls = prune.read_pulls(ctx.proj.github, ctx.run, ctx.proj.github_host)
    return round_orphans.read(ctx.proj, ctx.records, ctx.run, ctx.ci_gh, pulls, ctx.now.timestamp())


def _waiting(ctx: Context) -> list[tuple[str, int]]:
    """(waiting since, number) of each lane-less open pull request that needs an author move, oldest first; a conflict with no queue item sorts last."""
    queue = pr_actions.read(pr_actions.path(Board(ctx.records / "tasks"), ctx.proj.name)) or {}
    since = {i["pr"]: i["since"] for i in queue.get("items", []) if i.get("what") == "pull" and i.get("move") == pr_actions.AUTHOR}
    conflict = {int(r["number"]) for r in ctx.pulls if r.get("mergeStateStatus") == CONFLICT}
    return sorted((since.get(n, "~"), n) for n in ctx.no_lane if n in since or n in conflict)


def _idle_lanes(ctx: Context, open_now: set[int]) -> list[str]:
    lanes = []
    for numbers in board_rows.table_rows(ctx.board_lines, ctx.board_config["section"]).values():
        for n in numbers:
            cells = board_rows.cells(ctx.board_lines[n - 1])
            if IDLE.match(cells[-1]) and not open_now & set(map(int, REF.findall(cells[-1]))):
                lanes.append(cells[0])
    return lanes


def assign_line(ctx: Context, open_now: set[int]) -> str:
    """One line suggesting an idle lane for each lane-less pull request waiting on its author; it writes nothing."""
    waiting = _waiting(ctx)
    if not waiting:
        return ""
    lanes = _idle_lanes(ctx, open_now)
    given = [f"#{n} -> {lane} (idle)" for (_, n), lane in zip(waiting, lanes)]
    short = [f"#{n}" for _, n in waiting[len(lanes):]]
    if not given:
        return "assign: none idle"
    return shorten("assign: " + "; ".join(given) + (f"; none idle for {', '.join(short)}" if short else ""), LINE_CHARS + 30)


def _lanes(ctx: Context) -> None:
    for row in ctx.pulls:
        number = int(row["number"])
        try:
            rows, segments = owner.lanes_for(ctx.proj, row.get("headRefName") or "", number)
        except FAILS:
            return
        if not rows and not segments:
            ctx.no_lane.append(number)


def prompt_lines(ctx: Context) -> list[str]:
    entry = json.loads(profile_pin.read_path(projects_path()).read_text(encoding="utf-8"))["projects"][ctx.proj.name]
    block = entry.get("task_tokens")
    if not isinstance(block, dict) or not isinstance(block.get("transcripts"), list):
        return []
    found = prompt_wait.waiting(block["transcripts"], str(block.get("opener") or ""), ctx.now)
    return [shorten(x, LINE_CHARS) for x in found]


def _asked_for(stamp: str, now: datetime) -> str:
    try:
        minutes = int((now - datetime.fromisoformat(stamp)).total_seconds() // 60)
    except (TypeError, ValueError):
        return "asked"
    return f"asked {minutes // 60} h {minutes % 60} min ago" if minutes >= 60 else f"asked {minutes} min ago"


def question_lines(ctx: Context) -> list[str]:
    """Each dispatch job of the project waiting on a person's answer: the item, how long it has waited, its question and the
    answer command; none when the project has no dispatcher. Never cut for the budget."""
    try:
        cfg = dispatch_config.load(ctx.proj.name)
    except dispatch_config.DispatchError:
        return []
    asked = [r for r in dispatch_state.latest_per_item(dispatch_state.read_all(cfg.state_dir))
             if r["state"] == "question" and not r.get("queued")]
    return [f"{r['item']} {_asked_for(r.get('asked') or '', ctx.now)}: {shorten(' '.join(str(r.get('question') or '').split()), QUESTION_CHARS)}; "
            f'answer: python -m tasks dispatch answer {r["item"]} --text "<answer>" --project {cfg.project}'
            for r in sorted(asked, key=lambda r: r.get("asked") or "")]


def pace_lines(ctx: Context) -> list[str]:
    """The usage pace of the project's weekly window (tasks/dispatch_pace.py); none when the project has no dispatcher, or
    when dispatch.pace is off and no current reading is kept to measure."""
    try:
        cfg = dispatch_config.load(ctx.proj.name)
    except dispatch_config.DispatchError:
        return []
    pace = dispatch_pace.now_pace(cfg, ctx.now)
    if not pace.known and not cfg.pace.on:
        return []
    return [shorten(dispatch_pace.brief(cfg, ctx.now, pace), LINE_CHARS)]


def capacity_lines(ctx: Context) -> list[str]:
    """The one capacity line, or nothing when the caller gave no readers."""
    return capacity.lines(ctx.capacity) if ctx.capacity is not None else []


def _part(name: str, reader, ctx: Context) -> Section:
    try:
        lines = reader(ctx)
    except FAILS as exc:
        return Section(name, error=_why(exc))
    return Section(name, list(lines), full=list(lines))


def size(sections: list[Section], head: str) -> int:
    return sum(len(x.encode("utf-8")) + 1 for x in [head] + [y for s in sections for y in s.render()])


def trim(digest: Digest, budget: int = BUDGET) -> None:
    """Pops body lines, the least needed section first, to the budget; the lines it cut are counted."""
    by_name = {s.name: s for s in digest.sections}
    head = digest.lines()[0]
    for floor in (1, 0):
        for name in CUT_ORDER:
            section = by_name.get(name)
            while size(digest.sections, head) > budget and section is not None and len(section.lines) > floor:
                section.lines.pop()
                section.cut += 1


def build(proj, records: Path, run=None, now: datetime | None = None, board: bool = False,
          readers: capacity.Readers | None = None) -> Digest:
    """Every part read in turn; a part that fails says so and the rest still read. With `readers`, the capacity line comes first."""
    ctx = Context(proj, records, run or subprocess.run, now or datetime.now().astimezone())
    ctx.capacity = readers
    ctx.ci_gh = ci.Gh(proj.github, run, proj.github_host)
    _board(ctx)
    try:
        ctx.pulls = prs.Gh(proj.github, run, proj.github_host).open_pulls()
    except FAILS as exc:
        ctx.pulls_error = _why(exc)
    if ctx.board_lines and ctx.pulls:
        _lanes(ctx)
    parts = (("questions", question_lines), ("prompts", prompt_lines), ("capacity", capacity_lines), ("pace", pace_lines),
             ("now", now_lines), ("sessions", session_lines), ("queue", queue_lines), ("prs", pull_lines), ("main", main_lines),
             ("orphans", orphan_lines), ("drift", drift_lines))
    sections = [_part(name, reader, ctx) for name, reader in parts
                if (board or name not in BOARD_PARTS) and (readers is not None or name != "capacity")]
    by_name = {s.name: s for s in sections}
    for name, shown in ((n, k) for n, k in (("now", NOW_LINES), ("sessions", SESSION_LINES)) if n in by_name):
        by_name[name].lines = by_name[name].lines[:shown]
        by_name[name].cut = len(by_name[name].full) - len(by_name[name].lines)
    digest = Digest(proj.name, ctx.now, sections)
    trim(digest)
    return digest


def as_json(digest: Digest) -> dict:
    return {"project": digest.project, "when": digest.when.isoformat(),
            "sections": [{"name": s.name, "error": s.error, "lines": s.full} for s in digest.sections],
            "bytes": size(digest.sections, digest.lines()[0])}
