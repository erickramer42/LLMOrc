"""What a project still needs its outside coordinator for, counted with no model: the messages the project's coordinator session sent it and the commands its sessions ran on the project's pull requests, each kind with the self-serve command that answers it, or none; a message no kind matches is unsorted and left out of the total (ADR-0195)."""

import glob
import json
import os
import re
import sys
from collections import Counter
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Dict, List, Optional, Tuple

from agent_tools import outcome_read, review, task_tokens
from agent_tools.outcome_read import Unread
from plugin.hooks import self_serve
from tasks import profile_pin
from tasks.projects import projects_path

DAYS = 14.0
NONE = "none"
OTHER = "anything else"
SETTINGS_ASK = re.compile(
    r"\b(?:max_jobs|max_open|per_area|quiet_hours|batch_max|fix_rounds|fix_stale|fold_areas|usage_hold|min_free_gb|order_bound|"
    r"pre_read|safety_read)\b|\bdispatch\.(?:budgets|max_\w+)\b|\bdispatch (?:settings?|block|config)\b|"
    r"\b(?:build slots?|test lines?|test places?) (?:count|floor)|\b(?:idle floor|min_idle_pct)\b|\bturn\.(?:slots|queues)\b", re.I)

MESSAGES = (
    ("an owner decision on a review item", re.compile(r"owner[- ](?:decision|decided)|\bpr-decide\b", re.I), "tasks pr-decide"),
    ("an approval carried across a merge", re.compile(r"re-?approv|\bcarr(?:y|ied)\b[^.\n]{0,30}approv|approv\w*[^.\n]{0,30}\b(?:merge of main|rebase)", re.I),
     "tasks pr-reapprove"),
    ("a change of the dispatch settings", SETTINGS_ASK, "tasks dispatch set"),
    ("a change or a feature asked for", re.compile(r"(?<!pull )(?<!pull-)\brequests?\b|\bfeature\b|\bnew command\b|\bplease add\b", re.I), NONE),
    ("an extra round, resume or drop of a job", re.compile(r"extra[- ]round|\bresume\b|\bdrop\b|\bblocked job\b|\bdispatch(?:er)? (?:job|status)", re.I),
     "tasks dispatch"),
    ("a review or re-read of a pull request", self_serve.ASK, "tasks pr-actions"),
    ("where a pull request or a job stands", re.compile(r"\bstatus\b|\bstuck\b|\borphan|who owns|\bwaiting\b|\bwhose move", re.I), "tasks pr-actions"),
    ("a merge or a land", re.compile(r"\b(?:merge|arm|auto-merge|land)\b", re.I), NONE),
)

COMMANDS = (
    ("an owner decision on a review item", re.compile(r"\bpr-decide\b"), "tasks pr-decide"),
    ("an approval carried across a merge", re.compile(r"\bpr-reapprove\b"), "tasks pr-reapprove"),
    ("a hold cleared by hand", re.compile(r"\bpr-hold-clear\b|\bpr-hand-check"), "tasks pr-hold-clear"),
    ("a dispatcher job (status, drop, resume, fix)", re.compile(r"\btasks\s+dispatch\s+(?:status|drop|resume|fix)\b"), "tasks dispatch"),
    ("a review's open items", re.compile(r"\bagent_tools\s+(?:review|brief)\b"), "agent_tools review"),
    ("where a pull request stands", re.compile(r"\bpr-actions\b|\bagent_tools\s+round\b|\bgh\s+pr\s+(?:view|checks|diff|list|status)\b"
                                                r"|\bgh\s+api\s+(?!.*(?:-X|--method)\s*(?:POST|PATCH|PUT|DELETE))\S*pulls?/\d+|mcp_records/pr_watch/"),
     "tasks pr-actions"),
    ("a merge or an auto-merge armed", re.compile(r"\bgh\s+pr\s+merge\b"), NONE),
    ("a review, comment, label or state set by hand", re.compile(r"\bgh\s+pr\s+(?:review|comment|edit|ready|close|reopen)\b"
                                                                  r"|\bgh\s+api\b[^\n]*(?:-X|--method)\s*(?:POST|PATCH|PUT|DELETE)"), NONE),
    (OTHER, re.compile(r"\bgh\s+(?:pr|api)\b"), NONE),
)

SOURCES = (("messages", MESSAGES), ("commands", COMMANDS))


def kind_of(text: str, table: tuple) -> Optional[Tuple[str, str]]:
    """(kind, self-serve command) of the first kind in the table the text matches, else None."""
    for kind, pattern, command in table:
        if pattern.search(text):
            return kind, command
    return None


def markers(proj) -> re.Pattern:
    """The ways a command names the project: --project NAME, its GitHub repository, or its checkout's folder as a path
    component (a branch or a worktree folder that merely holds the name is not the project)."""
    end = r"(?![\w.-])"
    names = [rf"--project[ =]{re.escape(proj.name)}{end}", rf"(?<=[\\/]){re.escape(Path(proj.root).name)}(?=[\\/\s\"']|$)"]
    if proj.github:
        names.append(rf"(?<![\w.-]){re.escape(proj.github)}{end}")
    return re.compile("|".join(names), re.I)


def _plain(name: object) -> str:
    return str(name).replace("-", "").lower()


def peer_names(to: str) -> set:
    """The names a message to the outside coordinator goes under: its own and its name with the number left off."""
    plain = _plain(to)
    return {plain, plain.rstrip("0123456789")} - {""}


def _projects() -> dict:
    try:
        return json.loads(profile_pin.read_path(projects_path()).read_text(encoding="utf-8"))["projects"]
    except (OSError, ValueError, KeyError) as exc:
        raise Unread(f"cannot read the projects file: {exc}") from None


def configured(block: object, floor: datetime, what: str) -> List[Path]:
    """The transcripts a task_tokens block names that changed since the floor; a block task_tokens refuses is Unread."""
    if not isinstance(block, dict):
        raise Unread(f"no task_tokens.transcripts for {what}: pass the folder")
    try:
        task_tokens.check_config(block)
    except task_tokens.TaskTokensError as exc:
        raise Unread(f"the task_tokens block for {what} cannot be read: {exc}") from None
    files = task_tokens.transcript_files(block, floor.timestamp())
    if not files:
        raise Unread(f"no transcript of {what} changed since {floor:%Y-%m-%d}")
    return files


def explicit(folders: List[str], floor: datetime) -> List[Path]:
    found = []
    for raw in folders:
        pattern = os.path.expandvars(os.path.expanduser(raw))
        found += [Path(p) for p in glob.glob(os.path.join(pattern, "*.jsonl") if os.path.isdir(pattern) else pattern)]
    files = sorted({p for p in found if p.stat().st_mtime >= floor.timestamp()})
    if not files:
        raise Unread(f"no transcript in {', '.join(folders)} changed since {floor:%Y-%m-%d}")
    return files


def rows(path: Path, needle: str):
    """The JSON rows of a transcript whose line holds the needle; a line that is not a row is skipped."""
    with path.open(encoding="utf-8", errors="replace") as log:
        for line in log:
            if needle in line:
                try:
                    row = json.loads(line)
                except ValueError:
                    continue
                if isinstance(row, dict):
                    yield row


def tool_calls(path: Path, name: str, since: datetime, until: datetime, sidechain: bool, seen: set):
    """The input of each call of one tool in the window, once however many rows or resumed transcripts repeat it (`seen`
    holds the call ids already taken); a nested run's calls only when sidechain."""
    for row in rows(path, f'"{name}"'):
        when = outcome_read.stamp(row.get("timestamp"))
        if row.get("type") != "assistant" or not when or not since <= when < until or (row.get("isSidechain") and not sidechain):
            continue
        content = (row.get("message") or {}).get("content")
        for block in content if isinstance(content, list) else []:
            if isinstance(block, dict) and block.get("type") == "tool_use" and block.get("name") == name:
                if block.get("id") is None or block["id"] not in seen:
                    seen.add(block.get("id"))
                    yield block.get("input") or {}


def is_lane(path: Path, opener: re.Pattern) -> bool:
    """Whether the transcript is a lane's: a message in it opens with the project's lane opener."""
    return any(row.get("type") == "user" and not row.get("isSidechain") and opener.match(task_tokens._text(row).lstrip())
               for row in rows(path, '"user"'))


def addresses(path: Path, names: set) -> set:
    """The addresses the outside coordinator's messages came from in the transcript: a reply to one reaches it too."""
    found = set()
    for row in rows(path, '"user"'):
        origin = row.get("origin")
        if row.get("type") == "user" and isinstance(origin, dict) and _plain(origin.get("name")) in names and isinstance(origin.get("from"), str):
            found.add(_plain(origin["from"]))
    return found


def sent_messages(files: List[Path], opener: re.Pattern, to: str, since: datetime, until: datetime) -> List[str]:
    """The text of each message a coordinator session (a lane's transcript is skipped) sent to the outside coordinator, by
    its name or an address its messages came from."""
    found, seen = [], set()
    for path in files:
        if is_lane(path, opener):
            continue
        names = peer_names(to) | addresses(path, peer_names(to))
        for args in tool_calls(path, "SendMessage", since, until, False, seen):
            if _plain(args.get("to", "")) in names:
                message = args.get("message")
                found.append(message if isinstance(message, str) else json.dumps(message))
    return found


def run_commands(files: List[Path], named: re.Pattern, since: datetime, until: datetime) -> List[str]:
    """Each Bash command, a nested run's too, that names the project."""
    seen: set = set()
    return [command for path in files for args in tool_calls(path, "Bash", since, until, True, seen)
            for command in [str(args.get("command", ""))] if named.search(command)]


def tally(texts: List[str], table: tuple) -> Tuple[Dict[str, dict], int]:
    """({kind: {"n", "command"}} in the table's order, how many texts no kind matches); those are not counted as asks."""
    counts: Counter = Counter()
    for text in texts:
        hit = kind_of(text, table)
        counts[hit[0] if hit else None] += 1
    return {kind: {"n": counts[kind], "command": command} for kind, _, command in table if counts[kind]}, counts[None]


def unread(why: str) -> dict:
    return {"ok": False, "why": why}


def totals(part: dict) -> dict:
    """The asks over the sources that were read: how many, with a self-serve command, and with none."""
    got = [part[name] for name, _ in SOURCES if part[name]["ok"]]
    if not got:
        return {"total": None, "with_self_serve": None, "without": None}
    kinds = [v for source in got for v in source["kinds"].values()]
    without = sum(v["n"] for v in kinds if v["command"] == NONE)
    total = sum(v["n"] for v in kinds)
    return {"total": total, "with_self_serve": total - without, "without": without}


def read(proj, since: datetime, until: datetime, from_folders: Optional[List[str]] = None,
         peer_folders: Optional[List[str]] = None) -> dict:
    """The asks of the project's outside coordinator in the window: messages and commands, each read or unread with its reason.
    Raises Unread when the project names no coordinator to count."""
    rule = proj.coordination
    if rule is None or not rule.ask_first_to:
        raise Unread(f"{proj.name} has no coordination.ask_first, so it names no coordinator to count the asks of")
    to, floor = rule.ask_first_to, since - timedelta(days=1)
    part: dict = {"to": to, "since": since.isoformat(timespec="minutes"), "until": until.isoformat(timespec="minutes")}
    try:
        block, _, _ = task_tokens.load_config(SimpleNamespace(config=None, project=proj.name, repo=None))
        opener = task_tokens.check_config(block)
        part["coordinator"] = block["coordinator"]
        files = explicit(from_folders, floor) if from_folders else configured(block, floor, f"{proj.name}'s coordinator")
        kinds, unsorted = tally(sent_messages(files, opener, to, since, until), MESSAGES)
        part["messages"] = {"ok": True, "kinds": kinds, "unsorted": unsorted}
    except (Unread, task_tokens.TaskTokensError, OSError) as exc:
        part["messages"] = unread(str(exc))
    try:
        if peer_folders:
            files = explicit(peer_folders, floor)
        else:
            owner = [e["task_tokens"] for e in _projects().values()
                     if isinstance(e, dict) and isinstance(e.get("task_tokens"), dict) and e["task_tokens"].get("coordinator") == to]
            files = configured(owner[0] if owner else None, floor, f"{to}'s sessions")
        part["commands"] = {"ok": True, "kinds": tally(run_commands(files, markers(proj), since, until), COMMANDS)[0]}
    except (Unread, OSError) as exc:
        part["commands"] = unread(str(exc))
    part["ok"] = part["messages"]["ok"] or part["commands"]["ok"]
    part["totals"] = totals(part)
    return part


def count(part: dict, name: str) -> Optional[int]:
    return sum(v["n"] for v in part[name]["kinds"].values()) if part[name]["ok"] else None


def summary_line(part: dict) -> str:
    """One line with the total, for the outcome report."""
    heading = f"Asks of {part['to']}, {part['since'][:10]} to {part['until'][:10]}"
    if not part["ok"]:
        return f"{heading}: cannot read: messages: {part['messages']['why']}; commands: {part['commands']['why']}"
    shown = [f"{name} {count(part, name)}" if part[name]["ok"] else f"{name} unread ({part[name]['why']})" for name, _ in SOURCES]
    total = part["totals"]
    unsorted = f"; {part['messages'].get('unsorted', 0)} messages unsorted, not in the total" if part["messages"]["ok"] else ""
    return (f"{heading}: total {total['total']} ({', '.join(shown)}), {total['with_self_serve']} with a self-serve command, "
            f"{total['without']} with none{unsorted}; `agent_tools asks-count` lists the kinds")


def describe(part: dict, project: str) -> List[str]:
    out = [f"Asks of {part['to']} from {part['since'][:16]} to {part['until'][:16]}, counted with no model"]
    titles = {"messages": f"Messages from {part.get('coordinator', 'the coordinator')} to {part['to']}",
              "commands": f"Commands {part['to']}'s sessions ran on {project} pull requests"}
    for name, _ in SOURCES:
        if not part[name]["ok"]:
            out.append(f"{titles[name]}: cannot read: {part[name]['why']}")
            continue
        out.append(f"{titles[name]}: {count(part, name)}")
        width = max([len(k) for k in part[name]["kinds"]] or [0])
        out += [f"  {v['n']:>4}  {kind:<{width}}  self-serve: {v['command']}" for kind, v in part[name]["kinds"].items()]
        if "unsorted" in part[name]:
            out.append(f"  {part[name]['unsorted']:>4}  unsorted: matched no kind, not in the total")
    total = part["totals"]
    out.append("Total: cannot count, no source was read" if total["total"] is None else
               f"Total: {total['total']} asks, {total['with_self_serve']} with a self-serve command, {total['without']} with none")
    return out


def main(args, now: Optional[datetime] = None) -> int:
    now = now or datetime.now().astimezone()
    try:
        proj = review.project(args.project, github=False)
        since = outcome_read.parse_when(args.since, now) if args.since else now - timedelta(days=args.days)
        part = read(proj, since, now, args.from_transcripts, args.peer_transcripts)
    except (Unread, review.ReviewError) as exc:
        print(f"cannot count the asks: {exc}", file=sys.stderr)
        return 2
    print(json.dumps(part, indent=1, sort_keys=True) if args.json else "\n".join(describe(part, proj.name)))
    return 0 if part["ok"] else 1
