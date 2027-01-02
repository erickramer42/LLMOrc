"""M-89's replay of the M-86 reader (dispatch_hand_read.at_head) on Havne's past heads: order, reads, label list and score."""

import argparse
import hashlib
import json
import math
import os
import random
import subprocess
import sys
from datetime import datetime, timedelta
from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple

from tasks import dispatch_hand_read as hr
from tasks import dispatch_preread, dispatch_state
from tasks.dispatch_config import Config, DispatchError, HandRead

REFERENCE = Path(__file__).resolve().parent.parent / "eval_harness" / "m89_reference.json"
MODELS = ("opus", "fable")
EFFORT, READ_CAP, PAIR_CAP, DAYS = "high", 4.0, 16.0, 14
PREDICTED_PAIR = (2.3, 6.0)
PACKET = ("The hand-check packet is left out of this replay: `round --pr` reads today's reviews and CI, which come after "
          "this head.")
NON_SAFETY, SAFETY, CONTROL = "non-safety", "safety", "control"
MERGE_ONLY, TESTS_DOCS, CODE = "merge-only", "tests-or-docs", "code"
LIGHT_DIRS = ("tests/", "docs/", "changelog.d/")
REGISTERED = {"heads": 33, "defects": 63, NON_SAFETY: (23, 32, 21), SAFETY: (10, 31, 4), "controls": 53,
              "first_controls": [368, 229, 489, 247, 329]}
FINDING, REF = "finding", "reference"
Say = Callable[[str], None]


def load(path: Path = REFERENCE) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def sample(data: dict) -> List[dict]:
    """The heads in the entry's order: the non-safety reference heads, the safety ones, then the controls in their order."""
    refs = [{**h, "kind": SAFETY if h["safety"] else NON_SAFETY} for h in data["heads"]]
    return ([h for h in refs if h["kind"] == NON_SAFETY] + [h for h in refs if h["kind"] == SAFETY]
            + [{**c, "kind": CONTROL, "defects": []} for c in data["controls"]])


def control_order(prs: List[int]) -> List[int]:
    return sorted(prs, key=lambda n: hashlib.sha256(f"M-89:{n}".encode()).hexdigest())


def _jobs(cfg: Config) -> List[dict]:
    return [r for r in (hr._load(p) for p in sorted((cfg.state_dir / "jobs").glob("*.json"))) if r]


def _hand_checks(cfg: Config, reviews: Path) -> List[dict]:
    got = [hr._load(p) for p in sorted(reviews.glob(f"{cfg.github.replace('/', '__')}_pr*.hand_check.json"))]
    return [r for r in got if isinstance(r.get("pr"), int) and r.get("head")]


def _person(job: dict) -> bool:
    """A fix round from a person's note: not a resume, not started by the pre-read, the ready check or a stale fix."""
    return bool(job.get("owner_note")) and not job.get("resumes") and not job.get("started_by") and not job.get("fix_asked")


def _note_head(job: dict, jobs: List[dict]) -> str:
    """The head a note was written on: the head it names (its first 8 characters), else the head of its item's last round
    before it."""
    before = [j for j in jobs if j.get("item") == job.get("item") and int(j.get("round") or 0) < int(job.get("round") or 0)
              and j.get("head")]
    return str(max(before, key=lambda j: int(j.get("round") or 0))["head"]) if before else ""


def check(cfg: Config, data: dict, reviews: Path) -> List[str]:
    """What the data file gets wrong against the job and hand-check records and the entry's counts: empty when nothing."""
    jobs, hcs, bad = _jobs(cfg), _hand_checks(cfg, reviews), []
    for h in data["heads"]:
        at = f"#{h['pr']}/{'blocker' if h['blocker'] else h['round']}"
        if h["blocker"]:
            rec = next((r for r in hcs if r["pr"] == h["pr"] and r["head"] == h["head"] and r.get("blockers")), None)
            if rec is None or len(rec["blockers"]) != len(h["defects"]):
                bad.append(f"{at}: no hand-check record at {h['head'][:7]} with {len(h['defects'])} blocker(s)")
            continue
        job = next((j for j in jobs if j.get("pr") == h["pr"] and j.get("round") == h["round"] and _person(j)), None)
        if job is None:
            bad.append(f"{at}: no fix round from a person's note in the job records")
            continue
        named = h["head"][:8] in str(job["owner_note"])
        if not (named or h["head"] == _note_head(job, jobs)):
            bad.append(f"{at}: {h['head'][:7]} is neither the head the note names nor its item's last head before it")
    blockers = {r["pr"] for r in hcs if r.get("blockers")}
    fixed = {j.get("pr") for j in jobs if _person(j)}
    last: Dict[int, str] = {}
    for r in sorted(hcs, key=lambda r: str(r.get("recorded_utc") or r.get("held_utc") or "")):
        last[r["pr"]] = r["head"]
    out = set(blockers) | {h["pr"] for h in data["heads"]} | fixed | set(data.get("left_out") or [])
    want = [{"pr": p, "head": last[p]} for p in control_order([p for p in last if p not in out])]
    if [{"pr": c["pr"], "head": c["head"]} for c in data["controls"]] != want:
        bad.append(f"the controls are not the {len(want)} the hand-check records give, in their order")
    return bad + counts_wrong(data)


def tally(data: dict) -> dict:
    out = {"heads": len(data["heads"]), "defects": sum(len(h["defects"]) for h in data["heads"]), "controls": len(data["controls"]),
           "first_controls": [c["pr"] for c in data["controls"][:5]]}
    for kind, safe in ((NON_SAFETY, False), (SAFETY, True)):
        part = [h for h in data["heads"] if bool(h["safety"]) == safe]
        out[kind] = (len(part), sum(len(h["defects"]) for h in part), len({h["pr"] for h in part}))
    return out


def counts_wrong(data: dict) -> List[str]:
    got = tally(data)
    return [f"{k}: {got[k]} where the entry registers {v}" for k, v in REGISTERED.items() if got[k] != v]


def dry_run(data: dict, say: Say, problems: List[str]) -> int:
    """The sample, its order and the projected spend of every pair at the predicted pair costs and at PAIR_CAP; no model
    is called. There is no total cap (M-89, amended 2026-12-28): every head is read."""
    t, heads = tally(data), sample(data)
    say(f"M-89 sample: {t['heads']} reference heads with {t['defects']} defects (non-safety {t[NON_SAFETY][0]} heads, "
        f"{t[NON_SAFETY][1]} defects, {t[NON_SAFETY][2]} pull requests; safety {t[SAFETY][0]} heads, {t[SAFETY][1]} defects, "
        f"{t[SAFETY][2]} pull requests), {t['controls']} controls (first {', '.join(map(str, t['first_controls']))})")
    for n, h in enumerate(heads, 1):
        say(f"  {n:2}. {h['kind']:10} #{h['pr']} {h['head'][:12]} {len(h['defects'])} defect(s): " + ", ".join(MODELS))
    say(f"{2 * len(heads)} reads; caps: ${READ_CAP:.2f} a read, ${PAIR_CAP:.2f} a pair, no total cap")
    for cost in (*PREDICTED_PAIR, PAIR_CAP):
        say(f"at ${cost:.2f} a pair: {len(heads)} pairs, ${cost * len(heads):.2f} in all")
    for p in problems:
        say(f"problem: {p}")
    return 1 if problems else 0


def path_of(out: Path, h: dict, model: str) -> Path:
    return out / "reads" / f"pr-{h['pr']}.{h['head'][:12]}.{model}.json"


def final(rec: dict) -> bool:
    """A read that is over: done, or failed twice (a read with no finding). A try that stopped before the client was called
    is not kept (read_one), so it counts for neither."""
    tries = rec.get("attempts") or []
    return bool(tries) and (tries[-1].get("state") == hr.DONE or sum(1 for a in tries if a.get("state") == hr.FAILED) >= 2)


def _counting(cfg: Config, client: Optional[hr.Client], called: List[bool]) -> hr.Client:
    def call(*args):
        called.append(True)
        return dispatch_preread.reader(cfg, client)(*args)
    return call


def _settle(rec: dict) -> dict:
    """A running attempt left by a run that ended: a failed attempt whose cost is not read, counted at the cap."""
    tries = list(rec.get("attempts") or [])
    pid = int((tries[-1].get("pid") or 0) if tries else 0)
    if tries and tries[-1].get("state") == hr.RUNNING and not (pid and dispatch_state.alive_pid(pid)):
        tries[-1] = {**tries[-1], "state": hr.FAILED, "cost": READ_CAP,
                     "note": f"failed: the run ended during the read (cost not read: the cap ${READ_CAP:.2f} is counted)"}
    return {**rec, "attempts": tries}


def records(out: Path) -> List[dict]:
    return [_settle(r) for r in (hr._load(p) for p in sorted((out / "reads").glob("pr-*.json"))) if r]


def spent(out: Path) -> float:
    return sum(float(a.get("cost") or 0.0) for r in records(out) for a in r.get("attempts") or [])


def _git(run: Callable, where: Path, *args: str) -> Optional[str]:
    return dispatch_preread._git(run, where, *args)


def task_of(cfg: Config, h: dict, jobs: List[dict], run: Callable) -> Tuple[str, str]:
    """(task, branch): the item text of the earliest job record naming the pull request that started before the head was
    committed, else the pull request's commit subjects up to the head. A record started after the head is from after it."""
    when = (_git(run, cfg.repo, "show", "-s", "--format=%cI", h["head"]) or "").strip()
    try:
        at = datetime.fromisoformat(when)
    except ValueError:
        raise DispatchError(f"#{h['pr']}: the commit time of {h['head'][:7]} cannot be read") from None
    named = [j for j in jobs if j.get("pr") == h["pr"] and j.get("started") and j.get("text")]
    early = sorted((j for j in named if datetime.fromisoformat(j["started"]) <= at), key=lambda j: j["started"])
    if early:
        return str(early[0]["text"]), str(early[0].get("branch") or "")
    subjects = _git(run, cfg.repo, "log", "--no-merges", "--reverse", "--format=%s", f"origin/{cfg.trunk}..{h['head']}")
    if not (subjects or "").strip():
        raise DispatchError(f"#{h['pr']}: no item text and no commit subjects up to {h['head'][:7]}")
    return subjects.strip(), (named[0].get("branch") if named else "") or f"pull/{h['pr']}/head"


def _light(paths: List[str]) -> bool:
    return bool(paths) and all(p.startswith(LIGHT_DIRS) or p.endswith(".md") for p in paths)


def delta_of(cfg: Config, h: dict, priors: List[str], run: Callable) -> str:
    """The head's class: merge-only or tests-or-docs since the pull request's nearest earlier reference or record head; with
    none, tests-or-docs when the whole diff against the merge base touches only tests or docs; else code."""
    trunk, head = f"origin/{cfg.trunk}", h["head"]
    near: List[Tuple[int, str]] = []
    for p in {p for p in priors if p != head}:
        if _git(run, cfg.repo, "merge-base", "--is-ancestor", p, head) is not None:
            near.append((int((_git(run, cfg.repo, "rev-list", "--count", f"{p}..{head}") or "0").strip() or 0), p))
    if not near:
        files = (_git(run, cfg.repo, "diff", "--name-only", f"{trunk}...{head}") or "").split()
        return TESTS_DOCS if _light(files) else CODE
    prev = min(near)[1]
    own = (_git(run, cfg.repo, "rev-list", "--no-merges", f"{prev}..{head}", "--not", trunk) or "").split()
    if not own:
        return MERGE_ONLY
    files = (_git(run, cfg.repo, "log", "--no-merges", "--name-only", "--format=", f"{prev}..{head}", "--not", trunk) or "").split()
    return TESTS_DOCS if _light(files) else CODE


def read_one(cfg: Config, out: Path, h: dict, model: str, jobs: List[dict], priors: List[str], run: Callable = subprocess.run,
             client: Optional[hr.Client] = None, before: Optional[Callable[[], None]] = None) -> dict:
    """The model's read of the head, made or resumed: one attempt, and a second when the first failed; the record kept after
    each step, so a run that stops resumes at the first read not over. A try that ends before the client is called (the
    settings, the tree, the commit time, the diff) is dropped and stops the run with its reason: the read stays open.
    `before` runs ahead of each attempt and raises to stop the run with the read left as it is (M-95's total cap)."""
    path = path_of(out, h, model)
    rec = _settle(hr._load(path) or {"pr": h["pr"], "head": h["head"], "kind": h["kind"], "model": model, "effort": EFFORT,
                                     "attempts": []})
    if "delta" not in rec:
        rec["delta"] = delta_of(cfg, h, priors, run)
        hr._write(path, rec)
    hand = HandRead(on=False, model=model, effort=EFFORT, max_cost_usd=READ_CAP)
    reading = cfg._replace(hand_read=hand, state_dir=out)
    while not final(rec):
        if before is not None:
            before()
        start = {"pr": h["pr"], "head": h["head"], "item": h.get("item"), "model": model, "effort": EFFORT,
                 "at": dispatch_state.stamp(), "findings": [], "dropped": 0, "cost": 0.0, "secs": 0.0}
        rec["attempts"] = rec["attempts"] + [{**start, "state": hr.RUNNING, "pid": os.getpid()}]
        hr._write(path, rec)
        called: List[bool] = []
        try:
            task, branch = task_of(cfg, h, jobs, run)
            got = hr.at_head(reading, {"branch": branch, "text": task, "item": h.get("item")}, h["pr"], h["head"], start,
                             run, _counting(cfg, client, called), lambda _cfg, _pr: PACKET)
        except DispatchError as exc:
            got = {**start, "state": hr.FAILED, "note": f"failed: {hr._words(exc)}"}
        rec["attempts"] = rec["attempts"][:-1] + ([got] if called else [])
        hr._write(path, rec)
        if not called:
            raise DispatchError(f"#{h['pr']} {h['head'][:7]} {model}: {got.get('note')}; the client was not called, so the "
                                "read stays open: fix that and run again")
    return rec


def first_read(out: Path) -> Optional[datetime]:
    began = [datetime.fromisoformat(a["at"]) for r in records(out) for a in r.get("attempts") or [] if a.get("at")]
    return min(began) if began else None


def run_all(cfg: Config, data: dict, out: Path, reviews: Path, say: Say, run: Callable = subprocess.run,
            client: Optional[hr.Client] = None, now: Callable[[], datetime] = lambda: datetime.now().astimezone()) -> int:
    """Every read in order until the sample is read or 14 days have passed since the first read; no total spend stops it
    (M-89, amended 2026-12-28)."""
    jobs, hcs = _jobs(cfg), _hand_checks(cfg, reviews)
    for h in sample(data):
        recs = [hr._load(path_of(out, h, m)) for m in MODELS]
        if all(final(_settle(r)) for r in recs if r) and all(recs):
            continue
        began = first_read(out)
        if began and now() - began > timedelta(days=DAYS):
            say(f"stopped: {DAYS} days have passed since the first read")
            return 0
        priors = [x["head"] for x in data["heads"] if x["pr"] == h["pr"]] + [r["head"] for r in hcs if r["pr"] == h["pr"]]
        for m in MODELS:
            rec = read_one(cfg, out, h, m, jobs, priors, run, client)
            last = rec["attempts"][-1]
            say(f"#{h['pr']} {h['head'][:7]} {m}: {last.get('state')}, "
                f"${sum(float(a.get('cost') or 0) for a in rec['attempts']):.2f} ({last.get('note') or ''})")
    say(f"every head read: ${spent(out):.2f} spent")
    return 0


def items(h: dict, recs: Dict[str, dict], models: Tuple[str, ...] = MODELS, seed: str = "M-89",
          tag: str = "") -> List[Tuple[str, str, object, dict]]:
    """A head's shuffled list of the models' findings and its reference defects: (id, source, model or defect index, the
    item), the order fixed by the seed and the head. The source and model are for the score only; the list printed leaves
    them out. M-95 passes its own models, seed and id tag, so its ids never read as M-89's."""
    got: List[Tuple[str, object, dict]] = [(REF, i, d) for i, d in enumerate(h.get("defects") or [])]
    for m in models:
        got += [(FINDING, m, f) for f in (recs.get(m) or {}).get("findings") or []]
    random.Random(f"{seed}:{h['head']}").shuffle(got)
    return [(f"{tag}{h['head'][:7]}.{n}", src, who, it) for n, (src, who, it) in enumerate(got, 1)]


def list_lines(h: dict, its: List[Tuple[str, str, object, dict]]) -> List[str]:
    """A head's list as printed, every item in one shape (a defect's line, a finding's claim), so neither model nor
    source shows."""
    return [f"#{h['pr']} at {h['head'][:7]}:"] + [f"  {ident} " + " ".join(str(it["text"] if src == REF else it["claim"]).split())
                                                 for ident, src, _, it in its]


def findings_of(rec: dict) -> List[dict]:
    tries = rec.get("attempts") or []
    return list(tries[-1].get("findings") or []) if tries and tries[-1].get("state") == hr.DONE else []


def _over(out: Path, h: dict) -> Dict[str, dict]:
    """Both models' reads of the head with their findings, once both are over, else nothing: a head listed with one read's
    findings would take new ids when the second lands."""
    got = {m: _settle(hr._load(path_of(out, h, m))) for m in MODELS}
    if not all(r.get("attempts") and final(r) for r in got.values()):
        return {}
    return {m: {**r, "findings": findings_of(r)} for m, r in got.items()}


def label_list(data: dict, out: Path, say: Say) -> int:
    """Each head's list (list_lines)."""
    for h in sample(data):
        recs = _over(out, h)
        if not recs:
            continue
        for line in list_lines(h, items(h, recs)):
            say(line)
    return 0


def wilson(k: int, n: int, z: float = 1.96) -> Tuple[float, float]:
    if n == 0:
        return (0.0, 1.0)
    p, d = k / n, 1 + z * z / n
    mid, half = (p + z * z / (2 * n)) / d, z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / d
    return (max(0.0, mid - half), min(1.0, mid + half))


def _resolved(labels: Dict[str, object], its: List[Tuple[str, str, object, dict]]) -> Dict[str, Tuple[str, Optional[str]]]:
    """Each labeled id's (label, the id it repeats), a repeat taking its target's label."""
    known = {i: hr._label(labels[i]) for i, _, _, _ in its if i in labels}
    out = {}
    for ident, (label, same) in known.items():
        if same is not None:
            if same not in known or known[same][1] is not None:
                raise DispatchError(f"{ident} repeats {same}, which is not a labeled item of its own")
            label = known[same][0]
        out[ident] = (label, same)
    return out


def score_heads(data: dict, out: Path, labels: Dict[str, object]) -> Tuple[List[dict], Dict[str, int]]:
    """Per head and model: the valid reference defects (serious or not, model-confirmed or not), those found, the false and
    the new valid findings, the reads and their cost; with the scored heads' reference defects and findings no label holds."""
    rows, unlabeled = [], {REF: 0, FINDING: 0}
    for h in sample(data):
        recs = _over(out, h)
        if not recs:
            continue
        its = items(h, recs)
        got = _resolved(labels, its)
        for i, src, _, _ in its:
            unlabeled[src] += i not in got
        rows += head_rows(h, recs, its, got)
    return rows, unlabeled


def head_rows(h: dict, recs: Dict[str, dict], its: List[Tuple[str, str, object, dict]],
              got: Dict[str, Tuple[str, Optional[str]]]) -> List[dict]:
    """One row per model's read of the head, by M-89's matching rule: a valid finding that repeats a reference defect finds
    it, a false one counts against the read, any other valid one (a group of repeats once) is new."""
    rows = []
    refs = {i: (who, got.get(i, ("", None))[0]) for i, src, who, _ in its if src == REF}
    for m, rec in recs.items():
        found, false, new = set(), 0, set()
        for ident, src, who, _ in its:
            if src != FINDING or who != m or ident not in got:
                continue
            label, same = got[ident]
            if same in refs and label in (hr.SERIOUS, hr.MINOR):
                found.add(same)
            elif label == hr.FALSE:
                false += 1
            elif label in (hr.SERIOUS, hr.MINOR):
                new.add(same or ident)
        valid = [(i, lab, bool(h["defects"][who].get("model"))) for i, (who, lab) in refs.items() if lab in (hr.SERIOUS, hr.MINOR)]
        rows.append({"pr": h["pr"], "head": h["head"], "kind": h["kind"], "delta": rec.get("delta") or CODE, "model": m,
                     "refs": [(lab, conf, i in found) for i, lab, conf in valid], "false": false, "new": len(new),
                     "cost": sum(float(a.get("cost") or 0.0) for a in rec.get("attempts") or [])})
    return rows


def measures(rows: List[dict]) -> dict:
    refs = [r for row in rows for r in row["refs"]]
    reads = len(rows)

    def rate(part):
        k, n = sum(1 for r in part if r[2]), len(part)
        return {"found": k, "of": n, "share": k / n if n else None, "wilson": wilson(k, n)}
    return {"reads": reads, "all": rate(refs), "serious": rate([r for r in refs if r[0] == hr.SERIOUS]),
            "all_by_hand": rate([r for r in refs if not r[1]]), "serious_by_hand": rate([r for r in refs if r[0] == hr.SERIOUS and not r[1]]),
            "false_per_read": sum(r["false"] for r in rows) / reads if reads else None,
            "new_per_read": sum(r["new"] for r in rows) / reads if reads else None,
            "cost": sum(r["cost"] for r in rows), "cost_per_read": sum(r["cost"] for r in rows) / reads if reads else None}


GROUPS: Dict[str, Callable[[dict], bool]] = {
    "all": lambda r: True, NON_SAFETY: lambda r: r["kind"] != SAFETY, SAFETY: lambda r: r["kind"] == SAFETY,
    "light (merge-only or tests-or-docs)": lambda r: r["delta"] != CODE, "code": lambda r: r["delta"] == CODE,
    "non-safety light": lambda r: r["kind"] != SAFETY and r["delta"] != CODE}


def meets(m: dict) -> bool:
    """The ship lines: 75% of the valid serious defects and 60% of all valid ones found, at most 1.0 false finding and a mean
    cost of at most 3 USD a read."""
    s, a = m["serious"]["share"], m["all"]["share"]
    return (s is not None and a is not None and s >= 0.75 and a >= 0.60 and m["false_per_read"] is not None
            and m["false_per_read"] <= 1.0 and m["cost_per_read"] <= 3.0)


def ship(by: Dict[str, Dict[str, dict]]) -> str:
    """The ship rule on non-safety pull requests: undecided under 8 valid serious defects; the model, or the cheaper of two,
    that meets the lines; else one that meets them on merge-only and tests-or-docs deltas, for those alone."""
    serious = max((by[m][NON_SAFETY]["serious"]["of"] for m in by), default=0)
    if serious < 8:
        return f"undecided: {serious} valid serious non-safety reference defect(s), fewer than 8"
    full = sorted((by[m][NON_SAFETY]["cost_per_read"], m) for m in by if meets(by[m][NON_SAFETY]))
    if full:
        return f"proposed: {full[0][1]} as the hand check of non-safety Havne pull requests (the owner decides)"
    light = sorted((by[m]["non-safety light"]["cost_per_read"], m) for m in by
                   if by[m]["non-safety light"]["reads"] and meets(by[m]["non-safety light"]))
    if light:
        return f"proposed: {light[0][1]} for merge-only and tests-or-docs deltas of non-safety pull requests alone (the owner decides)"
    return "no model meets the ship lines; safety pull requests keep a person's hand check in every outcome"


def agreement(data: dict, out: Path, first: Dict[str, object], second: Dict[str, object]) -> Tuple[int, int]:
    """(same label, labeled by both) over the list's items, a repeat taken as its target's label."""
    same = both = 0
    for h in sample(data):
        recs = _over(out, h)
        if not recs:
            continue
        its = items(h, recs)
        a, b = _resolved(first, its), _resolved(second, its)
        for ident in set(a) & set(b):
            both, same = both + 1, same + (a[ident][0] == b[ident][0])
    return same, both


def _pct(r: dict) -> str:
    if r["share"] is None:
        return "n/a (0 valid)"
    lo, hi = r["wilson"]
    return f"{r['found']}/{r['of']} = {100 * r['share']:.0f}% (95% {100 * lo:.0f} to {100 * hi:.0f}%)"


def measure_line(m: str, g: str, x: dict) -> str:
    per = lambda v: "n/a" if v is None else f"{v:.2f}"  # noqa: E731
    return (f"{m} {g}: {x['reads']} read(s); found all {_pct(x['all'])}, serious {_pct(x['serious'])}; by hand alone all "
            f"{_pct(x['all_by_hand'])}, serious {_pct(x['serious_by_hand'])}; false {per(x['false_per_read'])}/read, "
            f"new valid {per(x['new_per_read'])}/read; ${x['cost']:.2f} (${per(x['cost_per_read'])}/read)")


def score(data: dict, out: Path, labels: Dict[str, object], say: Say, second: Optional[Dict[str, object]] = None) -> dict:
    rows, unlabeled = score_heads(data, out, labels)
    by = {m: {g: measures([r for r in rows if r["model"] == m and keep(r)]) for g, keep in GROUPS.items()} for m in MODELS}
    for m in MODELS:
        for g, x in by[m].items():
            if x["reads"]:
                say(measure_line(m, g, x))
    missing = unlabeled[REF] + unlabeled[FINDING]
    say(f"unlabeled: {unlabeled[REF]} reference defect(s) and {unlabeled[FINDING]} finding(s) of the scored heads")
    verdict = (f"undecided: {missing} item(s) of the scored heads carry no label, so no ship line is given" if missing
               else ship(by))
    say(verdict)
    if second is not None:
        s, n = agreement(data, out, labels, second)
        say(f"labelers agree on {s} of {n} item(s)" + (f" ({100 * s / n:.0f}%)" if n else ""))
    return {"by": by, "ship": verdict}


def _labels(path: str) -> Dict[str, object]:
    try:
        got = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise DispatchError(f"the labels file cannot be read as JSON: {exc}") from None
    if not isinstance(got, dict):
        raise DispatchError("the labels file is an object: item id to serious, minor or false, or {\"label\", \"same\": id}")
    return got


LABELS = Path(__file__).resolve().parent.parent / "docs" / "fixtures" / "m89_labels.jsonl"


def merged_labels(path: Path = LABELS, which: str = "first") -> Dict[str, object]:
    """One family's labels from the merged file (`docs/fixtures/m89_labels.jsonl`, a row per item: id, first, second)."""
    rows = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
    return {str(r["id"]): r[which] for r in rows}


def main(argv: Optional[List[str]] = None, say: Say = print) -> int:
    from tasks import dispatch_config
    from tasks.board import records_dir
    p = argparse.ArgumentParser(prog="python -m tasks.dispatch_hand_replay", description=__doc__.splitlines()[0])
    p.add_argument("action", choices=("check", "dry-run", "run", "labels", "score"))
    p.add_argument("--project", default="havne")
    p.add_argument("--out", help="the replay's own folder (default mcp_records/m89_replay); no dispatcher record is written")
    p.add_argument("--labels", help="score: the Opus-family labels, item id to serious, minor or false, or {\"label\", \"same\": id}")
    p.add_argument("--second", help="score: the Sonnet-family second labels, for the agreement rate")
    a = p.parse_args(argv)
    data, reviews = load(), records_dir() / "pr_reviews"
    out = Path(a.out) if a.out else records_dir() / "m89_replay"
    try:
        if a.action in ("labels", "score"):
            if a.action == "labels":
                return label_list(data, out, say)
            if not a.labels:
                raise DispatchError("score takes --labels")
            score(data, out, _labels(a.labels), say, _labels(a.second) if a.second else None)
            return 0
        cfg = dispatch_config.load(a.project)
        problems = check(cfg, data, reviews)
        if a.action == "dry-run":
            return dry_run(data, say, problems)
        for x in problems:
            say(f"problem: {x}")
        if a.action == "check" or problems:
            return 1 if problems else 0
        return run_all(cfg, data, out, reviews, say)
    except DispatchError as exc:
        say(f"error: {exc}")
        return 1


if __name__ == "__main__":
    sys.exit(main())
