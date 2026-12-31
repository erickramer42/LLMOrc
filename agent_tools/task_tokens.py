"""Per-task tokens from lane session transcripts: a start message to the lane's last report to the coordinator, read with no model."""

import glob
import json
import os
import re
import statistics
import subprocess
import sys
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path

from agent_tools import VERSION, review
from tasks import github_host, profile_pin
from tasks.projects import ProjectError, load_project, projects_path

CACHE_READ_WEIGHT = 0.1
CACHE_WRITE_WEIGHT = 1.25
WRAPPER = re.compile(r"^[^\n<]*\n<cross-session-message[^>]*>\s*")
PUSH = re.compile(r"\bgit\b[^|;&\n]*?\bpush\b([^|;&\n]*)")
NEW_BRANCH = re.compile(r"(?:\bworktree\s+add\b[^|;&\n]*?\s-b|\b(?:checkout|switch)\s+-[bBc])\s+(\S+)")
RUN_LIMIT = 100


class TaskTokensError(Exception):
    """The config or an input cannot be used; the message names the fix."""


@dataclass
class Turn:
    ts: str
    model: str
    effort: str
    input: int
    cache_write: int
    cache_read: int
    output: int

    @property
    def base(self) -> int:
        return self.input + self.cache_write + self.cache_read


@dataclass
class Task:
    lane: str
    session: str
    start: str
    turns: list = field(default_factory=list)
    report_turn: int = -1
    report_ts: str = ""
    commands: list = field(default_factory=list)
    first_in_session: bool = False

    @property
    def counted(self) -> bool:
        return self.report_turn >= 0

    @property
    def span(self) -> list:
        return self.turns[:self.report_turn + 1] if self.counted else self.turns

    @property
    def end(self) -> str:
        return self.report_ts if self.counted else (self.turns[-1].ts if self.turns else self.start)


@dataclass
class Session:
    id: str
    agent: str
    start: str
    base: int | None
    tasks: list


def load_config(args) -> tuple[dict, str, str | None]:
    """(the task_tokens object, a label, the github repository): --config's file, else the project's block."""
    if args.config:
        try:
            return json.loads(Path(args.config).read_text(encoding="utf-8")), Path(args.config).name, args.repo
        except (OSError, ValueError) as exc:
            raise TaskTokensError(f"cannot read the config {args.config}: {exc}") from None
    try:
        proj = load_project(args.project) if args.project else review.project(None)
        entry = json.loads(profile_pin.read_path(projects_path()).read_text(encoding="utf-8"))["projects"][proj.name]
    except (OSError, ValueError, KeyError, review.ReviewError, ProjectError) as exc:
        raise TaskTokensError(f"cannot read the project's entry in projects.json: {exc}") from None
    block = entry.get("task_tokens")
    if not isinstance(block, dict):
        raise TaskTokensError(f"{proj.name} needs a task_tokens block in projects.json or --config FILE: "
                              '{"transcripts": ["<session folder>"], "opener": "^You are (lane\\\\d+)", '
                              '"coordinator": "lead"}')
    return block, proj.name, args.repo or entry.get("github")


def _host_of(args) -> str:
    """The github_host of the project the run reads (--project, else the working folder's); the default host for --config alone."""
    if args.config:
        return github_host.DEFAULT_HOST
    try:
        return (load_project(args.project) if args.project else review.project(None)).github_host
    except (review.ReviewError, ProjectError, OSError):
        return github_host.DEFAULT_HOST


def check_config(cfg) -> re.Pattern:
    if not isinstance(cfg, dict):
        raise TaskTokensError("the config is an object with transcripts, opener and coordinator")
    folders = cfg.get("transcripts")
    if not isinstance(folders, list) or not folders or not all(isinstance(f, str) and f.strip() for f in folders):
        raise TaskTokensError('"transcripts" is a list of folders or globs holding the sessions\' .jsonl files')
    if not isinstance(cfg.get("coordinator"), str) or not cfg["coordinator"].strip():
        raise TaskTokensError('"coordinator" is the name a lane reports to, as SendMessage "to" shows it')
    try:
        opener = re.compile(str(cfg.get("opener", "")))
    except re.error as exc:
        raise TaskTokensError(f'"opener" is not a regular expression: {exc}') from None
    if opener.groups != 1:
        raise TaskTokensError('"opener" is a regular expression with one group, the lane name: '
                              '"^You are (lane\\\\d+)\\\\b"')
    return opener


def transcript_files(cfg: dict, since_ts: float | None) -> list[Path]:
    found = []
    for raw in cfg["transcripts"]:
        pattern = os.path.expandvars(os.path.expanduser(raw))
        pattern = os.path.join(pattern, "*.jsonl") if os.path.isdir(pattern) else pattern
        found += [Path(p) for p in glob.glob(pattern)]
    keep = [p for p in found if since_ts is None or p.stat().st_mtime >= since_ts]
    return sorted(set(keep), key=lambda p: (p.stat().st_mtime, p.name))


def _text(row: dict) -> str:
    origin = row.get("origin")
    if isinstance(origin, dict) and isinstance(origin.get("body"), str):
        return origin["body"]
    content = row.get("message", {}).get("content")
    if isinstance(content, list):
        content = "\n".join(b.get("text", "") for b in content if isinstance(b, dict) and b.get("type") == "text")
    return WRAPPER.sub("", content) if isinstance(content, str) else ""


def _turn(row: dict) -> Turn:
    msg = row["message"]
    use = msg.get("usage") or {}
    return Turn(row.get("timestamp", ""), str(msg.get("model", "")), str(row.get("effort") or ""),
                int(use.get("input_tokens") or 0), int(use.get("cache_creation_input_tokens") or 0),
                int(use.get("cache_read_input_tokens") or 0), int(use.get("output_tokens") or 0))


def read_session(path: Path, opener: re.Pattern, coordinator: str) -> Session:
    """One transcript's tasks: an assistant turn is one API message however many rows repeat it; a report goes to the
    coordinator by name or by the address its messages came from."""
    session = Session(path.stem, "", "", None, [])
    state = {"task": None, "turns": {}, "commands": {}, "reply": {coordinator}}
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if not isinstance(row, dict) or row.get("isSidechain"):
            continue
        session.start = session.start or row.get("timestamp", "")
        kind = row.get("type")
        if kind in ("agent-name", "custom-title") and not session.agent:
            session.agent = str(row.get("agentName") or row.get("customTitle") or "")
        elif kind == "user":
            _user(row, opener, session, state)
        elif kind == "assistant" and isinstance(row.get("message"), dict):
            _assistant(row, session, state)
    return session


def _user(row: dict, opener: re.Pattern, session: Session, state: dict) -> None:
    origin = row.get("origin")
    if isinstance(origin, dict) and origin.get("name") in state["reply"] and isinstance(origin.get("from"), str):
        state["reply"].add(origin["from"])
    found = opener.match(_text(row).lstrip())
    if found:
        state["task"] = Task(found.group(1), session.id, row.get("timestamp", ""), first_in_session=not session.tasks)
        session.tasks.append(state["task"])
    content = row.get("message", {}).get("content")
    for block in content if isinstance(content, list) else []:
        entry = state["commands"].get(str(block.get("tool_use_id"))) if isinstance(block, dict) else None
        if entry is not None and block.get("type") == "tool_result":
            body = block.get("content")
            text = body if isinstance(body, str) else json.dumps(body)
            entry["failed"] = bool(block.get("is_error")) or "[rejected]" in text or "failed to push" in text


def _assistant(row: dict, session: Session, state: dict) -> None:
    msg, task = row["message"], state["task"]
    turn = _turn(row)
    key = str(msg.get("id") or row.get("uuid"))
    if key not in state["turns"]:
        if session.base is None:
            session.base = turn.base
        state["turns"][key] = (task, len(task.turns) if task else -1)
        if task is not None:
            task.turns.append(turn)
    else:
        owner, index = state["turns"][key]
        if owner is not None and turn.output >= owner.turns[index].output:
            owner.turns[index] = turn
    owner, index = state["turns"][key]
    for block in msg.get("content") or []:
        if owner is not None and isinstance(block, dict) and block.get("type") == "tool_use":
            _tool(block, row, owner, index, state)


def _tool(block: dict, row: dict, task: Task, index: int, state: dict) -> None:
    args = block.get("input") or {}
    if block.get("name") == "SendMessage" and args.get("to") in state["reply"]:
        task.report_turn, task.report_ts = index, row.get("timestamp", "")
    elif block.get("name") == "Bash" and isinstance(args.get("command"), str):
        entry = {"command": args["command"], "failed": False, "turn": index}
        task.commands.append(entry)
        state["commands"][str(block.get("id"))] = entry


def pushes(task: Task) -> tuple[int, list[str]]:
    """(the successful git pushes in the task's span, the branches they or a branch creation name)."""
    count, branches = 0, []
    for entry in task.commands:
        if task.counted and entry["turn"] > task.report_turn:
            continue
        command = entry["command"]
        branches += [b for b in NEW_BRANCH.findall(command) if b not in branches]
        for tail in PUSH.findall(command):
            words = [w for w in tail.split() if not w.startswith("-")]
            if entry["failed"] or "--dry-run" in tail or "-n" in tail.split():
                continue
            count += 1
            if len(words) >= 2:
                ref = words[-1].split(":")[-1].removeprefix("refs/heads/")
                if ref != "HEAD" and ref not in branches:
                    branches.append(ref)
    return count, branches


def gh_runs(repo: str, branch: str, host: str = github_host.DEFAULT_HOST) -> list[dict]:
    """The branch's CI runs as {conclusion, createdAt}, newest first, through gh."""
    try:
        done = subprocess.run(["gh", "run", "list", "--repo", repo, "--branch", branch, "--limit", str(RUN_LIMIT),
                               "--json", "conclusion,createdAt"], capture_output=True, text=True, timeout=60,
                              **github_host.gh_kwargs(host))
        return json.loads(done.stdout) if done.returncode == 0 else []
    except (OSError, ValueError, subprocess.SubprocessError):
        return []


def quality(task: Task, repo: str | None, runs=gh_runs, host: str = github_host.DEFAULT_HOST) -> dict:
    count, branches = pushes(task)
    red = None
    if repo and branches:
        start = _parse(task.start)
        extra = () if host == github_host.DEFAULT_HOST else (host,)
        red = sum(1 for b in branches for r in runs(repo, b, *extra)
                  if r.get("conclusion") == "failure" and _parse(r.get("createdAt", "")) >= start)
    return {"pushes": count, "branches": branches, "red_runs": red}


def _parse(ts: str) -> datetime:
    return datetime.fromisoformat(ts.replace("Z", "+00:00"))


def parse_local(raw: str) -> datetime:
    for fmt in ("%Y-%m-%d %H:%M", "%Y-%m-%d"):
        try:
            return datetime.strptime(raw, fmt).astimezone()
        except ValueError:
            continue
    raise TaskTokensError(f"{raw!r} is a local time: YYYY-MM-DD or 'YYYY-MM-DD HH:MM'")


def sums(task: Task) -> dict:
    span = task.span
    inp, cw = sum(t.input for t in span), sum(t.cache_write for t in span)
    cr, out = sum(t.cache_read for t in span), sum(t.output for t in span)
    models = sorted({t.model for t in span if t.model})
    efforts = sorted({t.effort for t in span if t.effort})
    wall = round((_parse(task.end) - _parse(task.start)).total_seconds()) if task.turns else 0
    return {"input": inp, "cache_write": cw, "cache_read": cr, "output": out, "tokens": inp + cw + cr + out,
            "weighted": round(inp + cw * CACHE_WRITE_WEIGHT + cr * CACHE_READ_WEIGHT + out),
            "base": span[0].base if task.first_in_session and span else None, "turns": len(span),
            "model": "+".join(models), "effort": "+".join(efforts), "wall_s": wall}


def row_of(task: Task, repo: str | None, with_quality: bool, host: str = github_host.DEFAULT_HOST) -> dict:
    out = {"lane": task.lane, "session": task.session, "start": task.start, "end": task.end,
           "counted": task.counted, **sums(task)}
    if with_quality:
        out.update(quality(task, repo, host=host))
    return out


def select(sessions: list[Session], args, now: datetime) -> list[tuple[Session, Task]]:
    """Tasks in start order after --since/--days, --ended-since and before --until, for --lane, the first --first."""
    since = parse_local(args.since) if args.since else (now - timedelta(days=args.days) if args.days else None)
    ended = parse_local(args.ended_since) if args.ended_since else None
    until = parse_local(args.until) if args.until else None
    chosen = []
    for session in sessions:
        for task in session.tasks:
            if args.lane and task.lane != args.lane:
                continue
            if (since and _parse(task.start) < since) or (until and _parse(task.start) > until):
                continue
            if ended and (not task.counted or _parse(task.end) < ended):
                continue
            chosen.append((session, task))
    chosen.sort(key=lambda pair: pair[1].start)
    if args.first:
        kept, seen = [], 0
        for pair in chosen:
            if seen >= args.first:
                break
            seen += pair[1].counted
            kept.append(pair)
        chosen = kept
    return chosen


def _median(values: list) -> int | None:
    values = [v for v in values if v is not None]
    return round(statistics.median(values)) if values else None


def summarize(rows: list[dict], bases: dict[str, list[int]], with_quality: bool) -> dict:
    counted = [r for r in rows if r["counted"]]
    out = {"counted": len(counted), "cut": len(rows) - len(counted),
           "median": {k: _median([r[k] for r in counted]) for k in
                      ("tokens", "weighted", "input", "cache_write", "cache_read", "output", "wall_s", "turns")},
           "base_median": {role: _median(values) for role, values in bases.items()},
           "base_sessions": {role: len(values) for role, values in bases.items()}}
    if with_quality and counted:
        out["mean_pushes"] = round(sum(r["pushes"] for r in counted) / len(counted), 2)
        red = [r["red_runs"] for r in counted if r["red_runs"] is not None]
        out["mean_red_runs"] = round(sum(red) / len(red), 2) if red else None
    return out


def warn_turns(args, cfg: dict) -> int | None:
    """The turn count a task is counted past: --warn-turns, else the project's first coordination.context_warn, else the config's own "context_warn" list's first; None when there is none."""
    if args.warn_turns:
        return args.warn_turns
    found = cfg.get("context_warn")
    if not args.config and not isinstance(found, list):
        try:
            rule = load_project(args.project).coordination if args.project else review.project(None).coordination
            found = list(rule.context_warn) if rule else None
        except (ProjectError, review.ReviewError, OSError):
            found = None
    return found[0] if isinstance(found, list) and found and isinstance(found[0], int) else None


def past_threshold(rows: list[dict], threshold: int | None) -> dict | None:
    """The counted and cut tasks that ran more than `threshold` turns: how many, their median cache read and the biggest; None with no threshold."""
    if not threshold:
        return None
    over = [r for r in rows if r["turns"] > threshold]
    return {"turns": threshold, "tasks": len(over), "of": len(rows), "median_cache_read": _median([r["cache_read"] for r in over]),
            "max_cache_read": max((r["cache_read"] for r in over), default=None)}


def base_by_role(sessions: list[Session], chosen: list[tuple[Session, Task]], args, coordinator: str, now: datetime) -> dict:
    """Base tokens per role over the sessions that started in the window: lane sessions hold a chosen first task."""
    since = parse_local(args.since) if args.since else (now - timedelta(days=args.days) if args.days else None)
    lane_ids = {s.id for s, t in chosen if t.first_in_session}
    bases: dict[str, list[int]] = {"lane": [], "coordinator": []}
    for session in sessions:
        if session.base is None or (since and session.start and _parse(session.start) < since):
            continue
        if session.id in lane_ids:
            bases["lane"].append(session.base)
        elif session.agent == coordinator and not session.tasks and not args.lane:
            bases["coordinator"].append(session.base)
    return bases


def _local(ts: str) -> str:
    return _parse(ts).astimezone().strftime("%m-%d %H:%M") if ts else "-"


def describe(label: str, rows: list[dict], summary: dict, with_quality: bool) -> list[str]:
    head = (f"{'lane':<9} {'start':<11} {'':<5} {'model':<18} {'eff':<6} {'base':>7} {'input':>7} {'c-write':>9} "
            f"{'c-read':>11} {'output':>8} {'tokens':>11} {'weighted':>10} {'wall':>7}")
    head += f" {'push':>4} {'red':>4}" if with_quality else ""
    out = [f"tokens per task, {label}: tokens = input + cache write + cache read + output; weighted = cache read x "
           f"{CACHE_READ_WEIGHT}, cache write x {CACHE_WRITE_WEIGHT}; a cut task ended with no report and is not counted", head]
    for r in rows:
        line = (f"{r['lane']:<9} {_local(r['start']):<11} {'' if r['counted'] else 'cut':<5} {r['model'][:18]:<18} "
                f"{r['effort']:<6} {r['base'] if r['base'] is not None else '-':>7} {r['input']:>7,} {r['cache_write']:>9,} "
                f"{r['cache_read']:>11,} {r['output']:>8,} {r['tokens']:>11,} {r['weighted']:>10,} {r['wall_s'] // 60:>5}m")
        if with_quality:
            line += f" {r['pushes']:>4} {'-' if r['red_runs'] is None else r['red_runs']:>4}"
        out.append(line)
    med = summary["median"]
    out.append(f"{summary['counted']} counted, {summary['cut']} cut")
    if summary["counted"]:
        out.append("median per counted task: " + ", ".join(
            f"{k} {v:,}" for k, v in med.items() if v is not None and k != "wall_s") + f", wall {(med['wall_s'] or 0) // 60} min")
    for role, value in summary["base_median"].items():
        out.append(f"median base tokens, {role}: {'none' if value is None else format(value, ',')} over "
                   f"{summary['base_sessions'][role]} sessions")
    past = summary.get("past")
    if past:
        out.append(f"past {past['turns']} turns: {past['tasks']} of {past['of']} tasks"
                   + (f", median cache read {past['median_cache_read']:,}, most {past['max_cache_read']:,}" if past["tasks"] else ""))
    if "mean_pushes" in summary:
        out.append(f"mean pushes per task {summary['mean_pushes']}, mean red runs per task {summary['mean_red_runs']}")
    return out


def main(args) -> int:
    try:
        cfg, label, repo = load_config(args)
        opener = check_config(cfg)
        now = datetime.now().astimezone()
        floor = parse_local(args.since) if args.since else (now - timedelta(days=args.days) if args.days else None)
        files = transcript_files(cfg, floor.timestamp() - 86400 if floor else None)
        sessions = [read_session(p, opener, cfg["coordinator"]) for p in files]
        chosen = select(sessions, args, now)
    except (TaskTokensError, OSError) as exc:
        print(f"cannot read the tasks: {exc}", file=sys.stderr)
        return 2
    host = _host_of(args)
    rows = [row_of(task, repo, args.quality, host) for _, task in chosen]
    bases = base_by_role(sessions, chosen, args, cfg["coordinator"], now)
    summary = summarize(rows, bases, args.quality)
    summary["past"] = past_threshold(rows, warn_turns(args, cfg))
    if args.json:
        print(json.dumps({"version": VERSION, "source": label, "tasks": rows, "summary": summary}, indent=1))
    else:
        print("\n".join(describe(label, rows, summary, args.quality)))
    return 0
