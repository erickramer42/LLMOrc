"""Long local runs queued as roadmap items with a `run`, started detached one per resource and told by plain code, so no paid model waits on them."""

import json
import os
import re
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, List, Optional, Tuple

from agent_tools import hosts, lane_status, roadmap
from tasks import (
    dispatch_config,
    dispatch_detach,
    dispatch_notify,
    hidden_console,
    pr_notify,
    pr_service,
    run_queue_host,
)
from tasks.board import Board
from tasks.projects import ProjectError, load_project

LANE = "run-queue"
RESOURCE = "gpu"
STOP_EXIT = 75
GRACE_S = 300.0
STOP_VAR, RESUME_VAR, ITEM_VAR = "RUN_QUEUE_STOP_FILE", "RUN_QUEUE_RESUME", "RUN_QUEUE_ITEM"
RUNNING, SUCCEEDED, FAILED, STOPPED, GONE = "running", "succeeded", "failed", "stopped", "gone"
NOT_STARTED = "not started: "
REPORTED = (SUCCEEDED, FAILED, GONE)
REPO_ROOT = Path(__file__).resolve().parents[1]
NUMBERED = re.compile(r"^(?P<stem>.+)\.(?P<n>\d+)\.json$")
Notify = Callable[[str, str], str]


class Refused(Exception):
    """A `retry` the item's state does not allow; the text is the reason."""


def runs_dir(board: Board, project: str) -> Path:
    return board.dir.parent / "run_queue" / project


def stop_path(board: Board, project: str, resource: str) -> Path:
    return runs_dir(board, project) / f"stop-{resource}"


def _stem(key: str) -> str:
    return re.sub(r"[^\w.-]", "_", key)


def stamp(now: datetime) -> str:
    return now.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _moment(text: str) -> datetime:
    return datetime.strptime(text, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)


def _write(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    part = path.with_name(path.name + ".part")
    part.write_text(json.dumps(data, indent=1), encoding="utf-8")
    os.replace(part, path)


def _read(path: Path) -> Optional[dict]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def end_path(record: Path) -> Path:
    return record.with_suffix(".end.json")


def retry_path(record: Path) -> Path:
    return record.with_suffix(".retry.json")


def _attempt(path: Path, n: int) -> Optional[dict]:
    rec = _read(path)
    if rec is None:
        return None
    return {**rec, "n": n, "path": path, "end": _read(end_path(path)), "retried": retry_path(path).is_file()}


def attempts(where: Path, key: str) -> List[dict]:
    """The item's attempts, oldest first: its start record with `path`, its `end` record when the run wrote one, and `retried`
    when `retry` let it start again."""
    found = []
    for path in where.glob(f"{_stem(key)}.*.json") if where.is_dir() else []:
        named = NUMBERED.match(path.name)
        att = _attempt(path, int(named["n"])) if named and named["stem"] == _stem(key) else None
        if att is not None:
            found.append(att)
    return sorted(found, key=lambda a: a["n"])


def outcome(att: dict, now: datetime, alive: Callable[[int], bool], denied: Callable[[int], bool] = lane_status.denied) -> str:
    """running while its process lives (or has had GRACE_S to be recorded), else the kind its end record says, else gone. A
    process Windows denies this caller reads as not alive, but something holds its pid: it is running."""
    if att["end"]:
        return att["end"]["kind"]
    if att.get("pid") is None:
        return RUNNING if (now - _moment(att["started_utc"])).total_seconds() < GRACE_S else GONE
    return RUNNING if alive(att["pid"]) or denied(att["pid"]) else GONE


def latest(root: Path) -> Tuple[List[dict], List[Path]]:
    """The last attempt of each item of every project folder under `root` (the state folder's run_queue), each with its project
    as `project`, whether or not its roadmap line still carries the run; and the start records that cannot be read."""
    found, unreadable = [], []
    for folder in sorted(p for p in root.iterdir() if p.is_dir()) if root.is_dir() else []:
        last: dict = {}
        for path in folder.glob("*.json"):
            named = NUMBERED.match(path.name)
            if named and int(named["n"]) >= last.get(named["stem"], (0, path))[0]:
                last[named["stem"]] = (int(named["n"]), path)
        for n, path in last.values():
            att = _attempt(path, n)
            if att is None:
                unreadable.append(path)
            else:
                found.append({**att, "project": folder.name})
    return found, unreadable


def busy_resources(board: Board, now: datetime, alive: Callable[[int], bool], denied: Callable[[int], bool]) -> set:
    """The resources a run holds now, read from the start records of every project under the state folder: the last attempt of each
    item, whether or not its roadmap line still carries the run."""
    atts, _ = latest(board.dir.parent / "run_queue")
    return {att.get("resource") or RESOURCE for att in atts if outcome(att, now, alive, denied) == RUNNING}


def spec(item) -> Optional[dict]:
    """The item's run spec with its defaults, or None when the item carries none or a malformed one."""
    run = item.get("run") if isinstance(item, dict) else None
    if not isinstance(run, dict) or roadmap.run_problems(run):
        return None
    return {"cmd": run["cmd"], "resource": run.get("resource") or RESOURCE, "not_before": run.get("not_before"),
            "cwd": run.get("cwd")}


def wait_reason(item: dict, items: list, mine: List[dict], now: datetime, today: str, alive: Callable[[int], bool],
                denied: Callable[[int], bool] = lane_status.denied) -> Optional[str]:
    """Why an item does not start now (None when it may): not open, already run (a stopped run, or a failed or gone one `retry`
    let start again, is the one that runs again), a gate that is shut, or its not-before time ahead."""
    last = outcome(mine[-1], now, alive, denied) if mine else None
    if item.get("state") != "open":
        return f"{item.get('state')}"
    if last not in (None, STOPPED) and not mine[-1]["retried"]:
        return f"ran: {last}"
    why = roadmap.gate_reason(item, items, today)
    if why:
        return why
    before = spec(item)["not_before"]
    if before and now < _moment(before):
        return f"waits for {before}"
    return None


def _notifier(board: Board, project: str) -> Notify:
    try:
        return dispatch_notify.notifier(dispatch_config.load(project), board)
    except dispatch_config.DispatchError:
        return lambda key, text: pr_notify.note(board, project, key, text)


def _launch(argv: List[str], log: Path, cwd: str, env: dict) -> int:
    log.parent.mkdir(parents=True, exist_ok=True)
    return dispatch_detach.start(argv, log, cwd, env, hidden_console.flags(new_group=True, breakaway=True),
                                 hidden_console.flags(new_group=True))


def _minutes(att: dict) -> int:
    ended = att["end"].get("ended_utc") or att["started_utc"]
    return max(0, round((_moment(ended) - _moment(att["started_utc"])).total_seconds() / 60))


def report_text(project: str, att: dict, kind: str) -> str:
    head = f"run-queue {project}: {att['item']}"
    again = f"; to run it again: python -m tasks run-queue retry {att['item']} --project {project}"
    if kind == SUCCEEDED:
        return f"{head} succeeded after {_minutes(att)} min; log {att['log']}"
    if kind == FAILED:
        note = f"; {att['end']['note']}" if att["end"].get("note") else ""
        return f"{head} failed (exit {att['end'].get('exit')}{note}) after {_minutes(att)} min; log {att['log']}{again}"
    return f"{head} ended with no end record, its process {att.get('pid')} is gone; log {att['log']}{again}"


def _head(root: Path) -> str:
    code, out = lane_status._git(root, ["rev-parse", "HEAD"])
    return out.strip() if code == 0 else ""


def _settled(cfg, item: dict, last: dict, kind: str) -> List[str]:
    """The roadmap move of an ended run: done on success, back to open otherwise."""
    if item.get("state") != "doing" or item.get("lane") != LANE or kind == RUNNING:
        return []
    try:
        roadmap.settle_run(cfg, item["id"], "done" if kind == SUCCEEDED else "open", LANE,
                           _head(cfg.root) if kind == SUCCEEDED else "")
    except roadmap.RoadmapError as exc:
        return [f"run-queue: {item['id']} ended {kind} but the roadmap kept it: {exc}"]
    return []


def _settle_and_report(board: Board, project: str, cfg, items: list, where: Path, now: datetime,
                       alive: Callable[[int], bool], denied: Callable[[int], bool], notify: Notify) -> List[str]:
    """Each run's end recorded (a process gone with no end record gets one) and moved on the roadmap, and one line sent for each
    run that succeeded, failed or is gone; a line that cannot be sent is tried again by the next pass."""
    lines: List[str] = []
    for item in sorted((i for i in items if spec(i)), key=lambda i: i["rank"]):
        mine = attempts(where, item["id"])
        for at, att in enumerate(mine):
            kind = outcome(att, now, alive, denied)
            if kind == GONE and not att["end"]:
                att["end"] = {"kind": GONE, "exit": None, "ended_utc": stamp(now)}
                _write(end_path(att["path"]), att["end"])
            if at == len(mine) - 1:
                lines += _settled(cfg, item, att, kind)
            key = f"run-queue {project} {item['id']} #{att['n']} {kind}"
            if kind in REPORTED and not pr_notify.told(board, project, key):
                said = notify(key, report_text(project, att, kind))
                lines += [said] if said else []
    return lines


def _ran(att: dict) -> bool:
    """Whether the attempt's command began: not one that ended before it (no free place, a host's lock held)."""
    return not str((att["end"] or {}).get("note") or "").startswith(NOT_STARTED)


def _start(board: Board, project: str, cfg, item: dict, mine: List[dict], now: datetime,
           launch: Callable[[List[str], Path, str, dict], int], host: Optional[hosts.Host] = None) -> str:
    """The item's next attempt recorded and started detached; on a hosts.json host, the record keeps the host and the
    project root's head, the one an ssh host is sent."""
    run, where = spec(item), runs_dir(board, project)
    n = (mine[-1]["n"] + 1) if mine else 1
    path, log = where / f"{_stem(item['id'])}.{n}.json", where / f"{_stem(item['id'])}.{n}.log"
    cwd = str((cfg.root / run["cwd"]) if run["cwd"] else cfg.root)
    head = _head(cfg.root) if host is not None else ""
    if host is not None and not head:
        return f"run-queue {project}: {item['id']} {NOT_STARTED}the head of {cfg.root} cannot be read to send to {host.name}"
    try:
        roadmap.settle_run(cfg, item["id"], "doing", LANE)
    except roadmap.RoadmapError as exc:
        return f"run-queue {project}: {item['id']} {NOT_STARTED}{exc}"
    rec = {"item": item["id"], "resource": run["resource"], "cmd": run["cmd"], "cwd": cwd, "pid": None,
           "started_utc": stamp(now), "log": str(log), "stop_file": str(stop_path(board, project, run["resource"])),
           "resume": any(map(_ran, mine))}
    if host is not None:
        rec.update(host=run_queue_host.snapshot(host, project, head), head=head, root=str(cfg.root),
                   host_cwd=run["cwd"] or "")
    _write(path, rec)
    argv = [sys.executable, "-m", "tasks", "run-queue", "exec", "--project", project, "--record", str(path)]
    try:
        rec["pid"] = launch(argv, log, str(REPO_ROOT), dict(os.environ))
    except OSError as exc:
        _write(end_path(path), {"kind": FAILED, "exit": None, "ended_utc": stamp(now), "note": f"{NOT_STARTED}{exc}"})
        return f"run-queue {project}: {item['id']} did not start ({exc}); it is reported failed"
    _write(path, rec)
    at = f" at {head[:7]}" if host is not None and host.transport == "ssh" else ""
    return f"run-queue {project}: started {item['id']} on {run['resource']}{at} (pid {rec['pid']}{', resumed' if rec['resume'] else ''})"


def filed_hosts() -> Tuple[list, str]:
    """hosts.json's hosts, and why the file cannot be used (empty when it can or is not there)."""
    try:
        return hosts.load(hosts.hosts_path()), ""
    except hosts.HostsError as exc:
        return [], str(exc)


def pass_lock(board: Board) -> Path:
    """One lock for every project's pass, so two projects sharing the state folder never start a run together."""
    return board.dir.parent / "run_queue" / "pass.lock"


def pass_once(board: Board, project: str, now: Optional[datetime] = None, alive: Callable[[int], bool] = lane_status.alive,
              launch: Callable[[List[str], Path, str, dict], int] = _launch, notify: Optional[Notify] = None,
              today: Optional[str] = None, denied: Callable[[int], bool] = lane_status.denied,
              probe: Callable = run_queue_host.probe) -> List[str]:
    """One pass over the project's queued runs: each end settled and told, then the next run of each free resource started. A
    resource is busy while any project's run of the state folder holds it, read from the start records. A resource that names
    a hosts.json host starts its run there only when the host admits it now (run_queue_host.wait_reason) and, over ssh,
    answers `probe`; else the run waits, with one line, and never comes to this machine. While hosts.json cannot be used no
    run starts. A project that is not in projects.json, has no roadmap block or no run item says nothing."""
    try:
        cfg = roadmap.config(load_project(project))
    except (ProjectError, roadmap.RoadmapError):
        return []
    where, now = runs_dir(board, project), now or datetime.now(timezone.utc)
    try:
        with pr_service.lock(pass_lock(board)):
            items = roadmap.read(cfg.file)
            if not any(spec(i) for i in items):
                return []
            lines = _settle_and_report(board, project, cfg, items, where, now, alive, denied, notify or _notifier(board, project))
            items = roadmap.read(cfg.file)
            runs = sorted((i for i in items if spec(i)), key=lambda i: i["rank"])
            today = today or roadmap.local_day()
            mine = {i["id"]: attempts(where, i["id"]) for i in runs}
            busy = busy_resources(board, now, alive, denied)
            filed, unread = filed_hosts()
            for resource in sorted({spec(i)["resource"] for i in runs} - busy):
                if stop_path(board, project, resource).exists():
                    continue
                first = next((i for i in runs if spec(i)["resource"] == resource
                              and wait_reason(i, items, mine[i["id"]], now, today, alive, denied) is None), None)
                if first is None:
                    continue
                if unread:
                    return lines + [f"run-queue {project}: no run starts while hosts.json cannot be used: {unread}"]
                host = run_queue_host.named(filed, resource)
                why = (run_queue_host.wait_reason(host, spec(first)["cwd"], dict(os.environ))
                       or probe(host, dict(os.environ))) if host is not None else ""
                lines.append(f"run-queue {project}: {first['id']} waits: {why}" if why
                             else _start(board, project, cfg, first, mine[first["id"]], now, launch, host))
            return lines
    except pr_service.Busy:
        return [f"run-queue {project}: another pass is running"]
    except roadmap.RoadmapError as exc:
        return [f"run-queue {project}: {exc}"]


def step(board: Board, project: str, **kw) -> List[str]:
    """pass_once as the scheduled pass calls it: a project or file it cannot read says one line and never stops the pass."""
    try:
        return pass_once(board, project, **kw)
    except (ProjectError, OSError, ValueError) as exc:
        return [f"run-queue {project}: {exc}"]


def stop(board: Board, project: str, resource: str = RESOURCE) -> str:
    """Asks the resource's run to end at its next safe point (it sees the stop file and exits STOP_EXIT), and starts no run on the
    resource until `resume`."""
    path = stop_path(board, project, resource)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("stop\n", encoding="utf-8")
    return f"run-queue {project}: stop asked on {resource}; its run ends at its next safe point and starts again in its place after resume"


def resume(board: Board, project: str, resource: str = RESOURCE) -> str:
    stop_path(board, project, resource).unlink(missing_ok=True)
    return f"run-queue {project}: {resource} may start runs again"


def retry(board: Board, project: str, key: str, now: Optional[datetime] = None, alive: Callable[[int], bool] = lane_status.alive,
          denied: Callable[[int], bool] = lane_status.denied) -> str:
    """Lets an open item whose last run failed or is gone start again in its place as a resumed run; any other item is refused
    with the reason. The next pass starts it; nothing retries on its own."""
    cfg, now = roadmap.config(load_project(project)), now or datetime.now(timezone.utc)
    try:
        with pr_service.lock(pass_lock(board)):
            item = next((i for i in roadmap.read(cfg.file) if i["id"] == key), None)
            mine = attempts(runs_dir(board, project), key) if item else []
            last = outcome(mine[-1], now, alive, denied) if mine else None
            if item is None or not spec(item):
                raise Refused(f"{key} is not a run item of {project}")
            if item.get("state") != "open":
                raise Refused(f"{key} is {item.get('state')}, not open")
            if last not in (FAILED, GONE):
                raise Refused(f"{key} has {'not run yet' if last is None else 'a last run that is ' + last}; only a failed or gone run retries")
            if mine[-1]["retried"]:
                raise Refused(f"{key} was already retried and waits for its next pass")
            _write(retry_path(mine[-1]["path"]), {"retried_utc": stamp(now), "after": last})
    except pr_service.Busy:
        raise Refused("another pass is running; try again") from None
    return f"run-queue {project}: {key} starts again in its place as a resumed run at the next pass (its last run {last})"


def status(board: Board, project: str, now: Optional[datetime] = None, alive: Callable[[int], bool] = lane_status.alive,
           today: Optional[str] = None, denied: Callable[[int], bool] = lane_status.denied) -> List[str]:
    """One line per run item in queue order: running, waiting with the reason, or its last outcome."""
    cfg = roadmap.config(load_project(project))
    items, now = roadmap.read(cfg.file), now or datetime.now(timezone.utc)
    where, out = runs_dir(board, project), []
    filed, unread = filed_hosts()
    for item in sorted((i for i in items if spec(i)), key=lambda i: i["rank"]):
        mine, run = attempts(where, item["id"]), spec(item)
        last = outcome(mine[-1], now, alive, denied) if mine else None
        why = wait_reason(item, items, mine, now, today or roadmap.local_day(), alive, denied)
        held = " (stop asked)" if stop_path(board, project, run["resource"]).exists() else ""
        if why is None and last != RUNNING:
            host = run_queue_host.named(filed, run["resource"])
            host_why = "hosts.json cannot be used" if unread else (
                run_queue_host.wait_reason(host, run["cwd"], dict(os.environ)) if host is not None else "")
            why = f"waits: {host_why}" if host_why else None
        state = last if last == RUNNING else ("next" if why is None else why)
        out.append(f"{item['rank']:>3} {item['id']}  {run['resource']}  {state}{held}")
    return out


def execute(record: Path, run: Callable = subprocess.run, now: Callable[[], datetime] = lambda: datetime.now(timezone.utc),
            take: Callable = run_queue_host.take, remote: Callable = run_queue_host.run_remote) -> int:
    """Runs the record's command to its end and writes the end record: succeeded on exit 0, stopped on STOP_EXIT while the stop
    file exists (the run asked to stop at a safe point), failed otherwise. The command sees the stop file's path, whether it
    resumes an earlier attempt, and its item. A run placed on a hosts.json host holds one of its places throughout, and runs
    there over ssh for an ssh host (run_queue_host.run_remote); a place not free, or an ssh host that took nothing, ends it
    stopped before it began, so the next pass starts it again."""
    rec = _read(record) or {}
    env = {**os.environ, STOP_VAR: rec.get("stop_file", ""), RESUME_VAR: "1" if rec.get("resume") else "0", ITEM_VAR: rec.get("item", "")}
    placed = rec.get("host") if isinstance(rec.get("host"), dict) else None
    place = take(placed, rec.get("cwd") or str(REPO_ROOT), env) if placed else None
    if placed and place is None:
        _write(end_path(record), {"kind": STOPPED, "exit": None, "ended_utc": stamp(now()),
                                  "note": f"{NOT_STARTED}places {placed.get('max_jobs')}/{placed.get('max_jobs')} on {placed.get('name')} taken"})
        return STOP_EXIT
    try:
        if placed and placed.get("transport") == "ssh":
            ran = remote(rec, record, env)
        else:
            ran = run_queue_host.Ran(run(rec["cmd"], shell=True, cwd=rec["cwd"], env=env).returncode)
    except (OSError, KeyError) as exc:
        _write(end_path(record), {"kind": FAILED, "exit": None, "ended_utc": stamp(now()), "note": str(exc)})
        return 1
    finally:
        if place is not None:
            place.drop()
    code = ran.code
    if code is None:
        kind, note = (STOPPED, NOT_STARTED + ran.note) if ran.again else (FAILED, ran.note)
        _write(end_path(record), {"kind": kind, "exit": None, "ended_utc": stamp(now()), "note": note})
        return STOP_EXIT if ran.again else 1
    stopped = code == STOP_EXIT and Path(rec.get("stop_file", "")).is_file()
    kind = SUCCEEDED if code == 0 else STOPPED if stopped else FAILED
    _write(end_path(record), {"kind": kind, "exit": code, "ended_utc": stamp(now()), **({"note": ran.note} if ran.note else {})})
    return code


def main(args, board: Optional[Board] = None) -> int:
    board = board or Board()
    try:
        load_project(args.project)
        if args.action == "exec":
            code = execute(Path(args.record))
            step(board, args.project)
            return code
        if args.action == "stop":
            print(stop(board, args.project, args.resource))
        elif args.action == "resume":
            print(resume(board, args.project, args.resource))
            print("\n".join(step(board, args.project)))
        elif args.action == "retry":
            if not args.item:
                raise Refused("retry needs the item: run-queue retry <item> --project <name>")
            print(retry(board, args.project, args.item))
            print("\n".join(step(board, args.project)))
        elif args.action == "status":
            print("\n".join(status(board, args.project)) or "no run items")
        else:
            lines = step(board, args.project)
            print("\n".join(lines))
            return 1 if any(" error" in line for line in lines) else 0
    except (ProjectError, roadmap.RoadmapError, OSError, Refused) as exc:
        print(f"run-queue: {exc}", file=sys.stderr)
        return 1
    return 0


def add_parser(sub) -> None:
    rq = sub.add_parser("run-queue", help="Long local runs queued as roadmap items with a run: pass (start the next run of each free "
                        "resource, tell the ends), status, stop (a run ends at its next safe point), resume, retry <item> (a failed "
                        "or gone run starts again in its place); the run itself is started by pass, detached, and `exec` is how it runs")
    rq.add_argument("action", choices=("pass", "status", "stop", "resume", "retry", "exec"))
    rq.add_argument("item", nargs="?", help="retry: the roadmap item")
    rq.add_argument("--project", required=True)
    rq.add_argument("--resource", default=RESOURCE, help="stop, resume: the resource (default gpu)")
    rq.add_argument("--record", help="exec: the run's record file")
