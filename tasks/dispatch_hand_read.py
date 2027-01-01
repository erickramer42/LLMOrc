"""A headless hand-check read beside the coordinator's, sealed until the coordinator's findings for the head are recorded (M-86, ADR-0202); with dispatch.headless_check its clean read counts as a non-safety pull request's hand check (M-89, ADR-0210)."""

import hashlib
import json
import os
import random
import re
import subprocess
import threading
import time
from datetime import datetime, timedelta
from pathlib import Path
from typing import Callable, Dict, List, NamedTuple, Optional, Tuple

from tasks import (
    client_adapter,
    dispatch_env,
    dispatch_preread,
    dispatch_safety_read,
    dispatch_state,
    job_guard,
    replace_retry,
    routes,
)
from tasks.dispatch_config import Config, DispatchError, HandRead

FOLDER = "hand_reads"
PASSES, MISSES = "passes", "misses"
KEY = "headless_check"
PASS, HOLD, OFF = "passed", "held", "off"
SERIOUS, MINOR, FALSE = "serious", "minor", "false"
MAX_FINDINGS = 20
DIFF_CHARS = 120000
CLAIM_WAIT_S = 5.0
FULL_SHA = re.compile(r"[0-9a-f]{40}")
RUNNING, DONE, FAILED, SKIPPED = "running", "done", "failed", "skipped"
ACTIONS = ("hand-read", "hand-read-record", "hand-read-show", "hand-read-report", "hand-read-miss")
OPEN = dispatch_preread.OPEN
BRIEF = """\
You are a second reader of pull request #{pr} (branch {branch} at {head}), reading it as a person's hand check would,
before that hand check. You did not write this code and you do not see the person's findings.
You are in the pull request's worktree with read-only tools (Read, Glob, Grep): read the code around each change, not the
diff alone, and read every changed doc claim against the code.
Report each defect this change brings in and each changed doc claim the code does not bear out, the most serious first, at
most {most}. Leave out style, taste and lines the change did not touch.
Each finding names the file (its path from the worktree root), the line as the file stands at this head, the claim in a
sentence, the fix, and its severity: "serious" when it holds against the code and, shipped, gives a wrong result, loses
work, stops a run or opens a permission; "minor" for the rest (a test that does not test what it says, wording, a docs claim).
Answer with one JSON object and nothing else: {{"findings": [{{"file": "path/to/file.py", "line": 12, "claim": "...",
"fix": "...", "severity": "serious"}}]}}, an empty list when you find nothing.
{repro}
The hand-check packet (`round --pr`):
{packet}

Task:
{task}

Diff against {trunk}:
{diff}"""
REPRO_BRIEF = """
When a small test can show a defect you suspect, you may add "repro" to that finding: {{"path": "tests/test_x.py", "text":
"<the whole file>", "command": "<one command, run from the worktree root>"}}. After you answer, each such test is written as
a new file into a fresh worktree at this head (a path the head already has is refused) and its command is run there with no
network, at most {most} of them in the order of the findings. A command must start with one of: {allow}. Write the test so that
it fails on an assertion at this head only when the defect is real. A failing test supports its finding; a passing, broken
or refused one takes nothing away, so keep the finding either way, and add no repro where no small test shows the defect.
"""
Client = dispatch_preread.Client
Packet = Callable[[Config, int], str]
Notify = Callable[[str, str], str]


def reads_dir(cfg: Config, pr: int) -> Path:
    return cfg.state_dir / FOLDER / f"pr-{pr}"


def read_path(cfg: Config, pr: int, head: str) -> Path:
    """The headless read's record at a head: the sealed one."""
    return reads_dir(cfg, pr) / f"{head[:12]}.json"


def coordinator_path(cfg: Config, pr: int, head: str) -> Path:
    """The coordinator's findings at a head, whose record lifts the seal."""
    return reads_dir(cfg, pr) / f"{head[:12]}.coordinator.json"


def run_dir(cfg: Config, pr: int, head: str) -> Path:
    return reads_dir(cfg, pr) / f"{head[:12]}.run"


def _write(path: Path, obj: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    tmp.write_text(json.dumps(obj, indent=1, sort_keys=True), encoding="utf-8")
    replace_retry.replace(tmp, path)


def _load(path: Path) -> dict:
    try:
        got = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return got if isinstance(got, dict) else {}


def _claim(path: Path, obj: dict) -> bool:
    """A new file by an exclusive create: False when the file exists, so two starters never read one head."""
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0), 0o644)
    except FileExistsError:
        return False
    with os.fdopen(fd, "wb") as out:
        out.write(json.dumps(obj, indent=1, sort_keys=True).encode("utf-8"))
    return True


def records(cfg: Config) -> List[Tuple[dict, dict]]:
    """(headless read, coordinator's record) of each head with either, the oldest read first; {} for the one missing."""
    heads: Dict[Tuple[int, str], List[dict]] = {}
    for path in sorted((cfg.state_dir / FOLDER).glob("pr-*/*.json")):
        got = _load(path)
        if not (isinstance(got.get("pr"), int) and FULL_SHA.fullmatch(str(got.get("head")))):
            continue
        slot = heads.setdefault((got["pr"], got["head"]), [{}, {}])
        slot[1 if path.name.endswith(".coordinator.json") else 0] = got
    out = [(a, b) for a, b in heads.values()]
    return sorted(out, key=lambda ab: str((ab[0] or ab[1]).get("at")))


def outside(read_: dict) -> bool:
    """Whether a headless read was made past the sample (hand_read.after_sample): it counts in none of M-86's numbers."""
    return bool(read_.get("outside_sample"))


def _cost(read_: dict) -> float:
    return float(read_.get("cost") or 0.0) + float(read_.get("earlier_cost") or 0.0)


def spent(cfg: Config) -> float:
    """What the sample's headless reads cost in all, a failed one retried included; the reads past the sample are not in it."""
    return sum(_cost(r) for r, _ in records(cfg) if not outside(r))


def weekly_spent(cfg: Config, now: Optional[datetime] = None) -> float:
    """What the reads past the sample cost in the last 7 days, by the time each began."""
    since = (now or datetime.now().astimezone()) - timedelta(days=7)
    return sum(_cost(r) for r, _ in records(cfg) if outside(r) and r.get("at") and datetime.fromisoformat(r["at"]) > since)


def weekly_stopped(cfg: Config, now: Optional[datetime] = None) -> str:
    """Why no read past the sample may start now, from the weekly cap: empty when one may."""
    hand = cfg.hand_read or HandRead()
    week = weekly_spent(cfg, now)
    if week + hand.max_cost_usd > hand.weekly_cap_usd:
        return f"${week:.2f} is spent in the last 7 days of ${hand.weekly_cap_usd:.2f}, and one more read may cost ${hand.max_cost_usd:.2f}"
    return ""


def stopped(cfg: Config, pr: int, now: Optional[datetime] = None) -> str:
    """Why no read of this pull request may start in the sample, from the registered stop (20 pull requests, 21 days, the
    spend cap): empty when one may. A skipped read (the client never called) counts towards neither the pull requests nor the
    days; a read past the sample counts towards none of it."""
    hand = cfg.hand_read or HandRead()
    reads = [r for r, _ in records(cfg) if r and r.get("state") != SKIPPED and not outside(r)]
    if pr not in {r["pr"] for r in reads} and len({r["pr"] for r in reads}) >= hand.max_pulls:
        return f"{hand.max_pulls} pull requests are read already"
    began = [datetime.fromisoformat(r["at"]) for r in reads if r.get("at")]
    if began and (now or datetime.now().astimezone()) - min(began) > timedelta(days=hand.days):
        return f"{hand.days} days have passed since the first read"
    if spent(cfg) + hand.max_cost_usd > hand.total_cap_usd:
        return f"${spent(cfg):.2f} is spent of ${hand.total_cap_usd:.2f}, and one more read may cost ${hand.max_cost_usd:.2f}"
    return ""


def finding(raw: object) -> Optional[dict]:
    """One finding as file, line, claim, fix and severity, or None when it lacks one of them."""
    f = raw if isinstance(raw, dict) else {}
    name, line, claim, fix = f.get("file"), f.get("line"), f.get("claim"), f.get("fix")
    if not (isinstance(name, str) and name.strip() and isinstance(line, int) and not isinstance(line, bool) and line >= 1
            and isinstance(claim, str) and claim.strip() and isinstance(fix, str) and fix.strip()
            and f.get("severity") in (SERIOUS, MINOR)):
        return None
    return {"file": name.strip().replace("\\", "/").lstrip("/"), "line": line, "claim": " ".join(claim.split()),
            "fix": " ".join(fix.split()), "severity": f["severity"]}


def checked(found: list) -> Tuple[List[dict], int]:
    """The reader's well-formed findings, the first MAX_FINDINGS; and how many were dropped. A finding that names a line the
    file lacks stays, for the labeling to call false."""
    keep = [f for f in (finding(x) for x in found) if f]
    return keep[:MAX_FINDINGS], len(found) - len(keep[:MAX_FINDINGS])


def default_packet(cfg: Config, pr: int) -> str:
    """The `round --pr` packet's lines, or one line saying why they were not read. Imported here: through brief_pr it
    brings tasks.board into the MCP server's imports, which main_pull.RESTART_FILES does not list."""
    from agent_tools import round_packet
    from tasks.board import records_dir
    from tasks.projects import ProjectError, load_project
    try:
        return "\n".join(round_packet.build(load_project(cfg.project), records_dir(), pr)[0])
    except (OSError, ValueError, KeyError, TypeError, ProjectError, round_packet.PacketError, subprocess.SubprocessError) as exc:
        return f"the packet was not read: {' '.join(str(exc).split())[:200]}"


def repro_project(cfg: Config):
    """The project whose repro rule (ADR-0105) runs a read's tests, loaded only when hand_read.repro_tests is on; None when
    it is off or the project cannot be loaded, so no test is asked for."""
    if not (cfg.hand_read and cfg.hand_read.repro_tests):
        return None
    from tasks.projects import ProjectError, load_project
    try:
        return load_project(cfg.project)
    except (OSError, ValueError, KeyError, ProjectError):
        return None


def repro_brief(proj) -> str:
    """The brief's lines inviting a test per suspected finding: empty, so the brief is unchanged, with no project or no rule."""
    rule = getattr(proj, "repro", None)
    if rule is None:
        return ""
    from tasks import reader_repro  # trap: the runner brings agent_tools and llmorch into every read's imports
    return REPRO_BRIEF.format(most=min(reader_repro.MAX_TESTS, rule.per_head),
                              allow="; ".join(f"`{' '.join(p)}`" for p in rule.allow))


def argv(cfg: Config, hand: HandRead, settings: Path, tree: Optional[Path] = None) -> List[str]:
    """The pre-read's command line (dispatch_preread.READ_TOOLS, the client adapter's read_argv) with the read's model,
    effort and spend cap. RouteRefused when the project's routes block does not list the model on the client (tasks/routes.py),
    read with the settings files of `tree`, the read's tree, when given."""
    routes.client_send(cfg, hand.model, read=True, tree=tree)
    return client_adapter.of(cfg).read_argv(cfg.client, hand.model, dispatch_preread.READ_TOOLS, dispatch_preread.NO_TOOLS,
                                            hand.max_cost_usd, (cfg.settings_flag, settings), hand.effort)


def settings_of(cfg: Config, pr: int, head: str, run: Callable) -> Path:
    """The read's settings file in its run folder (dispatch_env.read_settings), whose hook confines Read, Glob and Grep to the
    client's working folder, the read's own tree; DispatchError when there is no settings flag, so no read runs unconfined."""
    if not cfg.settings_flag:
        raise DispatchError("dispatch.settings_flag is not set: the hand read passes its Read confinement hook with it")
    try:
        return dispatch_env.read_settings(cfg, run_dir(cfg, pr, head), run)
    except dispatch_env.EnvError as exc:
        raise DispatchError(str(exc)) from None


def pushed(cfg: Config, branch: str, run: Callable) -> str:
    """The branch head origin has now (git ls-remote), or "" when it cannot be read."""
    out = dispatch_preread._git(run, cfg.repo, "ls-remote", "origin", f"refs/heads/{branch}") if branch else None
    return ((out or "").split() or [""])[0]


def _words(exc: object) -> str:
    return " ".join(str(exc).split())[:200]


def read(cfg: Config, rec: dict, pr: int, head: str, run: Callable = subprocess.run,
         client: Optional[Client] = None, packet: Optional[Packet] = None) -> dict:
    """One headless read of the pull request at `head`, the branch head origin has, in a detached worktree at that head
    (dispatch_safety_read.tree_at), removed when the read ends: a round that starts in the job's worktree meanwhile changes
    nothing it reads, and the confining hook keeps Read, Glob and Grep in that tree, the client's working folder. The record,
    not yet kept. The client is the pre-read's runner (dispatch_preread.run_client); the input is the packet, the task, the
    diff and the tree."""
    hand = cfg.hand_read or HandRead()
    out = {"pr": pr, "head": head, "item": rec.get("item"), "model": hand.model, "effort": hand.effort,
           "at": dispatch_state.stamp(), "findings": [], "dropped": 0, "cost": 0.0, "secs": 0.0}
    now = pushed(cfg, str(rec.get("branch") or ""), run)
    if now != head:
        return {**out, "state": SKIPPED, "note": f"skipped: {head[:7]} is not the pushed head of {rec.get('branch')} "
                                                 f"({now[:7] or 'not read'})"}
    return at_head(cfg, rec, pr, head, out, run, client, packet)


def at_head(cfg: Config, rec: dict, pr: int, head: str, out: dict, run: Callable = subprocess.run,
            client: Optional[Client] = None, packet: Optional[Packet] = None) -> dict:
    """The read itself at `head`, pushed or not: the confining settings, the detached tree at the head, the client. `out` is
    the record's start; M-89's replay (tasks/dispatch_hand_replay.py) calls it for a past head with its own task and packet.
    A model the project's routes block does not list fails here, at no cost, before a tree is made or the client runs."""
    refused = routes.client_refused(cfg, (cfg.hand_read or HandRead()).model, read=True)
    if refused:
        return {**out, "state": FAILED, "note": f"failed: {refused}"}
    try:
        settings = settings_of(cfg, pr, head, run)
        with dispatch_safety_read.tree_at(cfg, pr, head, run, "hand-read") as tree:
            return _in_tree(cfg, rec, pr, head, tree, settings, out, run, client, packet)
    except (DispatchError, OSError) as exc:
        return {**out, "state": FAILED, "note": f"failed: {_words(exc)}"}


def _in_tree(cfg: Config, rec: dict, pr: int, head: str, tree: Path, settings: Path, out: dict, run: Callable,
             client: Optional[Client], packet: Optional[Packet]) -> dict:
    hand = cfg.hand_read or HandRead()
    refused = routes.client_refused(cfg, hand.model, read=True, tree=tree)
    if refused:
        return {**out, "state": FAILED, "note": f"failed: {refused}"}
    diff = dispatch_preread._git(run, tree, "diff", "--no-color", f"origin/{cfg.trunk}...HEAD")
    if not (diff or "").strip():
        return {**out, "state": SKIPPED, "note": f"skipped: no diff against origin/{cfg.trunk} could be read"}
    if len(diff) > DIFF_CHARS:
        diff = diff[:DIFF_CHARS] + "\n[the diff is cut here: read the rest of the changed files in the worktree]\n"
    proj = repro_project(cfg)
    prompt = BRIEF.format(pr=pr, branch=rec.get("branch"), head=head, most=MAX_FINDINGS, task=rec.get("text") or "",
                          trunk=cfg.trunk, diff=diff, packet=(packet or default_packet)(cfg, pr), repro=repro_brief(proj))
    started, cost, adapter = time.monotonic(), None, client_adapter.of(cfg)
    try:
        obj = dispatch_preread.reader(cfg, client)(argv(cfg, hand, settings, tree), prompt, tree, hand.timeout_min * 60.0)
        cost = adapter.cost(obj)
        if not adapter.succeeded(obj):
            raise ValueError(f"the client said: {str(obj.get('result'))[:200]}")
        wrong = adapter.not_ran(obj, hand.model)
        if wrong:
            raise ValueError(wrong)
        raw = dispatch_preread.parse(adapter.text(obj))
        found, dropped = checked(raw)
    except (subprocess.TimeoutExpired, OSError, ValueError, AttributeError, TypeError) as exc:
        note = f"failed: {_words(exc)}"
        if cost is None and not isinstance(exc, OSError):
            cost, note = hand.max_cost_usd, f"{note} (cost not read: the cap ${hand.max_cost_usd:.2f} is counted)"
        return {**out, "state": FAILED, "cost": round(cost or 0.0, 4), "secs": round(time.monotonic() - started, 1), "note": note}
    got = {**out, "state": DONE, "findings": found, "dropped": dropped, "cost": round(cost, 4),
           "secs": round(time.monotonic() - started, 1),
           "note": f"{len(found)} finding(s) kept" if found else "no finding"}
    return {**got, **repros(proj, head, raw)} if proj is not None else got


def repros(proj, head: str, raw: list, runner: Optional[Callable] = None) -> dict:
    """The read's tests (hand_read.repro_tests) run at the head: {"repros": rows, "repro_version"}, kept apart from the
    findings, which stay as the read gave them, so no test, passing or failing, changes what hand_check or a count reads."""
    from tasks import reader_repro
    items = reader_repro.tests(raw, finding, MAX_FINDINGS)
    return {"repros": reader_repro.run(proj, head, items, runner), "repro_version": reader_repro.VERSION}


def keep(cfg: Config, rec: dict, pr: int, head: str, run: Callable = subprocess.run,
         client: Optional[Client] = None, packet: Optional[Packet] = None) -> Tuple[Optional[dict], str]:
    """The read of this head made and written sealed: (record, "") or (None, why not). One read stands at a head: its file
    is made first by an exclusive create, so a second starter finds it and is refused; a failed read, or a running one whose
    process ended, or one skipped before the client was called, is read again and its cost carried in `earlier_cost`. The
    claim and the retake are made under a lock of the head's own, so of two starters that find the same old record one
    takes it and the other finds its running mark."""
    hand = cfg.hand_read
    if hand is None:
        return None, "dispatch.hand_read is not set"
    path = read_path(cfg, pr, head)
    if coordinator_path(cfg, pr, head).is_file():
        return None, f"the coordinator's findings at {head[:7]} are recorded: a read now would not be independent"
    why = stopped(cfg, pr)
    mine = [r for r, _ in records(cfg) if r and r["pr"] == pr and r.get("state") != SKIPPED]
    past = bool(hand.after_sample and not any(not outside(r) for r in mine) and (why or any(outside(r) for r in mine)))
    read_outside_sample = bool(cfg.headless_check and (why or any(r["head"] != head for r in mine)))
    past = past or read_outside_sample
    if why and not past:
        return None, f"no read: {why}"
    if past:
        why = weekly_stopped(cfg)
        if why:
            return None, f"no read past the sample: {why}"
    mark = {"pr": pr, "head": head, "item": rec.get("item"), "state": RUNNING, "pid": os.getpid(), "at": dispatch_state.stamp(),
            "cost": 0.0, **({"outside_sample": True} if past else {})}
    earlier = 0.0
    try:
        with dispatch_state.os_lock(path.with_suffix(".lock"), CLAIM_WAIT_S, "another read of this head is starting"):
            if not _claim(path, mark):
                old = _load(path)
                pid = int(old.get("pid") or 0)
                gone = old.get("state") == RUNNING and not (pid and dispatch_state.alive_pid(pid))
                if not (old.get("state") in (FAILED, SKIPPED) or gone):
                    return None, f"a read at {head[:7]} exists ({old.get('state') or 'unreadable'})"
                earlier = float(old.get("cost") or 0.0) + float(old.get("earlier_cost") or 0.0)
                _write(path, {**mark, "earlier_cost": round(earlier, 4)})
    except TimeoutError:
        return None, f"another read at {head[:7]} is starting"
    got = read(cfg, rec, pr, head, run, client, packet)
    if past:
        got["outside_sample"] = True
    if earlier:
        got["earlier_cost"] = round(earlier, 4)
    _write(path, got)
    return got, ""


def not_ready(cfg: Config, done: dict) -> str:
    """Why a job pull request is not ready for its hand check at the end of this round, or "" when it is: hand_read on, a
    non-safety pull request left open with a head, the pre-read over (clean, failed, skipped or off, or this round the fix
    round its findings started), no read of the pull request yet, or with `after_sample` only reads outside the sample and
    none at this head."""
    hand = cfg.hand_read
    if not (hand and hand.on):
        return "hand_read is off"
    if not (done.get("pr") and done.get("head")) or done.get("state") not in OPEN:
        return "no open pull request with a head"
    if done.get("safety"):
        return "a safety pull request: its hand check is the owner's"
    pre = done.get("pre_read") or {}
    if (pre.get("state") == dispatch_preread.FINDINGS and done.get("started_by") != dispatch_preread.BY
            and not cfg.one_list):
        return "the pre-read's fix round is not over"
    mine = [r for r, _ in records(cfg) if r and r["pr"] == done["pr"] and r.get("state") != SKIPPED]
    if cfg.headless_check:
        return "this head is read already" if any(r["head"] == done["head"] for r in mine) else ""
    if any(not outside(r) or not hand.after_sample or r["head"] == done["head"] for r in mine):
        return "this pull request is read already"
    return ""


def after_round(cfg: Config, done: dict, notify: Optional[Notify] = None, run: Callable = subprocess.run,
                client: Optional[Client] = None, packet: Optional[Packet] = None) -> Optional[str]:
    """At a job round's end: the read of its pull request when it is ready for its hand check (`not_ready` says ""), the one notice
    saying only that a sealed read exists; its line, or None when nothing was read. It arms nothing, holds nothing and
    starts no fix round."""
    if not_ready(cfg, done):
        return None
    try:
        got, why = keep(cfg, done, done["pr"], done["head"], run, client, packet)
    except (DispatchError, OSError, ValueError, KeyError) as exc:
        got, why = None, " ".join(str(exc).split())[:200]
    if got is None:
        return f"#{done['pr']}: hand read not made: {why}"
    line = (f"#{done['pr']}: a headless hand read of {done['head'][:7]} is kept, sealed (${got['cost']:.2f}, {got['state']}"
            f"{', outside the sample' if outside(got) else ''})")
    if notify:
        notify(f"dispatch:{done['item']}:{done['round']}:hand-read", line)
    return line


class Check(NamedTuple):
    """What dispatch.headless_check makes of a head: OFF (no key: nothing changes), PASS (the clean read is its hand check) or
    HOLD (the project's arm hold stays, `why`). `sampled` is a hold that is the one in `one_in` waiting for a person's hand
    check; `follow_ups` the minor findings of a pass, to list."""
    kind: str
    why: str = ""
    sampled: bool = False
    follow_ups: Tuple[dict, ...] = ()


def passes_dir(cfg: Config) -> Path:
    return cfg.state_dir / FOLDER / PASSES


def misses_dir(cfg: Config) -> Path:
    """A recorded miss, one file each, apart from the reads' folders so `records` never takes it for a read."""
    return cfg.state_dir / FOLDER / MISSES


def sampled(pr: int, one_in: int) -> bool:
    """Whether the pull request is one of the `one_in`: the SHA-256 of `headless-check:<number>` mod `one_in` is 0, so anyone can
    check it from the number alone."""
    return int(hashlib.sha256(f"headless-check:{pr}".encode()).hexdigest(), 16) % one_in == 0


def _by_time(rows_: List[dict]) -> List[datetime]:
    out = []
    for r in rows_:
        try:
            out.append(datetime.fromisoformat(str(r.get("at"))))
        except ValueError:
            continue
    return out


def misses(cfg: Config) -> List[dict]:
    """The recorded misses, oldest first; a file that cannot be read is skipped."""
    got = [_load(p) for p in sorted(misses_dir(cfg).glob("*.json"))]
    return sorted((m for m in got if isinstance(m.get("pr"), int) and m.get("at")), key=lambda m: str(m["at"]))


def effect_off(cfg: Config) -> str:
    """Why the key's effect is off now, "" when it is not: a recorded miss that no later `dispatch set headless_check` (a log
    line with a value, not null) has followed. A change of projects.json by hand leaves no such line, so it does not turn the
    effect back on."""
    found = misses(cfg)
    if not found:
        return ""
    from tasks import dispatch_settings  # trap: it imports tasks.board, which a read's imports leave out
    last = max(_by_time(found), default=None)
    again = _by_time([r for r in dispatch_settings.rows(cfg) if r.get("key") == KEY and r.get("new") is not None])
    if last is not None and any(t > last for t in again):
        return ""
    m = found[-1]
    return (f"off since the miss recorded at #{m['pr']} {str(m.get('head'))[:7]} ({m.get('at')}); a person sets it again: "
            f"`dispatch set {KEY} null`, then `dispatch set {KEY} '<json>'`, each with --why")


def _count(cfg: Config, pr: int, head: str, key, found: List[dict]) -> dict:
    """The pull request's pass, written once on its first (its place in the key's count and whether it is sampled) and kept up
    to date at each head: under a lock, so two passes never take the same place."""
    where = passes_dir(cfg) / f"pr-{pr}.json"
    with dispatch_state.os_lock(passes_dir(cfg) / "count.lock", CLAIM_WAIT_S, "another pass is being counted"):
        was = _load(where)
        if not was:
            n = len(list(passes_dir(cfg).glob("pr-*.json"))) + 1
            was = {"pr": pr, "n": n, "sampled": n <= key.first and sampled(pr, key.one_in), "first": key.first,
                   "one_in": key.one_in, "at": dispatch_state.stamp()}
        got = {**was, "head": head, "model": key.model, "follow_ups": found}
        _write(where, got)
    return got


def hand_check(cfg: Config, pr: int, head: str, safety: bool = False) -> Check:
    """Whether the headless read at the pull request's head counts as its hand check (dispatch.headless_check). It holds
    unless the read is of the key's model, made at this exact head, done, with no malformed finding dropped and no serious
    finding, no person's record at the head holds a serious finding, the key's effect is not off after a miss, and the pull
    request is not one of the sampled. The seal stays: a hold
    names how many serious findings, not what they are. A safety pull request is never passed."""
    key = cfg.headless_check
    if key is None:
        return Check(OFF)
    if safety:
        return Check(HOLD, "a safety pull request keeps a person's hand check")
    if (why := effect_off(cfg)):
        return Check(HOLD, why)
    mine = _load(read_path(cfg, pr, head))
    if not mine or mine.get("head") != head:
        return Check(HOLD, f"no headless read at {head[:7]} yet")
    if mine.get("model") != key.model:
        return Check(HOLD, f"the read at {head[:7]} is by {mine.get('model')}, the key names {key.model}")
    if mine.get("state") != DONE:
        return Check(HOLD, f"the read at {head[:7]} is {mine.get('state')}, not done")
    if mine.get("dropped"):
        return Check(HOLD, f"the read at {head[:7]} dropped {mine['dropped']} finding(s) it could not keep")
    items = [f for f in mine.get("findings") or [] if isinstance(f, dict)]
    serious = [f for f in items if f.get("severity") == SERIOUS]
    if serious:
        return Check(HOLD, f"the read at {head[:7]} has {len(serious)} serious finding(s); `dispatch hand-read-show` lists them "
                           "once your findings are recorded")
    theirs = [f for f in _load(coordinator_path(cfg, pr, head)).get("findings") or [] if isinstance(f, dict) and f.get("severity") == SERIOUS]
    if theirs:
        return Check(HOLD, f"a person's hand check at {head[:7]} records {len(theirs)} serious finding(s)")
    minor = [f for f in items if f.get("severity") != SERIOUS]
    try:
        got = _count(cfg, pr, head, key, minor)
    except (TimeoutError, OSError) as exc:
        return Check(HOLD, f"the pass could not be counted: {_words(exc)}")
    if got["sampled"]:
        return Check(HOLD, f"sampled: #{pr} is the {got['n']}th the key passes, and one in {key.one_in} of the first {key.first} "
                           "also waits for a person's hand check", sampled=True)
    return Check(PASS, f"clean headless read by {key.model} at {head[:7]}", follow_ups=tuple(minor))


def tell_sampled(rec: dict, changes: dict, notify: Notify) -> None:
    """Tells report_to, once for the head, that a sampled pull request waits for a person's hand check."""
    got = changes.get("headless") or {}
    if got.get("verdict") == "sampled":
        notify(f"dispatch:{rec['item']}:{rec['round']}:headless-sampled:{str(rec['head'])[:7]}",
               f"{rec['item']} #{rec['pr']} ready: {got['why']}; check it")


def lines(cfg: Config) -> List[str]:
    """The lines `dispatch status` adds: nothing with no key; else the key, the passes counted, the effect when it is off, and
    the follow-ups of the pull requests it passed with no person's check."""
    key = cfg.headless_check
    if key is None:
        return []
    passed = [_load(p) for p in sorted(passes_dir(cfg).glob("pr-*.json"))]
    out = [f"headless hand check: {key.model}'s clean read counts as a non-safety pull request's hand check; {len(passed)} pass(es) "
           f"counted, one in {key.one_in} of the first {key.first} also waits for a person ({sum(1 for p in passed if p.get('sampled'))} so far)"]
    if (why := effect_off(cfg)):
        out.append(f"headless hand check is OFF: {why}")
    for p in passed:
        if not p.get("sampled") and p.get("follow_ups"):
            out.append(f"follow-ups of #{p.get('pr')} (passed at {str(p.get('head'))[:7]}): "
                       + " | ".join(f"{f['file']}:{f['line']} {f['claim']}" for f in p["follow_ups"]))
    return out


def miss(cfg: Config, pr: int, head: Optional[str], finding: Optional[int], why: str, say: Callable[[str], None]) -> int:
    """`dispatch hand-read-miss <pr> --head <sha> --finding N --why TEXT`: a serious finding of the coordinator's (the Nth of its
    record at the head) that the headless read of the head did not make, written once. It turns dispatch.headless_check's effect
    off until a person sets the key again. A person's, never a dispatcher job's."""
    try:
        job_guard.refuse("a recorded miss")
    except job_guard.JobRefused as exc:
        raise DispatchError(str(exc)) from None
    if not head or not FULL_SHA.fullmatch(head) or not finding or finding < 1 or not why.strip():
        raise DispatchError("hand-read-miss takes --head (the full commit id), --finding (its number in the coordinator's record, "
                            "from 1) and --why")
    theirs, mine = _load(coordinator_path(cfg, pr, head)), _load(read_path(cfg, pr, head))
    if not theirs:
        raise DispatchError(f"#{pr}: no coordinator's findings are recorded at {head[:7]}: a miss is counted against them")
    if mine.get("state") != DONE:
        raise DispatchError(f"#{pr}: no finished headless read is kept at {head[:7]}, so it missed nothing")
    items = theirs.get("findings") or []
    if finding > len(items) or items[finding - 1].get("severity") != SERIOUS:
        raise DispatchError(f"#{pr}: finding {finding} of the coordinator's record at {head[:7]} is not a serious one")
    f = items[finding - 1]
    out = {"pr": pr, "head": head, "finding": finding, "file": f["file"], "line": f["line"], "claim": f["claim"], "read_model": mine.get("model"),
           "why": " ".join(why.split()), "at": dispatch_state.stamp(), "by": os.environ.get(cfg.role_env or "") or "a person"}
    if not _claim(misses_dir(cfg) / f"pr-{pr}-{head[:12]}-{finding}.json", out):
        say(f"#{pr}: finding {finding} at {head[:7]} is recorded as a miss already, once only: nothing changed")
        return 1
    say(f"#{pr}: the miss is recorded; dispatch.{KEY} stays off until a person sets it again (`dispatch set {KEY} null`, then "
        f"`dispatch set {KEY} '<json>'`, each with --why); `dispatch status` says so")
    return 0


def _head_of(cfg: Config, pr: int, head: Optional[str]) -> Optional[str]:
    """The head asked for, a full id or the start of one (the 7 characters every message prints), of those the pull request has
    a read or the coordinator's record at; else the newest such head. DispatchError for a start that fits two heads."""
    found = [str((a or b)["head"]) for a, b in records(cfg) if (a or b).get("pr") == pr]
    if head:
        found = [h for h in found if h.startswith(head.lower())]
        if len(found) > 1:
            raise DispatchError(f"#{pr}: {head} fits {len(found)} heads ({', '.join(h[:12] for h in found)}): name more of it")
    return found[-1] if found else None


def _lines(items: List[dict]) -> List[str]:
    return [f"  {i}. {f['file']}:{f['line']} [{f['severity']}] {f['claim']} Fix: {f['fix']}" for i, f in enumerate(items, 1)] or ["  none"]


def command(cfg: Config, action: str, pr: int, head: Optional[str], say: Callable[[str], None],
            findings_file: Optional[str] = None, cost: Optional[float] = None, labels: Optional[str] = None,
            notify: Optional[Notify] = None, run: Callable = subprocess.run, client: Optional[Client] = None,
            packet: Optional[Packet] = None, finding: Optional[int] = None, why: str = "") -> int:
    """`dispatch hand-read | hand-read-record | hand-read-show | hand-read-miss <pr>` and `hand-read-report`: 0 done, 1 refused or failed."""
    if cfg.hand_read is None:
        raise DispatchError(f"project {cfg.project!r}: dispatch.hand_read is not set")
    if action == "hand-read-report":
        return report(cfg, say, labels)
    if pr < 1:
        raise DispatchError(f"{action} takes a pull request number")
    if action == "hand-read-record":
        return record(cfg, pr, head, findings_file, cost, say)
    if action == "hand-read-show":
        return show(cfg, pr, head, say)
    if action == "hand-read-miss":
        return miss(cfg, pr, head, finding, why, say)
    rec = dispatch_state.for_pr(dispatch_state.read_all(cfg.state_dir), pr)
    if rec is None or rec["state"] == "running" or not rec.get("head"):
        say(f"#{pr}: no ended job round with a head holds it, nothing read")
        return 1
    if rec.get("safety"):
        say(f"#{pr}: a safety pull request: its hand check is the owner's, nothing read")
        return 1
    got, why = keep(cfg, rec, pr, rec["head"], run, client, packet)
    if got is None:
        say(f"#{pr}: {why}")
        return 1
    say(f"#{pr}: a headless hand read of {rec['head'][:7]} is kept, sealed (${got['cost']:.2f}, {got['state']}): "
        "`dispatch hand-read-record` opens it once your findings for the head are recorded")
    return 0 if got["state"] == DONE else 1


def record(cfg: Config, pr: int, head: Optional[str], path: Optional[str], cost: Optional[float], say: Callable[[str], None]) -> int:
    """`dispatch hand-read-record <pr> --head <sha> --findings-file F [--cost-usd N]`: the coordinator's findings at the head,
    written once, which lifts the seal. F is JSON, a list of findings or {"findings": [...]}, each with file, line, claim, fix
    and severity (serious or minor); an empty list says the hand check found none."""
    if not head or not FULL_SHA.fullmatch(head):
        raise DispatchError("hand-read-record takes --head, the full 40-character commit id the hand check read")
    if not path:
        raise DispatchError("hand-read-record takes --findings-file, JSON: a list of {file, line, claim, fix, severity}, [] for none")
    try:
        raw = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise DispatchError(f"the findings file cannot be read as JSON: {exc}") from None
    raw = raw.get("findings") if isinstance(raw, dict) else raw
    if not isinstance(raw, list):
        raise DispatchError("the findings file holds a list of findings, or an object with a findings list")
    found = [finding(x) for x in raw]
    if not all(found):
        bad = next(i for i, f in enumerate(found, 1) if not f)
        raise DispatchError(f"finding {bad} lacks a file, a line from 1, a claim, a fix or a severity of serious or minor")
    if cost is not None and cost < 0:
        raise DispatchError("--cost-usd is the session's cost, not below 0")
    where = coordinator_path(cfg, pr, head)
    out = {"pr": pr, "head": head, "at": dispatch_state.stamp(), "findings": found, "cost_usd": cost}
    if not _claim(where, out):
        say(f"#{pr}: the coordinator's findings at {head[:7]} are recorded already, once only: nothing changed")
        return 1
    sealed = _load(read_path(cfg, pr, head))
    say(f"#{pr}: {len(found)} finding(s) recorded at {head[:7]}; "
        + ("the headless read is open: `dispatch hand-read-show`" if sealed else "no headless read is kept at that head"))
    return 0


def show(cfg: Config, pr: int, head: Optional[str], say: Callable[[str], None]) -> int:
    """`dispatch hand-read-show <pr> [--head <sha>]`: both lists once the coordinator's findings for the head are recorded;
    until then it says only that a read exists, nothing of what it found. The head may be the start of one the pull request
    has a record at (the 7 characters the messages print)."""
    asked = head
    head = _head_of(cfg, pr, head)
    if not head:
        say(f"#{pr}: no headless read is kept" + (f" at {asked[:12]}" if asked else ""))
        return 1
    mine, theirs = _load(read_path(cfg, pr, head)), _load(coordinator_path(cfg, pr, head))
    if not mine:
        say(f"#{pr}: no headless read is kept at {head[:7]}")
        return 1
    if not theirs:
        say(f"#{pr}: a headless read exists at {head[:7]}, sealed: record the coordinator's findings first "
            f"(`dispatch hand-read-record {pr} --head {head} --findings-file F`)")
        return 1
    say(f"#{pr} at {head[:7]}: headless read ({mine.get('model')} {mine.get('effort')}, {mine.get('state')}, "
        f"${float(mine.get('cost') or 0.0):.2f}), {mine.get('note') or ''}")
    for line in _lines(mine.get("findings") or []):
        say(line)
    for row in [r for r in mine.get("repros") or [] if isinstance(r, dict)]:
        say(f"  test of finding {row.get('finding')}: {row.get('reading')} ({row.get('path')}: `{row.get('command')}`)"
            + (" - supports it" if row.get("supports") else ""))
    say("coordinator:")
    for line in _lines(theirs.get("findings") or []):
        say(line)
    return 0


def blind(mine: dict, theirs: dict) -> List[Tuple[str, str, dict]]:
    """The merged list of a head's two reads, shuffled by a seed the head fixes so a second print is the same: (id, source,
    finding), the id a number in the shuffled order after the head's first 7 characters. The source is for the counts only."""
    items = [("headless", f) for f in mine.get("findings") or []] + [("coordinator", f) for f in theirs.get("findings") or []]
    random.Random(mine["head"]).shuffle(items)
    return [(f"{mine['head'][:7]}.{n}", src, f) for n, (src, f) in enumerate(items, 1)]


def _paired(cfg: Config) -> List[Tuple[dict, dict]]:
    return [(a, b) for a, b in records(cfg) if a.get("state") == DONE and b and not outside(a)]


def _label(raw: object) -> Tuple[str, Optional[str]]:
    """(label, the id it repeats) of a labels-file entry: a label string, or {"label": ..., "same": id}."""
    label, same = (raw.get("label"), raw.get("same")) if isinstance(raw, dict) else (raw, None)
    if same is not None:
        return (label if label in (SERIOUS, MINOR, FALSE) else ""), str(same)
    if label not in (SERIOUS, MINOR, FALSE):
        raise DispatchError(f"a label is serious, minor or false, not {raw!r}")
    return label, None


def counts(cfg: Config, labels: Dict[str, object]) -> dict:
    """Per read, the valid serious and valid minor defects and the false findings from the labels, a finding that repeats
    another's id (`same`) counted once with it, and the cost; findings with no label are counted apart."""
    out = {src: {SERIOUS: set(), MINOR: set(), FALSE: 0, "unlabeled": 0} for src in ("headless", "coordinator")}
    for mine, theirs in _paired(cfg):
        merged = blind(mine, theirs)
        known = {i: _label(labels[i]) for i, _, _ in merged if i in labels}
        for ident, src, _ in merged:
            if ident not in known:
                out[src]["unlabeled"] += 1
                continue
            label, same = known[ident]
            if same is not None:
                if same not in known or known[same][1] is not None:
                    raise DispatchError(f"{ident} repeats {same}, which is not a labeled finding of its own")
                label = known[same][0]
            ident = same or ident
            if label == FALSE:
                out[src][FALSE] += 1
            elif label in (SERIOUS, MINOR):
                out[src][label].add(ident)
    return out


def report(cfg: Config, say: Callable[[str], None], labels_file: Optional[str]) -> int:
    """`dispatch hand-read-report [--labels F]`: without labels, the merged and shuffled list of each head both reads have
    made, source left out, for labeling; with labels (JSON, finding id to serious, minor or false, or {"label", "same": id}
    for a repeat), the two sides' counts and costs."""
    pairs = _paired(cfg)
    reads = [r for r, _ in records(cfg) if r and not outside(r)]
    say(f"{len({r['pr'] for r in reads})} pull request(s) read, {len(pairs)} with both reads open, headless spend "
        f"${spent(cfg):.2f} of ${(cfg.hand_read or HandRead()).total_cap_usd:.2f}")
    past = [r for r, _ in records(cfg) if r and outside(r)]
    if past:
        say(f"{len(past)} read(s) outside the sample, left out of every count here: ${weekly_spent(cfg):.2f} in the last 7 days "
            f"of ${(cfg.hand_read or HandRead()).weekly_cap_usd:.2f}")
    if not labels_file:
        for mine, theirs in pairs:
            say(f"#{mine['pr']} at {mine['head'][:7]}:")
            for ident, _, f in blind(mine, theirs):
                say(f"  {ident} {f['file']}:{f['line']} {f['claim']} Fix: {f['fix']}")
            if not (mine.get("findings") or theirs.get("findings")):
                say("  no finding from either read")
        return 0
    try:
        labels = json.loads(Path(labels_file).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise DispatchError(f"the labels file cannot be read as JSON: {exc}") from None
    if not isinstance(labels, dict):
        raise DispatchError("the labels file is an object: finding id to serious, minor or false")
    got = counts(cfg, labels)
    cost = {"headless": sum(float(a.get("cost") or 0.0) + float(a.get("earlier_cost") or 0.0) for a, _ in pairs), "coordinator": sum(float(b.get("cost_usd") or 0.0) for _, b in pairs)}
    unpriced = sum(1 for _, b in pairs if b.get("cost_usd") is None)
    for src, c in got.items():
        say(f"{src}: valid serious {len(c[SERIOUS])}, valid minor {len(c[MINOR])}, false {c[FALSE]}, "
            f"unlabeled {c['unlabeled']}, cost ${cost[src]:.2f}")
    both = got["headless"][SERIOUS] | got["coordinator"][SERIOUS]
    say(f"valid serious findings of the two together: {len(both)}; only the headless read's {len(both - got['coordinator'][SERIOUS])}, "
        f"only the coordinator's {len(both - got['headless'][SERIOUS])}")
    if unpriced:
        say(f"{unpriced} coordinator record(s) carry no cost: its cost is that much short")
    return 0
