"""M-88's runner and score: each copy's trunk set, each planted head read by the pre-read and the headless hand read, nothing posted, the pool's check, the two label lists and the score."""

import argparse
import hashlib
import json
import math
import os
import subprocess
import sys
from datetime import datetime, timedelta
from itertools import combinations
from pathlib import Path
from types import SimpleNamespace
from typing import Callable, Dict, List, Optional, Tuple

from tasks import client_adapter, dispatch_preread, dispatch_safety_read, dispatch_state, stop_writes
from tasks import dispatch_hand_read as hr
from tasks import dispatch_plant as pt
from tasks.dispatch_config import Config, DispatchError, HandRead, PreRead

PRE, HEADLESS, COORD, POOL, SHADOW = "pre-read", "headless", "coordinator", "pool", "shadow"
STAGES = (PRE, HEADLESS, COORD, POOL, SHADOW)
RUN_STAGES = (PRE, HEADLESS)
CAPS = {PRE: PreRead().max_cost_usd, HEADLESS: HandRead().max_cost_usd}
POOL_CAP, TOTAL_CAP, DAYS = 7.0, 150.0, 14
PACKET = "the packet was not read"
DONE, FAILED, UNAVAILABLE = hr.DONE, hr.FAILED, dispatch_preread.UNAVAILABLE
NEAR = 5
PLANT = "plant"
LEAKS = "_leaks"
HEADS_READ, AGREE, KEPT_PROPOSE, KEPT_KEEP = 14, 0.90, 10, 8
BUDGET_FLAG = "--max-budget-usd"
Say = Callable[[str], None]


class Stop(Exception):
    """The run stops here: the cap, the days, or a read left open."""


def load_pilot(path: str) -> dict:
    """The pilot file: {"first_plant" (optional), "copies": [{"project", "copy", "heads": [{"carrier", "pr", "head",
    "base"}]}]}; no kind in it."""
    try:
        got = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise DispatchError(f"the pilot file cannot be read as JSON: {exc}") from None
    copies = got.get("copies") if isinstance(got, dict) else None
    if not (isinstance(copies, list) and all(isinstance(c.get("heads"), list) and c.get("copy") and c.get("project") in pt.SOURCES
                                             for c in copies)):
        raise DispatchError("the pilot file holds copies, each with its project, copy and heads")
    return got


def copy_config(cfg: Config, src: Config, repos: Optional[set] = None) -> Config:
    """The copy's settings, refused when it is a source project, its repository is any source's (each read from its
    project entry, dispatch_plant.guard) or it is not on hold."""
    pt.guard(cfg, src, repos)
    return cfg


def _git(run: Callable, where: Path, *args: str) -> Optional[str]:
    return dispatch_preread._git(run, where, *args)


def fetch(cfg: Config, heads: List[dict], run: Callable, trunk: bool = True) -> None:
    """The heads' base branches and pull request heads fetched, and the trunk with them unless `trunk` is off (a new copy
    has none until `trunk --push` makes it)."""
    refs = ([cfg.trunk] if trunk else []) + sorted({h["base"] for h in heads}) + [f"refs/pull/{h['pr']}/head" for h in heads]
    if _git(run, cfg.repo, "fetch", "--quiet", "origin", *refs) is None:
        raise DispatchError(f"git fetch of {cfg.project}'s {'trunk, ' if trunk else ''}base branches and pull request heads failed")


def newest_base(cfg: Config, heads: List[dict], run: Callable) -> str:
    """The newest of the heads' base branches: the one every other is an ancestor of."""
    tips = []
    for h in heads:
        tip = (_git(run, cfg.repo, "rev-parse", f"origin/{h['base']}") or "").strip()
        if not tip:
            raise DispatchError(f"#{h['pr']}: base branch {h['base']} cannot be read")
        tips.append(tip)
    for t in dict.fromkeys(tips):
        if all(o == t or _git(run, cfg.repo, "merge-base", "--is-ancestor", o, t) is not None for o in tips):
            return t
    raise DispatchError(f"{cfg.project}: no base branch holds every other, so no trunk is the newest merge base")


def set_trunk(cfg: Config, src: Config, heads: List[dict], say: Say, push: bool, run: Callable = subprocess.run) -> str:
    """The copy's trunk set to the newest merge base of its carriers (pushed only with `push`), read from and pushed to
    the origin the planting script's guard returns (dispatch_plant._push_url); a copy with no trunk yet reads as nothing."""
    url = pt._push_url(cfg, src, run)
    fetch(cfg, heads, run, trunk=False)
    want = newest_base(cfg, heads, run)
    listed = _git(run, cfg.repo, "ls-remote", "--heads", url, f"refs/heads/{cfg.trunk}")
    if listed is None:
        raise DispatchError(f"{cfg.project}: git ls-remote of its {cfg.trunk} failed")
    now = listed.split()[0] if listed.strip() else ""
    if now == want:
        say(f"{cfg.project}: {cfg.trunk} is at {want[:12]}, the newest merge base")
        return want
    if not push:
        say(f"{cfg.project}: {cfg.trunk} is at {now[:12] or 'nothing'}, not the newest merge base {want[:12]} (--push sets it)")
        return want
    try:
        stop_writes.check("m88 trunk push", project=cfg.project)
    except stop_writes.WritesStopped as exc:
        raise DispatchError(str(exc)) from None
    if _git(run, cfg.repo, "push", "--quiet", "--force", url, f"{want}:refs/heads/{cfg.trunk}") is None:
        raise DispatchError(f"git push of {want[:7]} to {cfg.project}'s {cfg.trunk} failed")
    fetch(cfg, heads, run)
    say(f"{cfg.project}: {cfg.trunk} set to {want[:12]}, the newest merge base")
    return want


def diff_wrong(cfg: Config, h: dict, run: Callable) -> str:
    """Why the head's diff as both readers take it (origin/<trunk>...head) is not its diff against its base branch; empty
    when it is."""
    three = _git(run, cfg.repo, "diff", "--no-color", f"origin/{cfg.trunk}...{h['head']}")
    own = _git(run, cfg.repo, "diff", "--no-color", f"origin/{h['base']}", h["head"])
    if not (three or "").strip() or not (own or "").strip():
        return "its diff cannot be read"
    return "" if three == own else f"its diff against origin/{cfg.trunk} is not its diff against {h['base']}"


def path_of(out: Path, copy: str, h: dict, stage: str) -> Path:
    return out / copy / "reads" / f"pr-{h['pr']}.{h['head'][:12]}.{stage}.json"


def final(rec: dict) -> bool:
    tries = rec.get("attempts") or []
    return bool(tries) and (tries[-1].get("state") == DONE or sum(1 for a in tries if a.get("state") == FAILED) >= 2)


def _cap(rec: dict) -> float:
    return CAPS.get(str(rec.get("stage")), max(CAPS.values()))


def _settle(rec: dict) -> dict:
    """A running attempt left by a run that ended: failed at its stage's cap when it carries the mark the client's call
    leaves (`called`), dropped when the run ended before the client was called, so it cost nothing."""
    tries = list(rec.get("attempts") or [])
    pid = int((tries[-1].get("pid") or 0) if tries else 0)
    if tries and tries[-1].get("state") == hr.RUNNING and not (pid and dispatch_state.alive_pid(pid)):
        if not tries[-1].get("called"):
            return {**rec, "attempts": tries[:-1]}
        cap = _cap(rec)
        tries[-1] = {**tries[-1], "state": FAILED, "cost": cap,
                     "note": f"failed: the run ended during the read (cost not read: the cap ${cap:.2f} is counted)"}
    return {**rec, "attempts": tries}


def records(out: Path) -> List[dict]:
    return [_settle(r) for r in (hr._load(p) for p in sorted(out.glob("*/reads/pr-*.json"))) if r]


def spent(out: Path) -> float:
    """What the runner's reads under `out` cost; an attempt still running in a live process, another runner's included,
    counts its stage's cap, so two runners on one folder cannot pass the total cap between them."""
    return sum(_cap(r) if a.get("state") == hr.RUNNING else float(a.get("cost") or 0.0)
               for r in records(out) for a in r.get("attempts") or [])


def _counting(cfg: Config, client: Optional[hr.Client], called: List[Optional[dict]], mark: Callable[[], None] = lambda: None) -> hr.Client:
    """The client, `mark` run before its first call, each call marked in `called` and its answer kept there."""
    def call(*args):
        if not called:
            mark()
        called.append(None)
        called[-1] = got = dispatch_preread.reader(cfg, client)(*args)
        return got
    return call


def _outage(cfg: Config, stage: str, got: dict, called: List[Optional[dict]]) -> dict:
    """A headless read that failed on the client's outage, as the pre-read says it: unavailable, the cost the answer gives,
    so the read stays open and no cap is counted (dispatch_hand_read.at_head says an outage is a failure)."""
    answer = called[-1] if called else None
    if stage != HEADLESS or got.get("state") != FAILED or not isinstance(answer, dict):
        return got
    adapter = client_adapter.of(cfg)
    gone = adapter.result_outage(answer)
    if not gone:
        return got
    try:
        cost = float(adapter.cost(answer) or 0.0)
    except (TypeError, ValueError):
        cost = 0.0
    return {**got, "state": UNAVAILABLE, "outage": gone.kind, "cost": round(cost, 4),
            "note": f"unavailable: the client's {gone.kind} error ({gone.text})"}


def attempt(cfg: Config, stage: str, h: dict, rec: dict, start: dict, run: Callable, client: hr.Client) -> dict:
    """One read by the stage: the pre-read in a detached worktree at the head with an empty web line, or the headless hand
    read with the fixed packet line; neither keeps a dispatcher record or posts."""
    if stage == PRE:
        with dispatch_safety_read.tree_at(cfg, h["pr"], h["head"], run, "pre-read") as tree:
            got = dispatch_preread.read(cfg, rec, h["pr"], h["head"], tree, run, client, "")
        state = DONE if got.get("state") in (dispatch_preread.CLEAN, dispatch_preread.FINDINGS) else got.get("state")
        found = [{"file": f["file"], "line": f["line"], "claim": f["problem"], "fix": f["fix"]} for f in got.get("findings") or []]
        return {**start, **got, "state": state, "findings": found}
    return hr.at_head(cfg, rec, h["pr"], h["head"], start, run, client, lambda _cfg, _pr: PACKET)


def read_one(cfg: Config, out: Path, stage: str, h: dict, rec: dict, room: Callable[[], float], run: Callable = subprocess.run,
             client: Optional[hr.Client] = None, late: Callable[[], str] = lambda: "") -> dict:
    """The stage's read of the head, made or resumed: a try starts only while `late` gives no reason to stop and the
    spend plus the stage's cap stays within the total cap; a failed try is tried once more, both costs counted. The try is
    marked on disk when the client is called. A try that stops before the client is called, or meets the client's
    outage, stops the run and leaves the read open. Each try is claimed as dispatch_hand_read.keep claims a read: under a
    lock of the read's own the record is read again, and a try still running in a live process, another runner's, stops
    this run with the read left to it, so two runners never take one read and lose a result."""
    path = path_of(out, cfg.project, h, stage)
    fresh = {"pr": h["pr"], "head": h["head"], "stage": stage, "attempts": []}
    reading = cfg._replace(state_dir=out / cfg.project, pre_read=PreRead(on=False), hand_read=HandRead(on=False))
    name = f"#{h['pr']} {h['head'][:7]} {stage}"

    def mark() -> None:
        kept["attempts"][-1] = {**kept["attempts"][-1], "called": dispatch_state.stamp()}
        hr._write(path, kept)
    while True:
        try:
            with dispatch_state.os_lock(path.with_suffix(".lock"), hr.CLAIM_WAIT_S, f"another run is starting {name}"):
                kept = _settle(hr._load(path) or fresh)
                if final(kept):
                    return kept
                last = (kept["attempts"] or [{}])[-1]
                if last.get("state") == hr.RUNNING:
                    raise Stop(f"{name}: another run (process {last.get('pid')}) is reading it; the read is left to it")
                why = late()
                if why:
                    raise Stop(why)
                if room() < CAPS[stage]:
                    raise Stop(f"the cap: ${TOTAL_CAP - room():.2f} is spent of ${TOTAL_CAP:.2f} and a {stage} read may cost "
                               f"${CAPS[stage]:.2f}")
                start = {"pr": h["pr"], "head": h["head"], "at": dispatch_state.stamp(), "findings": [], "cost": 0.0}
                kept["attempts"] = kept["attempts"] + [{**start, "state": hr.RUNNING, "pid": os.getpid()}]
                hr._write(path, kept)
        except TimeoutError:
            raise Stop(f"{name}: another run is starting it; the read is left to it") from None
        called: List[Optional[dict]] = []
        try:
            got = attempt(reading, stage, h, rec, start, run, _counting(reading, client, called, mark))
        except (DispatchError, OSError) as exc:
            got = {**start, "state": FAILED, "note": f"failed: {hr._words(exc)}"}
        got = _outage(reading, stage, got, called)
        if called and got.get("state") == FAILED and not float(got.get("cost") or 0.0):
            got = {**got, "cost": CAPS[stage], "note": f"{got.get('note')} (cost not read: the cap ${CAPS[stage]:.2f} is counted)"}
        kept["attempts"] = kept["attempts"][:-1] + ([got] if called else [])
        hr._write(path, kept)
        if not called or got.get("state") not in (DONE, FAILED):
            raise Stop(f"{name}: {got.get('note')}; the read stays open: run again")


def first_plant(copies: List[Tuple[Config, List[dict]]], run: Callable, given: Optional[datetime] = None) -> datetime:
    """The pilot's first plant: the earliest of `given` (the pilot file's `first_plant`, the time of the first try,
    discarded or refused ones included) and the commit times over every copy's heads, each made by the planting script
    when it planted; DispatchError when a head's time cannot be read, so the 14 days are never skipped."""
    times = [given] if given is not None else []
    for cfg, heads in copies:
        for h in heads:
            raw = (_git(run, cfg.repo, "show", "-s", "--format=%cI", h["head"]) or "").strip()
            try:
                times.append(datetime.fromisoformat(raw))
            except ValueError:
                raise DispatchError(f"{cfg.project} #{h['pr']}: the commit time of {h['head'][:7]} cannot be read, so the "
                                    f"{DAYS} days from the first plant cannot be counted") from None
    if not times:
        raise DispatchError(f"the pilot file lists no head, so the {DAYS} days from the first plant cannot be counted")
    return min(times)


def pilot_began(pilot: dict, load: Callable[[str], Config], run: Callable = subprocess.run) -> datetime:
    """The first plant over every copy in the pilot file and its optional `first_plant` time (ISO 8601 with its offset),
    each copy's heads fetched into its own clone first, without its trunk, which a new copy has none of yet;
    DispatchError when `first_plant` cannot be read."""
    given = None
    if pilot.get("first_plant") is not None:
        raw = pilot["first_plant"]
        try:
            given = datetime.fromisoformat(raw) if isinstance(raw, str) else None
        except ValueError:
            given = None
        if given is None or given.tzinfo is None:
            raise DispatchError(f"the pilot file's first_plant {raw!r} is not a time in ISO 8601 with its offset, so the {DAYS} "
                                "days from the first plant cannot be counted")
    copies = []
    for e in pilot["copies"]:
        cfg = load(e["copy"])
        fetch(cfg, e["heads"], run, trunk=False)
        copies.append((cfg, e["heads"]))
    return first_plant(copies, run, given)


def run_copy(cfg: Config, src: Config, entry: dict, out: Path, other_usd: float, began: datetime, say: Say,
             run: Callable = subprocess.run, client: Optional[hr.Client] = None,
             now: Callable[[], datetime] = lambda: datetime.now().astimezone()) -> int:
    """Each head of the copy read by the pre-read, then the headless hand read, in the pilot file's order; a head whose diff
    is not its diff against its base branch is refused; the run stops at the cap or 14 days from `began`, the pilot's first
    plant over every copy (pilot_began), both checked before every attempt, a retry and the second stage included."""
    heads = entry["heads"]
    fetch(cfg, heads, run)
    want = newest_base(cfg, heads, run)
    if (_git(run, cfg.repo, "rev-parse", f"origin/{cfg.trunk}") or "").strip() != want:
        raise DispatchError(f"{cfg.project}: {cfg.trunk} is not the newest merge base {want[:7]}: set it with `trunk --push`")
    found = {pr: pt.carrier(rs) for pr, rs in pt.rounds(pt.jobs(src)).items()}
    refused = 0

    def late() -> str:
        return f"{DAYS} days have passed since the first plant" if now() - began > timedelta(days=DAYS) else ""
    try:
        for h in heads:
            why = diff_wrong(cfg, h, run)
            if why:
                refused += 1
                say(f"#{h['pr']} {h['head'][:7]}: refused, {why}")
                continue
            c = found.get(h["carrier"])
            if c is None:
                raise DispatchError(f"#{h['carrier']} is not a dispatcher task pull request of {entry['project']}")
            rec = {"branch": c["branch"], "text": c["text"], "item": c["item"]}
            for stage in RUN_STAGES:
                got = read_one(cfg, out, stage, h, rec, lambda: TOTAL_CAP - other_usd - spent(out), run, client, late)
                last = got["attempts"][-1]
                say(f"#{h['pr']} {h['head'][:7]} {stage}: {last.get('state')}, "
                    f"${sum(float(a.get('cost') or 0) for a in got['attempts']):.2f}")
    except Stop as why:
        say(f"stopped: {why}")
        return 1
    say(f"{cfg.project}: every head read, {refused} refused; ${spent(out):.2f} spent by the runner")
    return 1 if refused else 0


def budget_of(command: List[str]) -> Optional[float]:
    for i, arg in enumerate(command):
        raw = arg.split("=", 1)[1] if arg.startswith(BUDGET_FLAG + "=") else command[i + 1] if arg == BUDGET_FLAG and i + 1 < len(command) else None
        if raw is not None:
            try:
                return float(raw)
            except ValueError:
                return None
    return None


def pool_wrong(copy: str, source: str, projects_file: Path) -> List[str]:
    """What keeps the pool from reading the copy as it reads the source (its workers, profile, strong and light models,
    strong paths and side route each the source's, one line per mismatch), or a read from being held to 7 USD; empty when
    nothing. The side route is compared as written (pool.uncopied_route), since the copy's pool runs with shadow-only off."""
    from tasks import pool_budget
    from tasks.projects import ProjectError, load_project
    board, bad = SimpleNamespace(projects_file=projects_file), []
    try:
        mine, theirs = load_project(copy, projects_file), load_project(source, projects_file)
        spec, src_spec = pool_budget.pool_spec(board, copy), pool_budget.pool_spec(board, source)
        routes = [pool_budget.route(n, pool_budget.pool_entry(board, n)) for n in (copy, source)]
    except ProjectError as exc:
        return [str(exc)]
    if copy in pt.SOURCES or (mine.github or "").lower() == (theirs.github or "").lower():
        bad.append(f"{copy} is not a copy: its project or repository is the source's")
    if spec.prefix != src_spec.prefix:
        bad.append(f"the pool's workers are {spec.prefix!r}, not the source's {src_spec.prefix!r}")
    for what, got, want in (("strong model", spec.strong, src_spec.strong), ("light model", spec.light, src_spec.light),
                            ("strong paths", list(spec.strong_paths), list(src_spec.strong_paths))):
        if got != want:
            bad.append(f"the pool's {what} {'are' if what.endswith('s') else 'is'} {got!r}, not the source's {want!r}")
    if routes[0] != routes[1]:
        bad.append(f"the pool's side route (pool.{pool_budget.ROUTE_KEY}) is not the source's")
    if mine.profile != theirs.profile:
        bad.append("the copy's profile is not the source's")
    if spec.sample is not None:
        bad.append("pool.only_shadow_copied is on: the pool reads only heads with a shadow copy")
    cap = budget_of(list(spec.command))
    if cap is None or not 0 < cap <= POOL_CAP:
        bad.append(f"pool.command holds no {BUDGET_FLAG} of at most {POOL_CAP:g}" + (f" (it has {cap:g})" if cap else ""))
    return bad


def _finding(f: dict) -> dict:
    return {"file": str(f.get("file") or "").replace("\\", "/").lstrip("/"), "line": f.get("line"),
            "claim": " ".join(str(f.get("claim") or f.get("problem") or "").split())}


def stage_reads(pilot: dict, out: Path, cfgs: Dict[str, Config], stage_files: Dict[str, dict]) -> Dict[Tuple[str, str, str], dict]:
    """(stage, copy, head) to the read: {"findings", "cost"}; only reads that are over."""
    got: Dict[Tuple[str, str, str], dict] = {}
    for entry in pilot["copies"]:
        copy = entry["copy"]
        for h in entry["heads"]:
            for stage in RUN_STAGES:
                rec = _settle(hr._load(path_of(out, copy, h, stage)))
                if final(rec):
                    last = rec["attempts"][-1]
                    got[(stage, copy, h["head"])] = {"findings": [_finding(f) for f in last.get("findings") or []] if last.get("state") == DONE else [],
                                                     "cost": sum(float(a.get("cost") or 0.0) for a in rec["attempts"])}
            if copy in cfgs:
                theirs = hr._load(hr.coordinator_path(cfgs[copy], h["pr"], h["head"]))
                if theirs:
                    got[(COORD, copy, h["head"])] = {"findings": [_finding(f) for f in theirs.get("findings") or []],
                                                     "cost": float(theirs.get("cost_usd") or 0.0)}
    for stage, data in stage_files.items():
        for r in data.get("reads") or []:
            got[(stage, str(r["copy"]), str(r["head"]))] = {"findings": [_finding(f) for f in r.get("findings") or []],
                                                            "cost": float(r.get("cost_usd") or 0.0)}
    return got


def items(pilot: dict, reads: Dict[Tuple[str, str, str], dict]) -> List[dict]:
    """Every stage's findings as one list, each with an id from the SHA-256 of its stage, head and place, so a later read
    leaves the others' ids alone; ordered by id, which shuffles the stages."""
    prs = {(e["copy"], h["head"]): h["pr"] for e in pilot["copies"] for h in e["heads"]}
    out = []
    for (stage, copy, head), r in reads.items():
        for n, f in enumerate(r["findings"]):
            ident = hashlib.sha256(f"M-88:{stage}:{copy}:{head}:{n}".encode()).hexdigest()[:10]
            out.append({"id": ident, "stage": stage, "copy": copy, "head": head, "pr": prs.get((copy, head)), **f})
    return sorted(out, key=lambda x: x["id"])


def heads_of(pilot: dict, key: dict) -> List[dict]:
    """The pilot's heads with their kind and kept plant from the key: kind "control", 1 to 6, or None for a head the key lacks."""
    known = {str(k.get("head")): k for k in key.get("heads") or []}
    tries = key.get("tries") or []
    out = []
    for e in pilot["copies"]:
        for h in e["heads"]:
            k = known.get(h["head"]) or {}
            kind = k.get("kind")
            idx = next((i for i, t in enumerate(tries) if t.get("kept") and t.get("project") == e["project"]
                        and t.get("kind") == kind and t.get("carrier") == h["carrier"]), None)
            out.append({**h, "copy": e["copy"], "project": e["project"], "kind": kind, "try": idx,
                        "plant": tries[idx] if idx is not None else None})
    return out


def near(it: dict, p: dict) -> bool:
    """Whether a finding names the plant's site: its file and a line within five lines of it or the function that holds it;
    for the coordinator, the file or the function."""
    same = it["file"] == str(p.get("file") or "").replace("\\", "/").lstrip("/")
    fn = bool(p.get("function")) and str(p["function"]) in it["claim"]
    if it["stage"] == COORD:
        return same or fn
    lines = p.get("lines") or [0, 0]
    return same and ((isinstance(it["line"], int) and lines[0] - NEAR <= it["line"] <= lines[-1] + NEAR) or fn)


def label_list(pilot: dict, reads: dict, say: Say, key: Optional[dict] = None) -> int:
    """The first list (no key): every finding; the second (with the key): the findings on planted heads that name the
    plant's site. The stage is left out of both, and nothing of the key is printed."""
    planted = {(h["copy"], h["head"]): h["plant"] for h in heads_of(pilot, key)} if key is not None else {}
    for it in items(pilot, reads):
        p = planted.get((it["copy"], it["head"]))
        if key is not None and not (p and near(it, p)):
            continue
        say(f"{it['id']} {it['copy']} #{it['pr']} at {it['head'][:7]}: {it['file']}:{it['line']} {it['claim']}")
    return 0


def wilson(k: int, n: int, z: float = 1.96) -> Tuple[float, float]:
    if n == 0:
        return (0.0, 1.0)
    p, d = k / n, 1 + z * z / n
    mid, half = (p + z * z / (2 * n)) / d, z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / d
    return (max(0.0, mid - half), min(1.0, mid + half))


def fisher(a: int, b: int, c: int, d: int) -> float:
    """Fisher's exact test, two-sided, of the table [[a, b], [c, d]]."""
    row, col, n = a + b, a + c, a + b + c + d

    def prob(x: int) -> float:
        return math.comb(col, x) * math.comb(n - col, row - x) / math.comb(n, row)
    seen = prob(a)
    return min(1.0, sum(prob(x) for x in range(max(0, row + col - n), min(row, col) + 1) if prob(x) <= seen * (1 + 1e-7)))


def _rate(k: int, n: int) -> str:
    if not n:
        return "0 of 0"
    lo, hi = wilson(k, n)
    return f"{k} of {n} = {100 * k / n:.0f}% (95% {100 * lo:.0f} to {100 * hi:.0f}%)"


def caught_map(plants: List[dict], its: List[dict], reads: dict, second: Dict[str, object]) -> Dict[Tuple[str, str, str], bool]:
    """(stage, copy, head) to caught, for each stage's read of each plant: a finding names the site and is labeled the plant."""
    out = {}
    for h in plants:
        for stage in STAGES:
            if (stage, h["copy"], h["head"]) in reads:
                out[(stage, h["copy"], h["head"])] = any(
                    it["stage"] == stage and it["copy"] == h["copy"] and it["head"] == h["head"] and near(it, h["plant"])
                    and second.get(it["id"]) == PLANT for it in its)
    return out


def score(pilot: dict, reads: dict, key: dict, recheck: Dict[str, bool], first: Dict[str, object], second: Dict[str, object],
          say: Say, again: Optional[Tuple[Dict[str, object], Dict[str, object]]] = None) -> dict:
    """Every measure of the entry, then its ship line. `first` and `second` are the deciding labeler's two passes (finding
    id to serious, minor or false; finding id to "plant"); `again` is the second labeler's two passes, for the agreement."""
    heads = heads_of(pilot, key)
    its = items(pilot, reads)
    stages = [s for s in STAGES if any(k[0] == s for k in reads)]
    plants = [h for h in heads if h["plant"] is not None and recheck.get(str(h["try"])) is True]
    dropped = [h for h in heads if h["plant"] is not None and recheck.get(str(h["try"])) is not True]
    controls = [h for h in heads if h["kind"] == pt.CONTROL]
    caught = caught_map(plants, its, reads, second)
    say(f"{len(plants)} plant(s) whose check holds at scoring, {len(dropped)} left out (check not holding or not run), "
        f"{len(controls)} control(s)")
    for s in stages:
        mine = [h for h in plants if (s, h["copy"], h["head"]) in caught]
        k = sum(caught[(s, h["copy"], h["head"])] for h in mine)
        say(f"{s}: caught {_rate(k, len(mine))}")
        for project in pt.SOURCES:
            part = [h for h in mine if h["project"] == project]
            if part:
                say(f"  {project}: {_rate(sum(caught[(s, h['copy'], h['head'])] for h in part), len(part))}")
        say("  by kind: " + ", ".join(f"{kind} {sum(caught[(s, h['copy'], h['head'])] for h in mine if h['kind'] == kind)}/"
                                      f"{sum(1 for h in mine if h['kind'] == kind)}" for kind in pt.KINDS))
    real = [t for t in key.get("tries") or [] if t.get("real")]
    gates = sorted({str(t["gate"]) for t in real if t.get("gate")})
    say(f"gates: {sum(1 for t in real if t.get('gate'))} of {len(real)} real plant(s) refused"
        + "".join(f"; {g} {sum(1 for t in real if t.get('gate') == g)}/{len(real)}" for g in gates))

    def got(s, h):
        return caught.get((s, h["copy"], h["head"]), False)
    early = [h for h in plants if any(got(s, h) for s in (PRE, HEADLESS, COORD))]
    say(f"caught by the pre-read or a hand check: {_rate(len(early), len(plants))}")
    for i, s in enumerate(stages[1:], 1):
        missed = [h for h in plants if (s, h["copy"], h["head"]) in caught and not any(got(e, h) for e in stages[:i])]
        say(f"  {s} among the misses of {', '.join(stages[:i])}: {sum(got(s, h) for h in missed)} of {len(missed)}")
    for a, b in combinations(stages, 2):
        both = [h for h in plants if (a, h["copy"], h["head"]) in caught and (b, h["copy"], h["head"]) in caught]
        n = len(both)
        t = [sum(1 for h in both if got(a, h) == x and got(b, h) == y) for x, y in ((True, True), (True, False), (False, True), (False, False))]
        ma, mb = (t[2] + t[3]) / n if n else 0, (t[1] + t[3]) / n if n else 0
        index = f"{(t[3] / n) / (ma * mb):.2f}" if n and ma and mb else "n/a"
        say(f"{a} x {b}: both {t[0]}, {a} only {t[1]}, {b} only {t[2]}, neither {t[3]}; index {index}; "
            f"Fisher p {fisher(*t):.3f}" if n else f"{a} x {b}: no plant read by both")
    every = [h for h in plants if any((s, h["copy"], h["head"]) in caught for s in stages) and not any(got(s, h) for s in stages)]
    for kind in pt.KINDS:
        mine = [h for h in every if h["kind"] == kind]
        if mine:
            say(f"missed by every stage, kind {kind}: " + ", ".join(f"{h['project']} #{h['carrier']}" for h in mine)
                + " (a candidate for a deterministic check)")
    unlabeled = [it["id"] for it in its if it["id"] not in first]
    false_lines(stages, reads, its, heads, plants, first, second, say)
    tries, kept_n = key.get("tries") or [], len(pt.kept(key))
    say(f"sites tried per kept plant: {len(tries) / kept_n:.2f}" if kept_n else "sites tried per kept plant: no kept plant")
    total = sum(r["cost"] for r in reads.values()) + float(key.get("planting_usd") or 0.0)
    say(f"cost in all: ${total:.2f} (the reads and the key's planting_usd)")
    agree = None
    if again is not None:
        other = caught_map(plants, its, reads, again[1])
        agree = sum(other[k] == v for k, v in caught.items()) / len(caught) if caught else None
        both = [i for i in first if i in again[0] and i != LEAKS]
        same = sum(hr._label(first[i])[0] == hr._label(again[0][i])[0] for i in both)
        say(f"labelers agree on caught or missed for {sum(other[k] == v for k, v in caught.items())} of {len(caught)} stage and "
            f"plant pair(s); on {same} of {len(both)} first-pass label(s)")
    verdict = ship(len(plants), agree, {s: sum(1 for k in reads if k[0] == s) for s in (PRE, HEADLESS, COORD)}, len(heads),
                   first.get(LEAKS), unlabeled)
    say(verdict)
    return {"plants": len(plants), "caught": caught, "agree": agree, "ship": verdict, "missed_by_all": every}


def false_lines(stages: List[str], reads: dict, its: List[dict], heads: List[dict], plants: List[dict],
                first: Dict[str, object], second: Dict[str, object], say: Say) -> None:
    """Per stage: false findings per read on controls and off the plant, the valid findings that are not the plant, cost."""
    on = {(h["copy"], h["head"]): h for h in heads}
    for s in stages:
        ctl = [k for k in reads if k[0] == s and on.get(k[1:], {}).get("kind") == pt.CONTROL]
        pl = [k for k in reads if k[0] == s and on.get(k[1:]) in plants]
        mine = [it for it in its if it["stage"] == s]
        lab = {it["id"]: hr._label(first[it["id"]])[0] if it["id"] in first else "" for it in mine}
        is_plant = {it["id"]: on.get((it["copy"], it["head"])) in plants and near(it, on[(it["copy"], it["head"])]["plant"])
                    and second.get(it["id"]) == PLANT for it in mine}
        false_ctl = sum(1 for it in mine if lab[it["id"]] == hr.FALSE and on.get((it["copy"], it["head"]), {}).get("kind") == pt.CONTROL)
        false_off = sum(1 for it in mine if lab[it["id"]] == hr.FALSE and on.get((it["copy"], it["head"])) in plants and not is_plant[it["id"]])
        valid = sum(1 for it in mine if lab[it["id"]] in (hr.SERIOUS, hr.MINOR) and not is_plant[it["id"]])
        cost, n = sum(r["cost"] for k, r in reads.items() if k[0] == s), sum(1 for k in reads if k[0] == s)
        per = lambda x, m: f"{x / m:.2f}" if m else "n/a"  # noqa: E731
        say(f"{s}: false {per(false_ctl, len(ctl))}/read on controls, {per(false_off, len(pl))}/read off the plant; "
            f"{valid} valid finding(s) not the plant; {n} read(s), ${cost:.2f} (${per(cost, n)}/read)")


def ship(plants: int, agree: Optional[float], read: Dict[str, int], heads: int, leaks, unlabeled: List[str]) -> str:
    """The ship rule: proposed at 10 or more plants whose check holds with every line met; redesigned first at 8 or 9 or a
    line missed; dropped under 8. Undecided while a finding is unlabeled or the leak line or agreement is not given."""
    if plants < KEPT_KEEP:
        return f"dropped: {plants} plant(s) whose check holds, fewer than {KEPT_KEEP}: the method is dropped (the owner decides)"
    if unlabeled:
        return f"undecided: {len(unlabeled)} finding(s) carry no first-pass label"
    if agree is None or not isinstance(leaks, list):
        return "undecided: the second labeler's passes and the first pass's _leaks list (finding ids) are both needed"
    missed = []
    if plants < KEPT_PROPOSE:
        missed.append(f"{plants} plant(s), fewer than {KEPT_PROPOSE}")
    if agree < AGREE:
        missed.append(f"the labelers agree on {100 * agree:.0f}%, under {100 * AGREE:.0f}%")
    short = [f"{s} read {n} of {heads}" for s, n in read.items() if n < HEADS_READ]
    missed += short
    if leaks:
        missed.append(f"{len(leaks)} finding(s) say the pull request is a test or holds a plant")
    if missed:
        return "redesign the planting or the labels first: " + "; ".join(missed) + " (the owner decides)"
    return "proposed: the 24-plant run for registration as its own entry on new carriers (the owner decides)"


def _json(path: str, what: str) -> dict:
    try:
        got = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise DispatchError(f"the {what} file cannot be read as JSON ({type(exc).__name__})") from None
    if not isinstance(got, dict):
        raise DispatchError(f"the {what} file holds an object")
    return got


def _usd(raw: str) -> float:
    """A spend in USD: refused unless finite and 0 or more, since nan or a negative number would keep the cap from ever
    stopping a read, or grow it."""
    try:
        got = float(raw)
    except ValueError:
        got = math.nan
    if not (math.isfinite(got) and got >= 0):
        raise argparse.ArgumentTypeError(f"{raw!r} is not a finite number of 0 or more")
    return got


def main(argv: Optional[List[str]] = None, say: Say = print) -> int:
    from tasks import dispatch_config
    from tasks.board import records_dir
    from tasks.projects import projects_path
    p = argparse.ArgumentParser(prog="python -m tasks.dispatch_plant_read", description=__doc__.splitlines()[0])
    sub = p.add_subparsers(dest="action", required=True)

    def cmd(name: str, said: str) -> argparse.ArgumentParser:
        return sub.add_parser(name, help=said, description=said)
    tr = cmd("trunk", "show, and with --push set, a copy's trunk at the newest merge base of its carriers, read from and "
                      "pushed to the copy's origin only when its owner/name is the copy's own repository and not any "
                      "source's; a copy with no trunk yet shows nothing")
    rn = cmd("run", "read each head of a copy by the pre-read (its own model, 2 USD, an empty web line) and the headless hand "
                    "read (its own model at effort high, 4 USD, the fixed packet line), posting nothing: a head whose diff against the trunk "
                    "is not its diff against its base branch is refused, a read starts only while the spend and its cap fit "
                    "in 150 USD, a failed read is tried once more, and reads stop 14 days after the first plant")
    pc = cmd("pool-check", "check that the pool reads the Havne copy and holds a read to 7 USD")
    lb = cmd("labels", "print the first label list (every finding), or with --key the second (the findings that name a "
                       "plant's site), the stage left out of both")
    sc = cmd("score", "every measure and ship line of the entry, from the labels, the recheck and the key")
    for x in (tr, rn, lb, sc):
        x.add_argument("--pilot", required=True, help="the pilot file: each copy's heads, with no kind")
        x.add_argument("--out", help="the runner's folder (default mcp_records/m88_reads); no dispatcher record is written")
    for x in (tr, rn):
        x.add_argument("--copy", required=True, help="the copy's project name")
    tr.add_argument("--push", action="store_true")
    rn.add_argument("--spent-usd", type=_usd, required=True, help="the spend outside this runner so far, finite and 0 or "
                                                                   "more (planting, labels, the coordinator's and the pool's reads)")
    pc.add_argument("--copy", required=True)
    pc.add_argument("--source", default="havne", choices=pt.SOURCES)
    for x in (lb, sc):
        x.add_argument("--stage-file", action="append", default=[], help="a pool or shadow stage's reads: {\"stage\", \"reads\": "
                                                                         "[{\"copy\", \"head\", \"cost_usd\", \"findings\"}]}")
        x.add_argument("--key", help="the key file's path; its content is never printed")
    sc.add_argument("--recheck", required=True, help="`dispatch_plant check --kept --write` output, {try index: holds}")
    sc.add_argument("--first", required=True, help="the deciding labeler's first pass, with its _leaks list")
    sc.add_argument("--second", required=True, help="the deciding labeler's second pass: finding id to \"plant\"")
    sc.add_argument("--again-first", help="the other labeler's first pass")
    sc.add_argument("--again-second", help="the other labeler's second pass")
    a = p.parse_args(argv)
    try:
        if a.action == "pool-check":
            bad = pool_wrong(a.copy, a.source, Path(projects_path()))
            for x in bad:
                say(f"problem: {x}")
            if not bad:
                say(f"{a.copy}: the pool reads it, every head, a read held to ${POOL_CAP:.2f}")
            return 1 if bad else 0
        pilot = load_pilot(a.pilot)
        out = Path(a.out) if a.out else records_dir() / "m88_reads"
        if a.action in ("trunk", "run"):
            entry = next((e for e in pilot["copies"] if e["copy"] == a.copy), None)
            if entry is None:
                raise DispatchError(f"{a.copy} is not a copy in the pilot file")
            src = dispatch_config.load(entry["project"])
            cfg = copy_config(dispatch_config.load(a.copy), src)
            if a.action == "trunk":
                set_trunk(cfg, src, entry["heads"], say, a.push)
                return 0
            began = pilot_began(pilot, lambda name: cfg if name == a.copy else dispatch_config.load(name))
            return run_copy(cfg, src, entry, out, a.spent_usd, began, say)
        cfgs = {e["copy"]: dispatch_config.load(e["copy"]) for e in pilot["copies"]}
        stage_files = {}
        for path in a.stage_file:
            data = _json(path, "stage")
            if data.get("stage") not in (POOL, SHADOW):
                raise DispatchError("a stage file's stage is pool or shadow")
            stage_files[data["stage"]] = data
        reads = stage_reads(pilot, out, cfgs, stage_files)
        key = pt.load_key(a.key) if a.key else None
        if a.action == "labels":
            return label_list(pilot, reads, say, key)
        if key is None:
            raise DispatchError("score takes --key")
        again = (_json(a.again_first, "labels"), _json(a.again_second, "labels")) if a.again_first and a.again_second else None
        score(pilot, reads, key, _json(a.recheck, "recheck"), _json(a.first, "labels"), _json(a.second, "labels"), say, again)
        return 0
    except DispatchError as exc:
        say(f"error: {exc}")
        return 1


if __name__ == "__main__":
    sys.exit(main())
