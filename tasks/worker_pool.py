"""The headless worker pool (ADR-0006): claims large diff reads and answers each through the project's model command, reached by subprocess."""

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
from tasks import pr_review, pr_service
from tasks.board import OPEN, Board, TaskError
from tasks.kinds import LARGE_DIFF_READ
from tasks.projects import ProjectError, projects_path

POOL_PROMPT_VERSION = "wp1"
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


class PoolError(Exception):
    """A worker gave no usable answer; its claim is left to lapse."""


class PoolSpec(NamedTuple):
    """A project's pool from projects.json: the command, with MODEL_SLOT
    where the model goes; the strong and light models; the paths that take
    the strong one; and the prefix of each worker's name."""
    command: Tuple[str, ...]
    strong: str
    light: str
    strong_paths: Tuple[str, ...]
    prefix: str


class Paths(NamedTuple):
    lock: Path
    log: Path
    health: Path


def paths(board: Board, project: str) -> Paths:
    folder = board.dir.parent / "worker_pool"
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
    return PoolSpec(tuple(command), texts[0], texts[1], tuple(strong_paths), texts[2])


def eligible(board: Board, project: str, spec: PoolSpec) -> List[dict]:
    """The project's open large diff reads a pool worker may claim, oldest
    first, from pr-watch or any other poster: unpaired or side A, never side B."""
    rows = board.list(OPEN, limit=1_000_000, worker=spec.prefix + "0")
    return [r for r in reversed(rows)
            if r["project"] == project and r["kind"] == LARGE_DIFF_READ and r.get("side") != "B"]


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


def labels_of(board: Board, project: str, number: int, head: str) -> Optional[List[str]]:
    """The labels pr-submit saw on the pull request, or None when not recorded."""
    try:
        repo = pr_review.github_project(board, project).github
        record = json.loads(pr_review.record_path(board, repo, number, head)
                            .read_text(encoding="utf-8"))
    except (TaskError, ProjectError, OSError, json.JSONDecodeError):
        return None
    labels = record.get("labels")
    return labels if isinstance(labels, list) else None


def _read(path: str) -> str:
    return Path(path).read_text(encoding="utf-8", errors="replace")


def prompt(bundle: dict, diff: str) -> str:
    """What the worker reads: the kind's instructions, how to answer without
    tools, then the diff and each file by its repository path."""
    parts = [bundle["instructions"], NO_TOOLS,
             f"Task {bundle['task_id']}, commit {bundle['commit']}.",
             f"Question: {bundle.get('question') or '(none)'}", "", "=== DIFF ===", diff]
    for f in bundle["files"]:
        parts += [f"=== FILE {f['path']} ===", _read(f["read_from"])]
    return "\n".join(parts) + "\n"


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


def read_one(board: Board, project: str, spec: PoolSpec, row: dict,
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
        diff = _read(bundle["diff"]["read_from"])
        labels = [] if number is None else labels_of(board, project, number, bundle["commit"])
        model = choose_model(diff_paths(diff), labels, spec)
        out["model"] = model
        first = prompt(bundle, diff)
        reply, usage = ask(spec, model, first, run, timeout)
        out["calls"] = [usage]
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
    return {k: len(result.get(k) or []) for k in ("blockers", "concerns", "unverified")}


def line(read: dict) -> str:
    head = (f"#{read['pr']} {read['task_id']}" if read["pr"] is not None
            else f"{read['task_id']} posted by {read['poster']}")
    head += f", side {read['side']}" if read["side"] else ""
    if read["outcome"] == "skipped":
        return f"skipped: {head}: {read['why']}"
    who = f"as {read['worker']}" + (f" on {read['model']}" if "model" in read else "")
    if read["outcome"] == "error":
        return f"{head} {who}: error: {read['why']}; the claim is left to lapse"
    return (f"{head} {who}: {read['outcome']}, {read['blockers']} blockers, "
            f"{read['concerns']} concerns, {read['unverified']} unverified")


def run_pass(board: Board, project: str, max_reads: int = MAX_READS,
             run: Callable = subprocess.run, timeout: float = CALL_TIMEOUT_S,
             now: Callable[[], datetime] = datetime.now) -> dict:
    """One pass under the project's lock: up to max_reads eligible reads at
    once, logged, with the health file rewritten; raises pr_service.Busy
    when another pass is running."""
    where = paths(board, project)
    with pr_service.lock(where.lock):
        started = pr_service._stamp(now)
        prior = pr_service.read_health(where.health) or {}
        try:
            spec = pool_spec(board, project)
            rows = eligible(board, project, spec)[:max(1, max_reads)]
            with ThreadPoolExecutor(max_workers=max(1, max_reads)) as pool:
                reads = list(pool.map(lambda r: read_one(board, project, spec, r, run,
                                                         timeout), rows))
            lines = [line(r) for r in reads]
        except (TaskError, ProjectError, OSError, json.JSONDecodeError) as exc:
            reads, lines = [], [f"error: {exc}"]
        errors = [x for x in lines if " error: " in f" {x}"]
        result = pr_service.ERROR if errors else pr_service.OK
        ended = pr_service._stamp(now)
        health = {"project": project,
                  "last_pass": {"started": started, "finished": ended, "result": result,
                                "reads": reads, "errors": errors,
                                "prompt_version": POOL_PROMPT_VERSION},
                  "last_ok": ended if result == pr_service.OK else prior.get("last_ok"),
                  "errors_in_a_row": 0 if result == pr_service.OK
                  else int(prior.get("errors_in_a_row", 0)) + 1}
        pr_service.append_log(where.log, [f"{started} {x}" for x in lines]
                              + [f"{ended} pass {result}, {len(reads)} reads"])
        pr_service._write_health(where.health, health)
    return health
