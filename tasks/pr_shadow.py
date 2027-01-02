"""Shadow checks of each blocker the hosted check saw (ADR-0097): the same blocker on Lumo, as a board read held for stdio workers, and on the local model through the GPU guard after the review posts, kept beside the hosted rows in the head's record; no shadow changes or delays a verdict, a hold or a post."""

import contextlib
import json
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Callable, ContextManager, List, Optional

from agent_tools import host_place
from llmorch import agent_client, config, gpu_guard, gpu_run, hosted_check
from tasks import routes as model_routes
from tasks.board import STAMP, TaskError
from tasks.projects import ProjectError

SHADOW_VERSION = "sh1"
LUMO, LOCAL = config.SHADOW_ROUTES
LUMO_WORKERS = "stdio*"
LUMO_FAMILIES = (model_routes.worker_family(LUMO_WORKERS), LUMO)
PENDING = "pending"
INPUT_LIMIT_CHARS = int((config.NUM_CTX - config.NUM_PREDICT) * config.CHARS_PER_TOKEN_FLOOR)
SEND_BACK_CHARS = 2000
TOO_LARGE = "the diff and the finding alone exceed the local model's input limit"
GPU_BUSY = "GPU not quiet"
HOST_STEP = "review"
MATERIAL = (OSError, KeyError, ValueError, TaskError, ProjectError)


@dataclass(frozen=True)
class Lumo:
    """post gives the board task of one blocker's check; answer gives that
    task's verdict, reason, by_quote and by_file, and its created_utc,
    claimed_utc and finished_utc stamps."""
    post: Callable[[dict], str]
    answer: Callable[[str], dict]


def fit(diff: str, pack: str, text: str) -> Optional[str]:
    """The pack cut so the local request, a send-back included, stays within
    the input limit; None when the diff and the finding alone exceed it."""
    room = (INPUT_LIMIT_CHARS - SEND_BACK_CHARS - len(hosted_check.system_prompt(diff, ""))
            - len(hosted_check.finding_msg(text)))
    return pack[:room] if room >= 0 else None


def _answer_shape(parsed):
    if isinstance(parsed, dict) and parsed.get("verdict") in hosted_check.ANSWERS:
        return parsed, None
    return None, "verdict must be supported, refuted or unclear"


def local_runner(model: str, left: Optional[Callable[[], float]] = None,
                 url: Optional[str] = None) -> hosted_check.Runner:
    """A hosted_check runner on the local model, its reply in the CLI's shape at no cost;
    with left, each call's attempts, waits and pauses end within the seconds left gives as
    the call starts, so a model that never answers costs the step no more than its budget;
    with url, the calls go to that model server (agent_client.call_agent)."""
    def run(system: str, user: str) -> dict:
        timeout = None if left is None else max(0.0, left())
        out = agent_client.call_agent(model, system, user, config.TEMPERATURE_RETRY, _answer_shape,
                                      timeout_s=timeout, url=url)
        if "failure_reason" in out:
            return {"is_error": True, "subtype": "error", "result": out["failure_reason"],
                    "total_cost_usd": 0.0}
        return {"is_error": False, "subtype": "success", "result": json.dumps(out),
                "total_cost_usd": 0.0}
    return run


def local_route(model: str) -> str:
    """The route the local runner sends the model's calls on: local@<host> of its provider's URL (agent_client)."""
    return model_routes.local_route(agent_client.PROVIDERS[agent_client.provider_for(model)]["url"])


def server_refused(model: str) -> Callable[[str], str]:
    """The route check of a registry host's model server for the model: why the project's routes block refuses the
    send there, naming no part of the URL, else empty."""
    def check(url: str) -> str:
        if not model_routes.refused(model_routes.current(), model_routes.local_route(url), model):
            return ""
        return (f"the project's routes.allow does not list its model server for {model}: add "
                f"local:{model}@<the host its URL names> there")
    return check


def _guarded() -> ContextManager:
    return gpu_run.live_run(patient=False, quiet_exit=False)


def _row(entry: dict, finding: int, route: str) -> Optional[dict]:
    return next((i for i in entry["items"] if i["finding"] == finding and i["route"] == route), None)


def _put(entry: dict, prior: Optional[dict], row: dict) -> None:
    if prior is None:
        entry["items"].append(row)
    else:
        entry["items"][entry["items"].index(prior)] = row


def due(row: Optional[dict]) -> bool:
    """No row yet, or a failed or skipped row with tries left."""
    return row is None or (row["verdict"] in hosted_check.RETRYABLE
                           and row.get("attempts", 1) <= config.HOSTED_CHECK_RETRIES)


def _utc(stamp: str) -> datetime:
    return datetime.strptime(stamp, STAMP).replace(tzinfo=timezone.utc)


def _secs(start: Optional[str], end: Optional[str]) -> Optional[float]:
    return (_utc(end) - _utc(start)).total_seconds() if start and end else None


def _fill(entry: dict, prior: dict, got: dict) -> None:
    _put(entry, prior, {**prior, "verdict": got["verdict"], "reason": got.get("reason"),
                        "quote": got.get("by_quote"), "file": got.get("by_file"),
                        "secs": _secs(got.get("claimed_utc"), got.get("finished_utc")),
                        "wait_secs": _secs(got.get("created_utc"), got.get("claimed_utc"))})


def lumo_step(entry: dict, blockers: List[dict], lumo: Lumo, save: Callable[[], None]) -> None:
    """Posts the check of each blocker with no row or a row to retry, and
    fills in each pending row whose task has finished."""
    for b in blockers:
        prior = _row(entry, b["finding"], LUMO)
        if due(prior):
            attempts = (prior or {}).get("attempts", 0) + 1
            try:
                for family in LUMO_FAMILIES:
                    model_routes.allowed(model_routes.current(), model_routes.WORKER, family)
                row = {"task_id": lumo.post(b), "verdict": PENDING}
            except MATERIAL as exc:
                row = {"task_id": None, "verdict": hosted_check.SKIPPED, "error": f"post: {exc}"}
            _put(entry, prior, {"finding": b["finding"], "route": LUMO, **row, "cost_usd": 0.0,
                                "attempts": attempts})
            save()
    lumo_fill(entry, lumo, save)


def lumo_fill(entry: dict, lumo: Lumo, save: Callable[[], None]) -> None:
    """Fills in each pending Lumo row whose task has finished."""
    for prior in [i for i in entry["items"] if i["route"] == LUMO and i["verdict"] == PENDING]:
        got = lumo.answer(prior["task_id"])
        if got["verdict"] != PENDING:
            _fill(entry, prior, got)
            save()


def _local_row(checker: hosted_check.Checker, item: dict, source) -> dict:
    text = item["blocker"]
    try:
        diff, pack = source(item)
    except MATERIAL as exc:
        return hosted_check.skipped(text, f"material: {exc}")
    cut = fit(diff, pack, text)
    if cut is None:
        return hosted_check.skipped(text, TOO_LARGE)
    return {**checker.check(text, diff, cut), "pack_chars": len(cut)}


def local_step(entry: dict, items: List[dict], source, save: Callable[[], None],
               runner: Optional[hosted_check.Runner] = None,
               guarded: Optional[Callable[[], ContextManager]] = None,
               clock: Callable[[], float] = time.monotonic, budget_s: Optional[float] = None,
               server: Optional[Callable[[Callable[[str], str]], Optional[host_place.Reached]]] = None) -> None:
    """Checks each hosted row's blocker, as the hosted check saw it, with no
    local row or a row to retry, on the local model, new blockers first,
    inside the GPU guard; no blocker starts once budget_s is spent, and the
    local runner's model calls end when it is. A GPU not quiet gives each
    new blocker a skipped row and costs no try. server, given the route check
    of a host's model server (server_refused), gives the registry host whose
    server takes the check (host_place.model_server), holding its place until
    the step ends: this machine's GPU guard is kept for a host on this
    machine and left out for an ssh one, and each row keeps the `host:` line."""
    todo = [i for i in items if due(_row(entry, i["finding"], LOCAL))]
    if not todo:
        return
    model = config.SHADOW_LOCAL_MODEL
    found = server(server_refused(model)) if server is not None else None
    try:
        _local_rows(entry, todo, source, save, runner, guarded, clock, budget_s, model, found)
    finally:
        if found is not None and found.place is not None:
            found.place.drop()


def _local_rows(entry: dict, todo: List[dict], source, save: Callable[[], None],
                runner: Optional[hosted_check.Runner], guarded: Optional[Callable[[], ContextManager]],
                clock: Callable[[], float], budget_s: Optional[float], model: str,
                found: Optional[host_place.Reached]) -> None:
    budget = config.SHADOW_STEP_BUDGET_S if budget_s is None else budget_s
    placed = found.host if found is not None else None
    host = {"host": found.line(HOST_STEP, found.here)} if found is not None else {}
    refused = "" if placed else model_routes.refused(model_routes.current(), local_route(model), model)
    if refused:
        for item in todo:
            prior = _row(entry, item["finding"], LOCAL)
            _put(entry, prior, {"finding": item["finding"], "route": LOCAL, "model": model, **host,
                                **hosted_check.skipped(item["blocker"], refused), "attempts": (prior or {}).get("attempts", 0)})
        save()
        return
    if guarded is None:
        guarded = contextlib.nullcontext if placed is not None and placed.transport == "ssh" else _guarded
    started = clock()
    try:
        with guarded():
            checker = hosted_check.Checker(float("inf"), runner or local_runner(
                model, lambda: budget - (clock() - started), found.address if placed else None))
            for item in sorted(todo, key=lambda i: _row(entry, i["finding"], LOCAL) is not None):
                if clock() - started >= budget:
                    break
                prior = _row(entry, item["finding"], LOCAL)
                row = _local_row(checker, item, source)
                if prior is not None:
                    for k in ("calls", "cost_usd", "secs"):
                        row[k] = round(prior.get(k, 0) + row[k], 6)
                _put(entry, prior, {"finding": item["finding"], "route": LOCAL, "model": model, **host,
                                    **row, "attempts": (prior or {}).get("attempts", 0) + 1})
                save()
    except gpu_guard.NotQuiet as exc:
        for item in todo:
            if _row(entry, item["finding"], LOCAL) is None:
                _put(entry, None, {"finding": item["finding"], "route": LOCAL, "model": model, **host,
                                   **hosted_check.skipped(item["blocker"], f"{GPU_BUSY}: {exc}"),
                                   "attempts": 0})
        save()


def _guard_errors(entry: dict, save: Callable[[], None], work: Callable[[], None]) -> None:
    try:
        work()
    except Exception as exc:  # noqa: BLE001
        entry["error"] = f"{type(exc).__name__}: {exc}"[:300]
        save()


def step(record: dict, blockers: List[dict], save: Callable[[], None], lumo: Lumo,
         routes: Optional[tuple] = None) -> None:
    """Before a head's review posts: posts the Lumo check of each blocker
    with a hosted row, a board write and no model call, and keeps the rows
    under the record's shadow entry. Never raises: an error is kept as the
    entry's error, and nothing else in the record changes."""
    routes = config.SHADOW_CHECKERS if routes is None else routes
    seen = {i["finding"] for i in (record.get("hosted") or {}).get("items", []) if not i.get("standing")}
    todo = [b for b in blockers if b["finding"] in seen]
    if LUMO not in routes or not todo:
        return
    entry = record.setdefault("shadow", {"version": SHADOW_VERSION, "items": []})
    _guard_errors(entry, save, lambda: lumo_step(entry, todo, lumo, save))


def after_post(record: dict, source, save: Callable[[], None], lumo: Optional[Lumo] = None,
               routes: Optional[tuple] = None, **local) -> None:
    """After a head's review has posted: fills in its pending Lumo rows and
    checks its hosted rows' blockers on the local model. Never raises, and
    changes nothing in the record but its shadow entry."""
    routes = config.SHADOW_CHECKERS if routes is None else routes
    items = [i for i in (record.get("hosted") or {}).get("items", []) if not i.get("standing")]
    if not record.get("review") or not routes or not items:
        return
    entry = record.setdefault("shadow", {"version": SHADOW_VERSION, "items": []})

    def work() -> None:
        if LUMO in routes and lumo is not None:
            lumo_fill(entry, lumo, save)
        if LOCAL in routes:
            local_step(entry, items, source, save, **local)
    _guard_errors(entry, save, work)
