"""The headless worker pool (ADR-0006): claims large diff reads and re-reads and answers each through the project's model command, reached by subprocess."""

import json
import os
import re
import subprocess
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path
from typing import Callable, List, NamedTuple, Optional, Tuple

from diff_reader import diff_paths
from tasks import pool_budget, pr_review, pr_service
from tasks.board import OPEN, Board, TaskError
from tasks.kinds import LARGE_DIFF_READ, SECOND_READ
from tasks.projects import ProjectError, projects_path

POOL_PROMPT_VERSION = "wp4"
MAX_READS = 2
CALL_TIMEOUT_S = 1800
STALE_MINUTES = 60
MODEL_SLOT = "{model}"
SECRET_VARS = ("GH_TOKEN", "GITHUB_TOKEN", pr_review.TOKEN_VAR)
FENCE = re.compile(r"^```(?:json)?\s*\n(.*)\n```\s*$", re.S)

NO_TOOLS = """\
You have no tools. The diff and every listed file are below in full, each
under its own header, as they are at this task's commit. Where the
instructions say to call submit_result, reply instead with one JSON object
and nothing else: {"items": [the items], "note": "your note"}.
"""


NO_TOOLS_REREAD = """You have no tools. The findings, the author's replies and every listed file
are below, each under its own header; the files in full, as they are at
this task's commit. Where the instructions say to call submit_result, reply
instead with one JSON object and nothing else: {"items": [the items]}.
"""


class PoolError(Exception):
    """A worker gave no usable answer; its claim is left to lapse."""


class PoolSpec(NamedTuple):
    """A project's pool from projects.json: the command, with MODEL_SLOT
    where the model goes; the strong and light models; the paths that take
    the strong one; the prefix of each worker's name; and the day's limits."""
    command: Tuple[str, ...]
    strong: str
    light: str
    strong_paths: Tuple[str, ...]
    prefix: str
    limits: pool_budget.Limits


class Paths(NamedTuple):
    lock: Path
    log: Path
    health: Path


def paths(board: Board, project: str) -> Paths:
    folder = pool_budget.folder(board)
    return Paths(folder / f"{project}.lock", folder / f"{project}.log",
                 folder / f"{project}.health.json")


def pool_spec(board: Board, project: str) -> PoolSpec:
    """The project's pool entry, checked; raises ProjectError."""
    path = Path(board.projects_file or projects_path())
    try:
        entry = json.loads(path.read_text(encoding="utf-8"))["projects"][project]["pool"]
    except (OSError, ValueError, KeyError, TypeError):
        entry = None
    if entry is None:
        raise ProjectError(f"project {project!r} has no pool in {path.name}")
    command = entry.get("command") if isinstance(entry, dict) else None
    if (not isinstance(command, list) or not command
            or not all(isinstance(a, str) for a in command)
            or sum(a.count(MODEL_SLOT) for a in command) != 1):
        raise ProjectError(f"project {project!r}: pool.command takes a list of strings "
                           f"with {MODEL_SLOT} once")
    texts = [entry.get(k) for k in ("strong_model", "light_model", "workers")]
    if not all(isinstance(t, str) and t.strip() for t in texts):
        raise ProjectError(f"project {project!r}: pool takes strong_model, light_model and "
                           "workers, each a non-empty string")
    strong_paths = entry.get("strong_paths", [])
    if not isinstance(strong_paths, list) or not all(isinstance(p, str) for p in strong_paths):
        raise ProjectError(f"project {project!r}: pool.strong_paths takes a list of paths")
    return PoolSpec(tuple(command), texts[0], texts[1], tuple(strong_paths), texts[2],
                    _limits(project, entry))


def _limits(project: str, entry: dict) -> pool_budget.Limits:
    daily, overflow = entry.get("daily_usd"), entry.get("light_overflow_usd", 0)
    if not all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in (daily, overflow)
               ) or daily <= 0 or overflow < 0:
        raise ProjectError(f"project {project!r}: pool takes daily_usd, a positive number of "
                           "dollars, and light_overflow_usd, zero or more")
    return pool_budget.Limits(float(daily), float(overflow))


def eligible(board: Board, project: str, spec: PoolSpec) -> List[dict]:
    """The project's open reads a pool worker may claim, oldest first: large
    diff reads from pr-watch or any other poster, unpaired, side A, or side
    B of two first readers, never side B of a measured pair; and pr-watch's
    re-reads of an author's reply."""
    rows = board.list(OPEN, limit=1_000_000, worker=spec.prefix + "0")
    return [r for r in reversed(rows) if r["project"] == project
            and (r.get("side") != "B" or second_reader(board, project, r))
            and (r["kind"] == LARGE_DIFF_READ or (
                r["kind"] == SECOND_READ and pr_service.POSTED_BY_PR.fullmatch(r["poster"])))]


def second_reader(board: Board, project: str, row: dict) -> bool:
    """Whether the read is side B of a pull request's two first readers."""
    record = record_of(board, project, row)
    return bool(record and record.get("first_readers")
                and record.get("pair_task") == row["task_id"])


def worker_id(prefix: str, task_id: str) -> str:
    return prefix + task_id.rsplit("_", 1)[-1]


def choose_model(changed: List[str], labels: Optional[List[str]], spec: PoolSpec) -> str:
    """The strong model for a change under the strong paths, a safety or abi
    label, labels not known, or no changed paths found; the light one otherwise."""
    if labels is None or pr_review.FULL_READ_LABELS & set(labels) or not changed:
        return spec.strong
    if any(path.startswith(spec.strong_paths) for path in changed if spec.strong_paths):
        return spec.strong
    return spec.light


def planned_model(board: Board, project: str, spec: PoolSpec, row: dict) -> str:
    """The model for an open read, chosen before the claim from the task's diff
    on the board and the pull request's labels; the strong one when the diff
    cannot be read. Side B of two first readers takes the other model."""
    pr = pr_service.POSTED_BY_PR.fullmatch(row["poster"])
    labels = labels_of(board, project, int(pr[1]), row["commit"]) if pr else []
    model = choose_model(_changed(board, row["task_id"]), labels, spec)
    if row.get("side") == "B" and second_reader(board, project, row):
        return spec.light if model == spec.strong else spec.strong
    return model


def _changed(board: Board, task_id: str) -> List[str]:
    """The task's changed paths, or for a re-read the files its findings name."""
    try:
        task = json.loads((board.dir / f"{task_id}.json").read_text(encoding="utf-8"))
        if task["kind"] == SECOND_READ:
            return [f["file"] for f in task["payload"]["findings"]]
        return diff_paths(_read(str(board.dir / task["diff"]["path"])))
    except (OSError, ValueError, KeyError, TypeError):
        return []


def _record(board: Board, project: str, number: int, head: str) -> Optional[dict]:
    try:
        repo = pr_review.github_project(board, project).github
        return json.loads(pr_review.record_path(board, repo, number, head)
                          .read_text(encoding="utf-8"))
    except (TaskError, ProjectError, OSError, json.JSONDecodeError):
        return None


def record_of(board: Board, project: str, row: dict) -> Optional[dict]:
    """The pr-submit record of a read pr-watch posted, or None."""
    pr = pr_service.POSTED_BY_PR.fullmatch(row["poster"])
    return _record(board, project, int(pr[1]), row["commit"]) if pr else None


def labels_of(board: Board, project: str, number: int, head: str) -> Optional[List[str]]:
    """The labels pr-submit saw on the pull request, or None when not recorded."""
    record = _record(board, project, number, head)
    labels = (record or {}).get("labels")
    return labels if isinstance(labels, list) else None


def _read(path: str) -> str:
    return Path(path).read_text(encoding="utf-8", errors="replace")


def prompt(bundle: dict, diff: Optional[str]) -> str:
    """What the worker reads: the kind's instructions, how to answer without
    tools, then the diff, a delta read's earlier findings, and each file by
    its repository path; a re-read has no diff but its findings and the
    author's replies, fenced."""
    parts = [bundle["instructions"], NO_TOOLS if diff is not None else NO_TOOLS_REREAD,
             f"Task {bundle['task_id']}, commit {bundle['commit']}.",
             f"Question: {bundle.get('question') or '(none)'}", ""]
    if diff is not None:
        parts += ["=== DIFF ===", diff]
        if bundle.get("earlier"):
            parts += ["=== EARLIER FINDINGS ===", json.dumps(
                [{k: f[k] for k in ("index", "severity", "file", "quote", "claim")}
                 for f in bundle["earlier"]], indent=2, ensure_ascii=False)]
    else:
        parts += ["=== FINDINGS ===", json.dumps(bundle["findings"], indent=2,
                                                 ensure_ascii=False), "=== REPLIES ==="]
        parts += [f"{r['author']} at {r['created_utc']}:\n{r['text']}"
                  for r in bundle.get("replies") or []]
    for f in bundle["files"]:
        parts += [f"=== FILE {f['path']} ===", _read(f["read_from"])]
    return "\n".join(parts) + "\n"


def _squashed(text: str) -> List[str]:
    return [" ".join(line.split()) for line in text.splitlines() if line.strip()]


def unquoted(bundle: dict, items: list) -> List[dict]:
    """The items whose quote is not, line for line with whitespace collapsed,
    in the listed file it names, each with why."""
    texts = {f["path"]: f["read_from"] for f in bundle["files"]}
    out = []
    for item in items:
        if not isinstance(item, dict) or not str(item.get("quote") or "").strip():
            continue
        name = str(item.get("file") or "").strip().replace("\\", "/")
        path = next((p for p in texts if p == name or p.endswith("/" + name)), None)
        want = _squashed(item["quote"])
        have = _squashed(_read(texts[path])) if path else []
        if not any(have[i:i + len(want)] == want for i in range(len(have) - len(want) + 1)):
            out.append({"finding": item.get("finding", item.get("earlier")),
                        "why": f"the quote is not in {name or 'the named file'} at this commit"})
    return out


def recheck_prompt(first: str, reply: str, missing: List[dict]) -> str:
    return (first + "\n=== YOUR ANSWER ===\n" + reply + "\n=== NOT SENT: QUOTES NOT FOUND ===\n"
            + json.dumps(missing, indent=2) + "\nCopy each of these quotes exactly from its "
            "file, or drop the item, and reply with the whole JSON object again, every item "
            "included.\n")


def retry_prompt(first: str, reply: str, answer: dict) -> str:
    return (first + "\n=== YOUR ANSWER ===\n" + reply + "\n=== THE BOARD SENT BACK ===\n"
            + json.dumps(answer["rejected"], indent=2) + "\n" + answer["instructions"]
            + " Reply with the same JSON object, holding those items only.\n")


def ask(spec: PoolSpec, model: str, text: str, run: Callable = subprocess.run,
        timeout: float = CALL_TIMEOUT_S) -> Tuple[str, dict]:
    """The model's reply text and the call's usage, from a fresh run of the
    pool's command in an empty folder with the text on stdin and no GitHub
    token in its environment. The command prints one JSON object: result,
    is_error and modelUsage, which must name the model. Raises PoolError."""
    env = {k: v for k, v in os.environ.items() if k not in SECRET_VARS}
    argv = [a.replace(MODEL_SLOT, model) for a in spec.command]
    with tempfile.TemporaryDirectory() as empty:
        try:
            out = run(argv, input=text.encode("utf-8"), capture_output=True, cwd=empty,
                      env=env, timeout=timeout, check=False)
        except subprocess.TimeoutExpired:
            raise PoolError(f"the model command timed out after {timeout:g}s") from None
        except OSError as exc:
            raise PoolError(f"the model command could not run: {exc}") from None
    if out.returncode != 0:
        detail = (out.stderr or b"").decode("utf-8", "replace").strip()[:300]
        raise PoolError(f"the model command exited {out.returncode}: {detail}")
    try:
        result = json.loads((out.stdout or b"").decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise PoolError("the model command's output is not JSON") from None
    if not isinstance(result, dict) or result.get("is_error") or not isinstance(
            result.get("result"), str):
        raise PoolError(f"the model command gave no reply: {str(result)[:300]}")
    if not any(name.startswith(model) for name in result.get("modelUsage") or {}):
        raise PoolError(f"the model command did not answer with {model}: "
                        f"{sorted(result.get('modelUsage') or {})}")
    cost = result.get("total_cost_usd")
    if not isinstance(cost, (int, float)) or isinstance(cost, bool):
        raise PoolError("the model command reported no total_cost_usd, so its spend is not known")
    usage = {k: result.get(k) for k in ("num_turns", "total_cost_usd", "duration_ms")}
    return result["result"], usage


def parse(reply: str) -> Tuple[list, str]:
    """(items, note) from a reply holding one JSON object; raises PoolError."""
    text = reply.strip()
    fenced = FENCE.match(text)
    try:
        answer = json.loads(fenced[1] if fenced else text)
    except json.JSONDecodeError:
        raise PoolError("the reply is not one JSON object") from None
    if not isinstance(answer, dict) or not isinstance(answer.get("items"), list):
        raise PoolError("the reply has no items list")
    note = answer.get("note", "")
    if not isinstance(note, str):
        raise PoolError("the reply's note is not text")
    return answer["items"], note


def read_one(board: Board, project: str, spec: PoolSpec, row: dict, model: str,
             run: Callable = subprocess.run, timeout: float = CALL_TIMEOUT_S) -> dict:
    """Claims one read, answers it and sends the answer, the rejected items
    once more on a retry. On a failure nothing more is sent and the claim
    lapses; the outcome says why."""
    worker = worker_id(spec.prefix, row["task_id"])
    pr = pr_service.POSTED_BY_PR.fullmatch(row["poster"])
    number = int(pr[1]) if pr else None
    out = {"task_id": row["task_id"], "pr": number, "poster": row["poster"], "worker": worker,
           "side": row.get("side")}
    started = time.monotonic()
    try:
        bundle = board.claim(row["task_id"], worker)
    except TaskError as exc:
        return {**out, "outcome": "skipped", "why": str(exc)}
    try:
        diff = _read(bundle["diff"]["read_from"]) if bundle.get("diff") else None
        out["model"] = model
        first = prompt(bundle, diff)
        reply, usage = ask(spec, model, first, run, timeout)
        out["calls"] = [usage]
        items, note = parse(reply)
        missing = unquoted(bundle, items)
        if missing:
            reply, usage = ask(spec, model, recheck_prompt(first, reply, missing), run, timeout)
            out["calls"].append(usage)
            items, note = parse(reply)
        answer = board.submit_result(row["task_id"], worker, items, note, model=model)
        if answer.get("status") == "retry":
            reply, usage = ask(spec, model, retry_prompt(first, reply, answer), run, timeout)
            out["calls"].append(usage)
            items, note = parse(reply)
            answer = board.submit_result(row["task_id"], worker, items, note, model=model)
    except (PoolError, TaskError, OSError, KeyError) as exc:
        return {**out, "outcome": "error", "why": str(exc),
                "secs": round(time.monotonic() - started, 1)}
    return {**out, "outcome": answer["state"], "secs": round(time.monotonic() - started, 1),
            **_counts(answer)}


def _counts(view: dict) -> dict:
    result = view.get("result") or {}
    keys = (("supported", "refuted", "unclear") if view.get("kind") == SECOND_READ
            else ("blockers", "concerns"))
    return {k: len(result.get(k) or []) for k in keys + ("unverified",)}


def line(read: dict) -> str:
    head = (f"#{read['pr']} {read['task_id']}" if read["pr"] is not None
            else f"{read['task_id']} posted by {read['poster']}")
    head += f", side {read['side']}" if read["side"] else ""
    if read["outcome"] == "skipped":
        return f"skipped: {head}: {read['why']}"
    who = f"as {read['worker']}" + (f" on {read['model']}" if "model" in read else "")
    if read["outcome"] == "error":
        return f"{head} {who}: error: {read['why']}; the claim is left to lapse{_spend(read)}"
    counts = ", ".join(f"{read[k]} {k}" for k in ("blockers", "concerns", "supported", "refuted",
                                                 "unclear", "unverified") if k in read)
    return f"{head} {who}: {read['outcome']}, {counts}{_spend(read)}"


def _spend(read: dict) -> str:
    calls = read.get("calls") or []
    if not calls:
        return ""
    turns = sum(c.get("num_turns") or 0 for c in calls)
    cost = sum(c["total_cost_usd"] for c in calls)
    secs = sum(c.get("duration_ms") or 0 for c in calls) / 1000
    return f"; {turns} turns, ${cost:.2f}, {secs:.0f} s in the model"


def affordable(board: Board, project: str, spec: PoolSpec,
               stage: str) -> Tuple[List[Tuple[dict, str]], List[str]]:
    """The eligible reads with their models that the day's stage lets a pass
    claim, and a line for the reads it holds back: none once the budget is
    reached, light-model reads only past the daily cap."""
    rows = eligible(board, project, spec)
    if stage == pool_budget.REACHED:
        return [], [f"budget reached: no read claimed, {len(rows)} wait"]
    planned = [(r, planned_model(board, project, spec, r)) for r in rows]
    if stage != pool_budget.LIGHT_ONLY:
        return planned, []
    light = [p for p in planned if p[1] == spec.light]
    held = len(planned) - len(light)
    return light, [f"budget light only: {held} strong-model reads wait"] if held else []


def _warning(budget: dict, prior: dict) -> Tuple[List[str], Optional[str]]:
    """One warning line the first pass of a day that finds the spend past the
    warning share, and the day the warning was given."""
    warned = prior.get("warned_day")
    if budget["stage"] != pool_budget.OPEN and warned != budget["day"]:
        return [pool_budget.describe(budget)], budget["day"]
    return [], warned


def run_pass(board: Board, project: str, max_reads: int = MAX_READS,
             run: Callable = subprocess.run, timeout: float = CALL_TIMEOUT_S,
             now: Callable[[], datetime] = datetime.now) -> dict:
    """One pass under the project's lock: up to max_reads eligible reads the
    day's budget allows, at once, each added to the cost ledger, logged, with
    the health file rewritten; raises pr_service.Busy when another pass is
    running. A ledger that cannot be read claims nothing."""
    where = paths(board, project)
    with pr_service.lock(where.lock):
        started = pr_service._stamp(now)
        prior = pr_service.read_health(where.health) or {}
        budget, warned, reads = None, prior.get("warned_day"), []
        try:
            spec = pool_spec(board, project)
            ledger = pool_budget.ledger_path(board, project)
            stage = pool_budget.today(ledger, now(), spec.limits)["stage"]
            rows, lines = affordable(board, project, spec, stage)
            with ThreadPoolExecutor(max_workers=max(1, max_reads)) as pool:
                reads = list(pool.map(lambda p: read_one(board, project, spec, p[0], p[1], run,
                                                         timeout), rows[:max(1, max_reads)]))
            lines = [line(r) for r in reads] + lines
            done_at = now()
            pool_budget.append(ledger, [pool_budget.entry(r, done_at)
                                        for r in reads if r.get("calls")])
            budget = pool_budget.today(ledger, done_at, spec.limits)
            warning, warned = _warning(budget, prior)
            lines += warning
        except (TaskError, ProjectError, OSError, json.JSONDecodeError) as exc:
            lines = [line(r) for r in reads] + [f"error: {exc}"]
        errors = [x for x in lines if " error: " in f" {x}"]
        result = pr_service.ERROR if errors else pr_service.OK
        ended = pr_service._stamp(now)
        health = {"project": project,
                  "last_pass": {"started": started, "finished": ended, "result": result,
                                "reads": reads, "errors": errors,
                                "prompt_version": POOL_PROMPT_VERSION},
                  "last_ok": ended if result == pr_service.OK else prior.get("last_ok"),
                  "errors_in_a_row": 0 if result == pr_service.OK
                  else int(prior.get("errors_in_a_row", 0)) + 1,
                  "budget": budget, "warned_day": warned}
        pr_service.append_log(where.log, [f"{started} {x}" for x in lines]
                              + [f"{ended} pass {result}, {len(reads)} reads"])
        pr_service._write_health(where.health, health)
    return health
