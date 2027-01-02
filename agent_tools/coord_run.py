"""coord restart (ADR-0206): the Stop hook's handoff, the detached run, the 10-minute sweep, the hold and the caps; stop and open as ADR-0180's."""

import os
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Callable, NamedTuple, Optional

from agent_tools import context_cost, coord, coord_checks, coord_save, lane_config, lane_open, lane_status, schedule_os
from agent_tools import start as start_cmd
from tasks import context_warn, coord_hold, dispatch_detach, hidden_console
from tasks.board import records_dir

STOP_WAIT_S = 60
PID_WAIT_S = 60
LIVE_S = 120
POLL_S = 5
TYPING_FOR_S = 600
DAY = timedelta(days=1)


class Env(NamedTuple):
    """The world a restart reads and acts on, each part replaceable by a fake."""
    readers: coord_checks.Readers
    digests: Callable
    pause: Callable
    tell: Callable
    fixed: Callable
    start: Callable = dispatch_detach.start
    kill: Callable = lane_open.stop
    open: Callable = lane_open.open_lane
    sleep: Callable = time.sleep
    now: Callable = lambda: datetime.now(timezone.utc)
    deliver: Optional[Callable] = None


CAUSES = (coord_save.AGAIN, "a message from the owner", "the save does not hold", "held", "min_turns", "max_per_day",
          "the fresh session's fixed context", *(name for name, _ in coord_checks.CONDITIONS))


def condition(why: str) -> str:
    """The refusal's condition as the log counts it: the first known cause its text names, else "other"."""
    return next((c for c in CAUSES if c in why), "other")


class Cause(NamedTuple):
    """What caused a log line: the trigger (run or sweep), the session's record (for its context tokens) and the
    confirm's time of the save it is about."""
    trigger: str
    record: dict
    confirmed_utc: Optional[str]


def _log(proj, rule, env: Env, cause: Cause, event: str, reason: str, **fields) -> None:
    coord_save.log(proj.name, rule.coordinator, event, cause.trigger, reason, cause.confirmed_utc,
                   coord_save.context_size(cause.record), lambda: _utc(env.now()), **fields)


def request_cause(trigger: str, request: dict) -> Cause:
    """The cause of a line about a request the sweep reads: the record the request names, which may be gone."""
    return Cause(trigger, coord_save.load_record(Path(request["record"])) if request.get("record") else {},
                 request.get("confirmed_utc"))


def release(proj, rule, env: Env, fresh: bool = False) -> str:
    """The held lines to the fresh session (fresh) or the old one; why they stay held, or ""."""
    try:
        return coord_hold.release(proj.name, rule.coordinator, env.deliver, fresh)
    except (TimeoutError, OSError) as exc:
        return str(exc)


def env_for(proj, rule, projects_file=None) -> Env:
    return Env(coord_checks.Readers(), coord.digests_for(proj, rule), coord.pause_for(proj),
               coord.tell_for(proj, projects_file), lambda text: fixed_tokens(proj, rule, text))


def path_of(proj, rule, kind: str) -> Path:
    """<records>/coord/<project>-<coordinator>-<kind>.json: restart (the request), hold, done (the restarts' times)."""
    return records_dir() / "coord" / f"{schedule_os.slug(proj.name)}-{schedule_os.slug(rule.coordinator)}-{kind}.json"


def _utc(when: datetime) -> str:
    return when.strftime("%Y-%m-%dT%H:%M:%SZ")


def _parse(text) -> Optional[datetime]:
    try:
        return datetime.strptime(str(text), "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def carried(proj, rule, save: dict) -> bool:
    """True when the done file names this save's confirm: a restart already carried this save out."""
    stamp = save.get("confirmed_utc")
    return bool(stamp) and coord_save.read_json(path_of(proj, rule, "done")).get("confirmed_utc") == stamp


def record_path(proj, rule) -> Path:
    return lane_open.record_path(proj, lane_status.lane_row(proj, rule.coordinator)[0])


def late_of(record: dict, save: dict) -> list:
    """The agents' lines that reached the old session after its save and that it did nothing with
    (coord_save.late_lines), [] when its transcript cannot be read (the save's check refuses it then)."""
    try:
        return coord_save.late_lines(coord_save.entries(coord_save.session_of(record)), save.get("after_uuid"))
    except coord_save.SaveError:
        return []


def start_text(proj, rule, save: dict, late=()) -> str:
    """coordination.restart.start_file with {coordinator} filled, the save's two lists, each question in full, and
    the agents' lines that came after the save (late), each whole."""
    named = rule.restart.start_file
    if not named:
        raise coord_checks.Unread("coordination.restart.start_file is not set")
    path = Path(named) if Path(named).is_absolute() else Path(proj.root) / named
    text = path.read_text(encoding="utf-8").replace("{coordinator}", rule.coordinator).rstrip()
    asks = "".join(f"\n- {q}" for q in save.get("questions") or []) or "\n- none"
    runs = "".join(f"\n- {r}" for r in save.get("running") or []) or "\n- none"
    lines = "".join(f"\n- {x}" for x in late)
    after = (f"\n\nAgents' lines that reached the last session after its save, which it did nothing with: act on "
             f"each as new.{lines}\n") if late else "\n"
    return (f"{text}\n\nOpen questions to the owner from the last session's save, each with its full text and context: "
            f"keep each open, do not act on the matter it asks about, do not send it again as new, and work on other "
            f"things meanwhile.{asks}\n\nRunning work from the save: resume watching each item.{runs}{after}")


def fixed_tokens(proj, rule, text: str) -> int:
    """The fresh session's fixed context (context-cost's role named as the coordinator, else `coordinator`, ADR-0145),
    its start text and its notes, in that count's estimated tokens; Unread when any of it cannot be read."""
    try:
        cfg, base, _ = context_cost.load_config(SimpleNamespace(config=None, project=proj.name, root=None))
        context_cost.check_config(cfg)
        roles = context_cost.measure(cfg, base)
        lines = roles.get(rule.coordinator) or roles.get("coordinator")
        notes = coord_save.notes_file(proj, start_cmd.config)
        extra = len(text.encode("utf-8")) + (notes.stat().st_size if notes else 0)
    except (context_cost.ContextCostError, start_cmd.StartError, OSError) as exc:
        raise coord_checks.Unread(str(exc)) from None
    if not lines or any(x.size is None for x in lines):
        raise coord_checks.Unread(f"context-cost has no readable role {rule.coordinator!r} or 'coordinator'")
    return context_cost.tokens(sum(x.size for x in lines) + extra, cfg.get("bytes_per_token", 4))


def capped(proj, rule, env: Env) -> Optional[datetime]:
    """The time a restart may run again while max_per_day restarts fall in the last day, else None."""
    return coord_save.cap_free_at(coord_save.read_json(path_of(proj, rule, "done")).get("utc"), env.now(),
                                  rule.restart.max_per_day)


def release_due(proj, rule, env: Env) -> str:
    """The held lines of a batch_now kind past batch_now_hold_min to the old session (coord_hold.release_due)."""
    try:
        return coord_hold.release_due(proj.name, rule.coordinator, env.deliver)
    except (TimeoutError, OSError) as exc:
        return str(exc)


def check(proj, rule, record: dict, save: dict, env: Env, seen: Optional[dict] = None) -> Optional[str]:
    """None when the restart may run: no hold, the save holds, the caps pass and no never-while condition holds; seen
    takes what the checks read for the log (coord_checks.never_while)."""
    cfg = rule.restart
    held = coord_save.read_json(path_of(proj, rule, "hold"))
    if held:
        return f"held ({held.get('why')}): a person runs `coord restart --clear-hold`"
    why = coord_save.holds(save, record, env.digests, env.pause)
    if why:
        return f"the save does not hold: {why}"
    turns = context_warn.advance(coord_save.session_of(record))[0]
    if turns < cfg.min_turns:
        return f"the session has {turns} turns, under min_turns {cfg.min_turns}"
    if not save.get("owner") and capped(proj, rule, env):
        return f"{cfg.max_per_day} restarts in the last day, max_per_day"
    try:
        size = env.fixed(start_text(proj, rule, save, late_of(record, save)))
    except (coord_checks.Unread, OSError) as exc:
        return f"the fresh session's fixed context cannot be read: {exc}"
    if size >= cfg.context_tokens:
        return f"the fresh session's fixed context and notes ({size:,} tokens) already pass {cfg.context_tokens:,}"
    return coord_checks.never_while(cfg, record, save, env.readers, seen)


def cleared_by_hand(save: dict, record: dict) -> bool:
    """True when the live session is another than the confirmed save's: a /clear by hand ended that session, so no
    refusal or retry can make the save hold and the request has nothing to carry out."""
    return bool(save.get("session_id") and record.get("session_id")) and save["session_id"] != record["session_id"]


def handoff(proj, rule, where: Path, save: dict, env: Env, me: Optional[int] = None) -> Optional[int]:
    """On a confirmed save that holds, the request and `coord restart --run` started outside the client's tree, through
    a middle process that exits at once; the run's pid, None when a request for this save is there, a restart already
    carried this save out or the save fails. A save on the owner's word lists this hook's own chain in the client's
    tree (me, default this process, and its ancestors under the recorded pid) as `wait_pids`, which the run waits
    out in place of the idle wait."""
    path = path_of(proj, rule, "restart")
    if (coord_save.read_json(path).get("confirmed_utc") == save.get("confirmed_utc") or not save.get("confirmed_utc")
            or carried(proj, rule, save)):
        return None
    if coord_save.holds(save, coord_save.load_record(where), env.digests, env.pause):
        return None
    request = {"confirmed_utc": save["confirmed_utc"], "record": str(where), "retries": 0}
    if save.get("owner"):
        record = coord_save.load_record(where)
        request["wait_pids"] = coord_checks.chain_of(record.get("pid"), os.getpid() if me is None else me, env.readers)
    coord_save.write_json(path, request)
    return _launch(proj, path, request, env)


def _launch(proj, path: Path, request: dict, env: Env) -> Optional[int]:
    argv = [sys.executable, "-m", "agent_tools", "coord", "restart", "--run", "--project", proj.name]
    child = {k: v for k, v in os.environ.items() if k != coord_save.RECORD_ENV}
    try:
        pid = env.start(argv, path.with_suffix(".log"), str(lane_open.REPO), child,
                        hidden_console.flags(new_group=True, breakaway=True), hidden_console.flags(new_group=True))
    except OSError as exc:
        coord_save.write_json(path, {**request, "refused": f"the run did not start: {exc}"})
        return None
    coord_save.write_json(path, {**request, "run_pid": pid, "run_start": env.readers.start_of(pid)})
    return pid


def resume_line(proj, record: dict, sid: str) -> str:
    section = lane_config.launch(proj)
    words = section.get("resume") or [*section.get("client", lane_open.DEFAULTS["client"]), "--resume", "{session}"]
    filled = [w.replace("{lane}", str(record.get("lane"))).replace("{model}", str(record.get("model")))
              .replace("{effort}", str(record.get("effort"))).replace("{session}", sid) for w in words]
    return " ".join(filled)


def _hold(proj, rule, env: Env, cause: Cause, why: str, **more) -> list:
    coord_save.write_json(path_of(proj, rule, "hold"), {"why": why, "utc": _utc(env.now()), **more})
    path_of(proj, rule, "restart").unlink(missing_ok=True)
    line = f"{rule.coordinator}: restart held: {why}" + (f"; resume the old session with: {more['resume']}"
                                                         if more.get("resume") else "")
    env.tell(f"coord-hold-{_utc(env.now())}", line + "; clear the hold with `coord restart --clear-hold`")
    _log(proj, rule, env, cause, "held", why, resume=more.get("resume"))
    left = release(proj, rule, env)
    return [line] + ([f"{rule.coordinator}: held lines wait: {left}"] if left else [])


def _wait_out(pids, env: Env) -> None:
    """Until none of pids (each [pid, start]: the Stop hook's chain) runs with its start time, at most STOP_WAIT_S; the
    tree check then names any still there."""
    listed = [p for p in pids or [] if isinstance(p, list) and len(p) == 2 and isinstance(p[0], int)]
    for _ in range(STOP_WAIT_S // POLL_S):
        if not any(env.readers.is_alive(pid) and env.readers.start_of(pid) == start for pid, start in listed):
            return
        env.sleep(POLL_S)


def _cleared(proj, rule, env: Env, cause: Cause, request: dict, save: dict, record: dict) -> list:
    """The request of a session cleared by hand dropped: one "cleared" line, the held lines out, nobody told."""
    path_of(proj, rule, "restart").unlink(missing_ok=True)
    _log(proj, rule, env, cause, "cleared", "cleared by hand: the live session is not the save's",
         retries=request.get("retries", 0), save_session=save.get("session_id"), live_session=record.get("session_id"))
    release(proj, rule, env)
    return []


def _replaced(proj, rule, request: dict) -> Optional[list]:
    if coord_save.read_json(path_of(proj, rule, "restart")).get("confirmed_utc") != request.get("confirmed_utc"):
        return [f"{rule.coordinator}: a newer save's request took this one's place"]
    return None


def _poll_typing(proj, rule, env: Env, cause: Cause, request: dict, save: dict, where: Path, why: str, seen: dict):
    """After a refusal for typing, every check read again each typing_poll_s for up to TYPING_FOR_S, counting no retry;
    (why, seen with polls, record, lines), lines set when a newer save's request or a /clear by hand ends the run."""
    cfg, polls, record = rule.restart, 0, None
    while why and condition(why) == "a person is typing" and polls < TYPING_FOR_S // cfg.typing_poll_s:
        env.sleep(cfg.typing_poll_s)
        polls += 1
        if _replaced(proj, rule, request):
            return why, seen, record, _replaced(proj, rule, request)
        record = coord_save.load_record(where)
        if cleared_by_hand(save, record):
            return why, seen, record, _cleared(proj, rule, env, cause, request, save, record)
        seen = {}
        why = check(proj, rule, record, save, env, seen)
    return why, {**seen, **({"polls": polls} if polls else {})}, record, None


def run(proj, rule, env: Env, trigger: str = "run") -> list:
    """The detached run (trigger "run"; the sweep's own call of it says "sweep"): waits coord_checks.first_wait since
    the confirm, reads every check again (the detached run polls a refusal for typing, _poll_typing), stops only the
    recorded pid with its start time, opens the fresh session once that pid no longer runs, and watches it start; a
    refusal marks the request (at max_per_day it drops the request and sends the held lines to the old session), a
    stop that does not take or a failed start sets the hold. A live session other than the save's (a /clear by hand)
    drops the request at once (_cleared). A save on the owner's word waits out only the Stop hook's chain (_wait_out)
    and reads and counts no max_per_day."""
    cfg, path = rule.restart, path_of(proj, rule, "restart")
    request = coord_save.read_json(path)
    if not request:
        return ["no restart request"]
    save_at = coord_save.save_path(proj.name, rule.coordinator)
    save = coord_save.read_json(save_at)
    confirmed = _parse(save.get("confirmed_utc"))
    where = Path(request.get("record") or record_path(proj, rule))
    if confirmed:
        _wait_out(request.get("wait_pids"), env) if save.get("owner") else env.sleep(max(0.0, (confirmed + timedelta(
            seconds=coord_checks.first_wait(cfg, coord_save.load_record(where), env.readers)) - env.now()).total_seconds()))
        if _replaced(proj, rule, request):
            return _replaced(proj, rule, request)
    record = coord_save.load_record(where)
    cause = Cause(trigger, record, save.get("confirmed_utc"))
    if confirmed and cleared_by_hand(save, record):
        return _cleared(proj, rule, env, cause, request, save, record)
    seen: dict = {}
    why = check(proj, rule, record, save, env, seen) if confirmed else "no confirmed save"
    if why and trigger == "run":
        why, seen, polled, ended = _poll_typing(proj, rule, env, cause, request, save, where, why, seen)
        if ended is not None:
            return ended
        record = polled or record
    if why:
        again = request.get("refused") == why and request.get("told") != why
        if again:
            env.tell(f"coord-refused-{request.get('confirmed_utc')}-{condition(why)}",
                     f"{rule.coordinator}: the restart was refused twice for the same reason: {why}")
        coord_save.write_json(path, {**request, "refused": why, "run_pid": None, **({"told": why} if again else {})})
        _log(proj, rule, env, cause, "refused", why, condition=condition(why), retries=request.get("retries", 0), **seen)
        if condition(why) == "max_per_day":
            path.unlink(missing_ok=True)
            left = release(proj, rule, env)
            return [f"{rule.coordinator}: restart refused: {why}; the request is dropped and the held lines sent"] + (
                [f"{rule.coordinator}: held lines wait: {left}"] if left else [])
        return [f"{rule.coordinator}: restart refused: {why}"]
    readers, sid = env.readers, record["session_id"]
    if lane_open.same_session(record, readers.is_alive, readers.start_of):
        env.kill(record["pid"])
        for _ in range(STOP_WAIT_S // POLL_S):
            if not lane_open.same_session(record, readers.is_alive, readers.start_of):
                break
            env.sleep(POLL_S)
        else:
            return _hold(proj, rule, env, cause,
                         f"pid {record['pid']} still runs {STOP_WAIT_S} s after the stop; nothing opened")
    resume = resume_line(proj, record, sid)
    coord_save.write_json(save_at, {**save, "resume": resume})
    text = path_of(proj, rule, "start").with_suffix(".txt")
    try:
        text.write_text(start_text(proj, rule, save, late_of(record, save)), encoding="utf-8")
        env.open(proj, rule.coordinator, record.get("model"), record.get("effort"), str(text), cwd=record.get("cwd"),
                 coord=True, wait=PID_WAIT_S)
    except (lane_open.LaneOpenError, coord_checks.Unread, *lane_open.ERRORS) as exc:
        return _hold(proj, rule, env, cause, f"the fresh session did not start: {exc}", session_id=sid, resume=resume)
    fresh = lane_open.read_record(where)
    if not isinstance(fresh.get("pid"), int):
        return _hold(proj, rule, env, cause, f"no pid in {where} within {PID_WAIT_S} s", session_id=sid, resume=resume)
    for _ in range(LIVE_S // POLL_S):
        if not lane_open.same_session(fresh, readers.is_alive, readers.start_of):
            return _hold(proj, rule, env, cause, f"the fresh session exited within {LIVE_S} s", session_id=sid,
                         resume=resume)
        env.sleep(POLL_S)
    done = path_of(proj, rule, "done")
    kept = [t for t in coord_save.read_json(done).get("utc") or [] if (_parse(t) or env.now()) > env.now() - DAY]
    counted = kept if save.get("owner") else [*kept, _utc(env.now())]
    coord_save.write_json(done, {"utc": counted, "confirmed_utc": save["confirmed_utc"]})
    path.unlink(missing_ok=True)
    _log(proj, rule, env, cause, "restarted", "the save held and every check passed", pid=fresh["pid"], **seen)
    left = release(proj, rule, env, fresh=True)
    return [f"{rule.coordinator}: restarted; session pid {fresh['pid']}; the old one resumes with: {resume}"] + (
        [f"{rule.coordinator}: held lines wait for the fresh session: {left}"] if left else [])


def sweep(proj, rule, env: Env) -> list:
    """The 10-minute sweep: retries a refused request while its save holds, at most max_retries times, and carries out
    a request whose run died before it refused, counting no retry, or a confirmed save whose handoff never ran; a save
    a restart already carried out (the done file's confirmed_utc) is not run again; past the size with no such save it
    tells a person once per crossing and stops nothing. Held lines of a batch_now kind that waited batch_now_hold_min
    go to the old session first (release_due)."""
    cfg, path = rule.restart, path_of(proj, rule, "restart")
    if coord_save.read_json(path_of(proj, rule, "hold")):
        left = release(proj, rule, env)
        return [f"{rule.coordinator}: held; a person runs `coord restart --clear-hold`"] + (
            [f"{rule.coordinator}: held lines wait: {left}"] if left else [])
    shut = coord_hold.window(proj.name, rule.coordinator)
    if shut.get("session_id"):
        try:
            now_sid = coord_save.load_record(record_path(proj, rule)).get("session_id")
        except lane_open.ERRORS:
            now_sid = None
        if now_sid and now_sid != shut["session_id"]:
            release(proj, rule, env, fresh=True)
        else:
            release_due(proj, rule, env)
    request, save_at = coord_save.read_json(path), coord_save.save_path(proj.name, rule.coordinator)
    save = coord_save.read_json(save_at)
    if request:
        pid = request.get("run_pid")
        if isinstance(pid, int) and env.readers.is_alive(pid) and env.readers.start_of(pid) == request.get("run_start"):
            return [f"{rule.coordinator}: a restart run is on (pid {pid})"]
        if not request.get("refused"):
            return run(proj, rule, env, "sweep")
        if request.get("retries", 0) >= cfg.max_retries:
            path.unlink(missing_ok=True)
            env.tell(f"coord-retries-{request.get('confirmed_utc')}", f"{rule.coordinator}: the restart was refused "
                     f"{cfg.max_retries + 1} times and is dropped: {request.get('refused')}")
            _log(proj, rule, env, request_cause("sweep", request), "dropped", str(request.get("refused")),
                 condition=condition(str(request.get("refused"))), retries=request.get("retries", 0))
            left = release(proj, rule, env)
            return [f"{rule.coordinator}: request dropped after {cfg.max_retries} retries"] + (
                [f"{rule.coordinator}: held lines wait: {left}"] if left else [])
        coord_save.write_json(path, {**request, "retries": request.get("retries", 0) + 1})
        _log(proj, rule, env, request_cause("sweep", request), "retry", str(request.get("refused")),
             retries=request.get("retries", 0) + 1)
        return run(proj, rule, env, "sweep")
    try:
        where = record_path(proj, rule)
    except lane_open.ERRORS as exc:
        return [f"{rule.coordinator}: the record cannot be found: {exc}"]
    record = coord_save.load_record(where)
    confirmed = _parse(save.get("confirmed_utc"))
    if confirmed and not coord_save.holds(save, record, env.digests, env.pause):
        if carried(proj, rule, save):
            return [f"{rule.coordinator}: the save confirmed {save['confirmed_utc']} was restarted already; "
                    "it waits for a new save"]
        if env.now() - confirmed < timedelta(seconds=coord_checks.first_wait(cfg, record, env.readers)):
            return [f"{rule.coordinator}: a confirmed save waits for its handoff"]
        coord_save.write_json(path, {"confirmed_utc": save["confirmed_utc"], "record": str(where), "retries": 0})
        return run(proj, rule, env, "sweep")
    try:
        size = context_warn.advance(coord_save.session_of(record))[2]["size"]
    except coord_save.SaveError as exc:
        return [f"{rule.coordinator}: nothing to do: {exc}"]
    if size < cfg.context_tokens:
        if save.get("sweep_told"):
            coord_save.write_json(save_at, {**save, "sweep_told": False})
        return [f"{rule.coordinator}: under the size"]
    if not save.get("sweep_told") and env.tell(f"coord-sweep-{record.get('session_id')}-{_utc(env.now())}",
                                               f"{rule.coordinator} is past {cfg.context_tokens:,} tokens and holds "
                                               "no confirmed save: nothing is restarted"):
        coord_save.write_json(save_at, {**save, "session_id": save.get("session_id") or record.get("session_id"),
                                        "sweep_told": True})
    return [f"{rule.coordinator}: past the size with no confirmed save; nothing stopped"]


def main(args, load=None, env: Optional[Env] = None) -> int:
    """coord restart [--run | --clear-hold | --install]: 0 done, 2 refused or not read."""
    from agent_tools import review
    from tasks import job_install

    try:
        proj = (load or review.project)(args.project)
        if args.install:
            return job_install.command("coord restart", proj.name, args.apply, getattr(args, "os", None))
        rule = coord.rule_of(proj)
        if rule.restart is None:
            raise coord_save.SaveError(f"project {proj.name!r} sets no coordination.restart: nothing restarts")
        if args.clear_hold:
            path_of(proj, rule, "hold").unlink(missing_ok=True)
            lines = [f"{rule.coordinator}: hold cleared"]
        else:
            env = env or env_for(proj, rule)
            lines = run(proj, rule, env) if args.run else sweep(proj, rule, env)
    except (coord_save.SaveError, coord_checks.Unread, *lane_open.ERRORS) as exc:
        print(f"coord restart: {exc}", file=sys.stderr)
        return 2
    if lines:
        print(chr(10).join(lines))
    return 0
