"""The sources of the outcome report, each read with no model: job records, a job's stream log, the merged pull requests, the trunk's commits and blame, session transcripts and the agent_tools usage log. A source that cannot be read raises Unread with the reason."""

import json
import re
import subprocess
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple

from agent_tools import usage_log
from scripts import token_burn
from tasks import github_host

TIMEOUT_S = 120
PR_LIMIT = 1000
HUNK_CAP = 40
BUILD_CALL = re.compile(
    r"\bgit\b[^;&|]*\b(?:push|commit)\b|agent_tools\s+turn|verify-turn|verify_turn|unittest|pytest|test_run\.py|ctest"
    r"|cmake|ninja|msbuild|build\.sh|precheck|pre-land|comment_check|docs_lint|ruff|py_compile|doc-check|adr_check")
CI_CALL = re.compile(r"ci-wait|ci_block")
RELATIVE = re.compile(r"^(\d+)d$")
SUBJECT = re.compile(r"^(?P<type>[a-z]+)(?:\((?P<scope>[^)]*)\))?!?: ")
PR_SUFFIX = re.compile(r"\(#(\d+)\)\s*$")
HUNK = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+")

Run = Callable[..., Tuple[int, str]]


class Unread(Exception):
    """A source the report cannot read; the message says why and names the fix."""


def parse_when(text: str, now: datetime) -> datetime:
    """A local date or time (YYYY-MM-DD, or YYYY-MM-DD HH:MM), or Nd for N days before `now`."""
    found = RELATIVE.match(text.strip())
    if found:
        return now - timedelta(days=int(found.group(1)))
    try:
        return token_burn.parse_time(text.strip().replace(" ", "T"))
    except ValueError:
        raise Unread(f"{text!r} is not a time: use YYYY-MM-DD, 'YYYY-MM-DD HH:MM' or Nd") from None


def stamp(text: object) -> Optional[datetime]:
    try:
        when = datetime.fromisoformat(str(text).replace("Z", "+00:00"))
    except ValueError:
        return None
    return when if when.tzinfo else when.astimezone()


def default_run(argv: List[str], cwd: Optional[str] = None, env: Optional[dict] = None) -> Tuple[int, str]:
    try:
        done = subprocess.run(argv, capture_output=True, text=True, encoding="utf-8", errors="replace",
                              timeout=TIMEOUT_S, cwd=cwd, env=env, check=False)
    except (OSError, subprocess.SubprocessError) as exc:
        raise Unread(f"{argv[0]} could not run: {type(exc).__name__}") from None
    return done.returncode, done.stdout


def job_records(project: str) -> List[dict]:
    """Every job record of the project's dispatcher, oldest first."""
    from tasks import dispatch_config, dispatch_state
    try:
        cfg = dispatch_config.load(project)
    except dispatch_config.DispatchError as exc:
        raise Unread(f"no dispatcher state: {exc}") from None
    return dispatch_state.read_all(cfg.state_dir)


def merged_prs(github: str, base: str, since: datetime, until: datetime, run: Run = default_run,
               host: str = github_host.DEFAULT_HOST) -> List[dict]:
    """The pull requests merged into `base` in the window, from gh."""
    day = (since - timedelta(days=1)).astimezone(timezone.utc).strftime("%Y-%m-%d")
    code, out = run(["gh", "pr", "list", "--repo", github, "--state", "merged", "--base", base, "--limit", str(PR_LIMIT),
                     "--search", f"merged:>={day}", "--json",
                     "number,createdAt,mergedAt,headRefName,mergeCommit,additions,deletions,changedFiles"],
                    **github_host.gh_kwargs(host))
    try:
        rows = json.loads(out) if code == 0 else None
    except ValueError:
        rows = None
    if not isinstance(rows, list):
        raise Unread(f"gh pr list failed for {github} (exit {code}): sign in with gh auth login or set GH_TOKEN")
    if len(rows) >= PR_LIMIT:
        raise Unread(f"{len(rows)} pull requests came back, the most gh lists: narrow the window")
    kept = []
    for row in rows:
        merged = stamp(row.get("mergedAt"))
        if merged and since <= merged < until:
            kept.append({**row, "merged": merged, "created": stamp(row.get("createdAt")),
                         "sha": (row.get("mergeCommit") or {}).get("oid") or ""})
    return kept


def watch_lines(project: str, folder: Optional[Path] = None) -> List[str]:
    """The lines of the project's pr-watch log, oldest first: its rotated files (`<project>.log.5` to `.log.1`), then the live
    one; raises Unread when the folder holds none of them."""
    if folder is None:
        from tasks.board import records_dir
        folder = records_dir() / "pr_watch"
    rotated = sorted((int(p.name.rsplit(".", 1)[1]), p) for p in folder.glob(f"{project}.log.*")
                     if p.name.rsplit(".", 1)[1].isdigit())
    files = [p for _, p in reversed(rotated)] + [folder / f"{project}.log"]
    lines: List[str] = []
    found = False
    for path in files:
        try:
            lines += path.read_text(encoding="utf-8", errors="replace").splitlines()
        except FileNotFoundError:
            continue
        except OSError as exc:
            raise Unread(f"pr-watch log {path.name} unreadable: {type(exc).__name__}") from None
        found = True
    if not found:
        raise Unread(f"no pr-watch log at {folder / (project + '.log')}")
    return lines


def pr_pushes(github: str, number: int, run: Run = default_run, host: str = github_host.DEFAULT_HOST) -> List[float]:
    """When a pull request's head moved, as epoch seconds from its GitHub timeline: each commit's committer time and each
    force push; raises Unread when gh cannot read it."""
    code, out = run(["gh", "api", "--paginate", f"repos/{github}/issues/{number}/timeline?per_page=100", "--jq",
                     '.[] | select(.event == "committed" or .event == "head_ref_force_pushed") | '
                     '[.event, (.committer.date // .created_at)] | @tsv'], **github_host.gh_kwargs(host))
    if code:
        raise Unread(f"gh api timeline of #{number} failed (exit {code})")
    pushes = []
    for line in out.splitlines():
        when = stamp(line.split("\t")[-1])
        if when:
            pushes.append(when.timestamp())
    return pushes


def trunk_ref(repo: str, trunk: str, run: Run = default_run) -> str:
    for name in (f"origin/{trunk}", trunk):
        if run(["git", "-C", repo, "rev-parse", "--verify", "--quiet", name])[0] == 0:
            return name
    raise Unread(f"{repo} has no branch {trunk} or origin/{trunk}: fetch it")


def trunk_commits(repo: str, ref: str, since: datetime, until: datetime, run: Run = default_run) -> List[dict]:
    """The first-parent commits of `ref` in the window, newest first, each with its conventional type and scope."""
    code, out = run(["git", "-C", repo, "log", "--first-parent", f"--since={since.isoformat()}", f"--until={until.isoformat()}",
                     "--format=%H%x1f%P%x1f%s", ref])
    if code:
        raise Unread(f"git log failed in {repo} (exit {code})")
    rows = []
    for line in out.splitlines():
        sha, parents, subject = (line.split("\x1f") + ["", ""])[:3]
        found = SUBJECT.match(subject)
        number = PR_SUFFIX.search(subject)
        rows.append({"sha": sha, "parents": parents.split(), "subject": subject,
                     "type": found.group("type") if found else "", "scope": (found.group("scope") or "") if found else "",
                     "pr": int(number.group(1)) if number else None})
    return rows


def old_ranges(repo: str, sha: str, run: Run = default_run) -> Dict[str, List[Tuple[int, int]]]:
    """The lines a commit changed or deleted, as file to (first, last) of its parent."""
    code, out = run(["git", "-C", repo, "diff", "-U0", "--no-color", "--no-renames", f"{sha}^1", sha])
    if code:
        raise Unread(f"git diff failed for {sha[:10]} (exit {code})")
    ranges: Dict[str, List[Tuple[int, int]]] = {}
    path = ""
    for line in out.splitlines():
        if line.startswith("--- "):
            path = line[6:] if line.startswith("--- a/") else ""
        elif line.startswith("@@") and path:
            found = HUNK.match(line)
            if found:
                first, count = int(found.group(1)), int(found.group(2) if found.group(2) is not None else 1)
                if count > 0:
                    ranges.setdefault(path, []).append((max(first, 1), max(first, 1) + count - 1))
    return ranges


def blamed(repo: str, sha: str, path: str, span: Tuple[int, int], run: Run = default_run) -> List[str]:
    """The commits that last wrote the lines of one range of a commit's parent; raises Unread when git cannot blame them."""
    code, out = run(["git", "-C", repo, "blame", "--porcelain", "-L", f"{span[0]},{span[1]}", f"{sha}^1", "--", path])
    if code:
        raise Unread(f"git blame failed for {sha[:10]} {path} (exit {code})")
    return sorted({line.split()[0] for line in out.splitlines() if re.match(r"^[0-9a-f]{40} \d+ \d+", line)})


def log_path_of(record: dict) -> Optional[Path]:
    given = record.get("log")
    return Path(given) if given else None


def stream_times(path: Optional[Path]) -> Dict[str, float]:
    """One stream log's seconds: model (the client's API time), build (verify, test, check, commit and push calls) and
    ci (the CI wait); raises Unread when the log is missing or holds no result."""
    if path is None or not path.is_file():
        raise Unread("no stream log")
    uses: Dict[str, tuple] = {}
    seen: Dict[str, float] = {}
    untimed = set()
    api_ms, found = 0, False
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError as exc:
        raise Unread(f"stream log unreadable: {type(exc).__name__}") from None
    for line in lines:
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if not isinstance(event, dict):
            continue
        when = stamp(event.get("timestamp") or event.get("written_at"))
        kind = event.get("type")
        if kind == "result":
            found = True
            api_ms += event.get("duration_api_ms") or 0
        elif kind == "assistant" and not event.get("parent_tool_use_id"):
            for block in (event.get("message") or {}).get("content") or []:
                if isinstance(block, dict) and block.get("type") == "tool_use":
                    uses[block["id"]] = (_class(block), when)
        elif kind == "user" and not event.get("parent_tool_use_id"):
            content = (event.get("message") or {}).get("content")
            for block in content if isinstance(content, list) else []:
                begun = uses.get(block.get("tool_use_id")) if isinstance(block, dict) else None
                if begun and when and begun[1]:
                    seen[block["tool_use_id"]] = (when - begun[1]).total_seconds()
                elif begun:
                    untimed.add(block["tool_use_id"])
    if not found:
        raise Unread("stream log has no result event")
    out = {"model": api_ms / 1000.0, "build": 0.0, "ci": 0.0}
    for ident, (kind, begun) in uses.items():
        if kind in out:
            if ident in untimed or begun is None:
                raise Unread("stream log has no event times")
            out[kind] += max(seen.get(ident, 0.0), 0.0)
    return out


def stream_denials(cfg: object, path: Optional[Path]) -> List[str]:
    """The rule id of each refusal in one stream log, in order, as the dispatcher records them, read as the project's
    client adapter (its dispatch config `cfg`, None when the project has none) writes the stream."""
    from tasks import dispatch_denials
    if path is None or not path.is_file():
        raise Unread("no stream log")
    return dispatch_denials.denial_record(cfg, path)["denial_ids"]


def is_docs_path(path: str) -> bool:
    return path.lower().endswith(".md") or path.startswith("docs/")


def _class(block: dict) -> str:
    if block.get("name") != "Bash":
        return "other"
    command = (block.get("input") or {}).get("command", "")
    if CI_CALL.search(command):
        return "ci"
    return "build" if BUILD_CALL.search(command) else "other"


def sessions_folder(root: Path, home: Optional[Path] = None) -> Path:
    """The folder of the client's transcripts for a checkout: its path with each non-alphanumeric run as a dash."""
    slug = re.sub(r"[^A-Za-z0-9]", "-", str(Path(root).resolve()))
    return Path(home or Path.home()) / ".claude" / "projects" / slug


def session_usage(folder: Path, since: datetime, until: datetime, prices_file: Optional[Path] = None) -> Dict[str, object]:
    """The tokens and list-price cost of the main-checkout sessions in the window: per bucket sums, the sessions, and the
    calls of a model with no price (their tokens count, their cost does not and the report says so)."""
    if not folder.is_dir():
        raise Unread(f"no transcript folder {folder}")
    try:
        prices = token_burn.load_prices(prices_file or token_burn.prices_path())
    except (OSError, ValueError) as exc:
        prices = {}
        why = f"no prices: {exc}"
    else:
        why = ""
    tally = token_burn.Tally(since, until)
    for path in sorted(folder.glob("*.jsonl")):
        if datetime.fromtimestamp(path.stat().st_mtime).astimezone() >= since:
            tally.session(path)
    sums: Counter = Counter()
    cost, unpriced = 0.0, Counter()
    for _, _, model, buckets, fast in tally.usage.values():
        sums.update(buckets)
        price = token_burn.estimate_usd(prices, model, buckets, fast)
        if price is None:
            unpriced[model or "?"] += 1
        else:
            cost += price
    return {"sessions": len(tally.sessions), "calls": len(tally.usage), "buckets": dict(sums), "cost": cost,
            "unpriced": dict(unpriced), "why": why}


def usage_calls(path: Optional[Path], since: datetime, until: datetime) -> Dict[str, object]:
    """The agent_tools usage log's calls in the window: total, exit-2 and per caller."""
    if path is None:
        raise Unread(f"the usage log is off ({usage_log.ENV}=off)")
    if not path.is_file():
        raise Unread(f"no usage log at {path}")
    calls, misuse, bad = Counter(), Counter(), 0
    with path.open(encoding="utf-8", errors="replace") as log:
        for line in log:
            try:
                row = json.loads(line)
                when = stamp(row["utc"])
                code = int(row["exit"])
            except (ValueError, KeyError, TypeError):
                bad += 1
                continue
            if when and since <= when < until:
                who = row.get("caller") or usage_log.UNKNOWN
                calls[who] += 1
                misuse[who] += code == usage_log.MISUSE
    return {"calls": sum(calls.values()), "misuse": sum(misuse.values()), "bad": bad,
            "callers": {who: [calls[who], misuse[who]] for who in calls}}

