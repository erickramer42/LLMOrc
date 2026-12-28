"""M-83's runs and score: the separate UI-copy read once on each of 67 diffs on the local tribunal, appended to a JSON Lines file; score uses M-67's flag, no model."""

import argparse
import contextlib
import json
import statistics
import sys
import uuid
from datetime import datetime
from fractions import Fraction
from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple

from eval_harness import m67_ui_copy as m67
from eval_harness.common import read_input
from llmorch import gpu_guard, ui_copy_read

REGISTRATION = "d414fbd"
OUT = m67.FIXTURES / "m83_runs.jsonl"
ROOT = m67.REPO_ROOT
RECORDS = ROOT / "coach_artifacts"
MODEL = "laguna-xs-2.1"
ARM = ui_copy_read.LABEL
SETS = ("seeded", "clean", "real")
NOT_READ = ("60", "141")
ATTEMPTS = 3
SEEDED_MIN = Fraction(60, 100)
CLEAN_MAX = 2
REGISTERED = ([("seeded", f"ui_repeat_{n:02d}") for n in range(1, 11)]
              + [("seeded", f"ui_boilerplate_{n}") for n in range(11, 21)]
              + [("clean", f"ui_clean_{n:02d}") for n in range(1, 21)]
              + [("real", pr) for pr in ("68", "87", "72", "89", "126", "124", "148", "139", "164", "186", "229",
                                         "234", "262", "276", "304", "323", "358", "362", "382", "395", "397",
                                         "401", "394", "408", "406", "410", "413")])

Measure = Callable[[str, str], Tuple[str, dict]]


def chat(system: str, user: str) -> Tuple[str, dict]:
    """One read on the local tribunal at temperature 0.7, as M-75 (raw_call.chat, no JSON mode: the reply is a list)."""
    from eval_harness import raw_call
    return raw_call.chat(MODEL, system, user, json_mode=False)


def fixtures() -> List[dict]:
    return json.loads(m67.SEEDED.read_text(encoding="utf-8"))["fixtures"]


def real_candidates() -> List[dict]:
    """The candidates M-75 read usably: m67_real_candidates.txt without 60 and 141."""
    return [c for c in m67.candidates() if c["pr"] not in NOT_READ]


def units(repo: Optional[str], fetch: m67.Fetch = m67.git_diff, globs: Optional[List[str]] = None) -> List[dict]:
    """Each diff to read, narrowed to the UI-copy sources: id, set and diff. A diff that keeps no file fails, since
    every registered diff touches a UI-copy source."""
    globs = ui_copy_read.ui_globs(m67.LANES) if globs is None else globs
    out = [{"id": f["id"], "set": f["set"], "diff": read_input(str(m67.REPO_ROOT / f["diff"]))} for f in fixtures()]
    if not repo:
        raise ValueError("the real set needs --repo, a clone of the project")
    specs = m67.ui_pathspecs()
    out += [{"id": c["pr"], "set": "real", "diff": fetch(repo, c["sha"], specs)} for c in real_candidates()]
    for u in out:
        u["diff"] = ui_copy_read.narrow(u["diff"], globs)
        if not u["diff"].strip():
            raise ValueError(f"{u['set']}/{u['id']}: no file of the diff matches prose.ui_sources")
    return out


def record_ref(path: Path) -> str:
    """A record's path as a row keeps it: relative to the repository root when under it, as M-75's rows, else as
    given."""
    try:
        return str(path.relative_to(ROOT))
    except ValueError:
        return str(path)


def read(unit: dict, measure: Measure, now: Callable[[], datetime], records: Path) -> Optional[dict]:
    """One row: up to ATTEMPTS calls while the window is open, a refused (no JSON list) or failed (no reply) call
    retried; the record keeps the prompt and every reply. None, with no record, once the GPU guard has closed the
    window: a call then fails at once without the model."""
    system, user = ui_copy_read.SYSTEM, unit["diff"]
    calls, nits, status = [], None, "failed"
    for attempt in range(ATTEMPTS):
        if attempt and not m67.in_window(now()):
            break
        if gpu_guard.closed():
            return None
        reply, info = measure(system, user)
        if info.get("error") and gpu_guard.closed():
            return None
        calls.append({"attempt": attempt, "reply": reply, "info": info})
        nits = None if info.get("error") else ui_copy_read.parse(reply)
        if nits is not None:
            status = "first" if attempt == 0 else "retry"
            break
        status = "failed" if info.get("error") else "refused"
    records.mkdir(parents=True, exist_ok=True)
    path = records / f"m83_{unit['set']}_{unit['id']}_{now():%Y%m%d_%H%M%S}_{uuid.uuid4().hex[:6]}.json"
    path.write_text(json.dumps({"measurement": "M-83", "label": ARM, "model": MODEL, "set": unit["set"],
                                "id": unit["id"], "system": system, "user": user, "calls": calls}, indent=1),
                    encoding="utf-8")
    items = nits or []
    walls = [c["info"].get("wall_s") for c in calls if c["info"].get("wall_s") is not None]
    return {"arm": ARM, "set": unit["set"], "id": unit["id"], "run": 1, "record_path": record_ref(path), "status": status,
            "items": items, "cites": m67.cited_lines(items, user) if items else [], "bugs": [],
            "prompt_version": ARM, "attempts": len(calls), "wall_s": round(sum(walls), 1) if walls else None}


def run(out: Path, repo: Optional[str], measure: Measure, now: Callable[[], datetime] = datetime.now,
        fetch: m67.Fetch = m67.git_diff, frame: Callable[[], object] = contextlib.nullcontext,
        dry_run: bool = False, records: Path = RECORDS) -> dict:
    """Appends one row per diff with no usable row yet (a refused or failed one is read again); stops when the 23:00
    to 04:00 window closes, or when the GPU guard closes it (a queued build or the run limit), with its reason in
    gpu_closed and no row for the diff it stopped on. A dry run reads nothing and may run any time; it lists each
    read left as set/id, and as missing each diff of the pinned REGISTERED sample with neither a usable row nor a
    read left."""
    if not dry_run and not m67.in_window(now()):
        raise SystemExit("ERROR: outside the 23:00 to 04:00 window; run again then")
    have = m67.done_keys(m67.read_rows(out))
    todo = [u for u in units(repo, fetch) if (ARM, u["set"], u["id"], 1) not in have]
    summary = {"reads": len(todo) + sum(k[0] == ARM for k in have), "left": len(todo), "written": 0,
               "stopped_at_window_end": False, "gpu_closed": None}
    if dry_run:
        covered = {(u["set"], u["id"]) for u in todo} | {(k[1], k[2]) for k in have if k[0] == ARM}
        return {**summary, "to_read": [f"{u['set']}/{u['id']}" for u in todo],
                "missing": [f"{s}/{i}" for s, i in REGISTERED if (s, i) not in covered]}
    with frame():
        for unit in todo:
            if not m67.in_window(now()):
                summary["stopped_at_window_end"] = True
                break
            row = read(unit, measure, now, records)
            if row is None:
                summary["gpu_closed"] = gpu_guard.closed()
                break
            with out.open("a", encoding="utf-8", newline="\n") as fh:
                fh.write(json.dumps(row) + "\n")
            summary["written"] += 1
    return summary


def score(rows: List[dict], seeded: Dict[str, dict], labels: Dict[str, dict], real_ids: List[str]) -> dict:
    """The registered measures and both ship lines: at least 60% of the 20 seeded problems flagged with every seeded
    diff read, at most 2 of the 20 clean controls flagged with every control read; the real set is reported with no
    line. Flags are m67.flagged's, unchanged."""
    rows = [r for r in rows if r["arm"] == ARM]
    base = m67.arm_score(rows, seeded, [], labels)
    usable = [r for r in rows if r["status"] not in m67.UNUSABLE]
    real_read = {r["id"] for r in usable if r["set"] == "real"}
    problems = sorted(i for i in real_ids if labels.get(i, {}).get("problem"))
    seeded_total = sum(f["set"] == "seeded" for f in seeded.values())
    flags = {s: [len(m67.ui_flags(r["items"], r["cites"])) for r in usable if r["set"] == s] for s in SETS}
    walls = [r["wall_s"] for r in usable if r.get("wall_s") is not None]
    checks = {"seeded_flagged_at_least_60_percent": bool(seeded_total) and not base["seeded"]["unread"]
              and Fraction(base["seeded"]["flagged"], seeded_total) >= SEEDED_MIN,
              f"clean_controls_flagged_at_most_{CLEAN_MAX}": not base["clean"]["unread"]
              and len(base["clean"]["false_flags"]) <= CLEAN_MAX}
    return {"measurement": "M-83", "registration": REGISTRATION, "label": ARM,
            "seeded": {**base["seeded"], "of": seeded_total},
            "clean": base["clean"],
            "real": {"diffs": len(real_read), "unread": sorted(set(real_ids) - real_read, key=int),
                     "labeled_problems": problems, "flagged_problems": base["real"]["flagged_problems"],
                     "labeled_no_problem": len([i for i in real_ids if i not in problems]),
                     "false_flags": base["real"]["false_flags"], "unlabeled": base["real"]["unlabeled"]},
            "flags_per_read": {s: round(sum(v) / len(v), 2) for s, v in flags.items() if v},
            "unusable": base["unusable"], "median_wall_s": statistics.median(walls) if walls else None,
            "ship": all(checks.values()), "checks": checks}


def scored(out: Path) -> dict:
    seeded = {f["id"]: f for f in fixtures()}
    return score(m67.read_rows(out), seeded, m67.load_labels(), [c["pr"] for c in real_candidates()])


def main(argv=None, measure: Optional[Measure] = None, now: Callable[[], datetime] = datetime.now,
         fetch: m67.Fetch = m67.git_diff, frame: Optional[Callable[[], object]] = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--out", type=Path, default=OUT)
    sub = ap.add_subparsers(dest="cmd", required=True)
    go = sub.add_parser("run", help="read each diff once, 23:00 to 04:00 only; resumes from --out")
    go.add_argument("--repo", required=True, help="a clone of the project, for the real set's diffs")
    go.add_argument("--records", type=Path, default=RECORDS, help="where each read's record goes")
    go.add_argument("--dry-run", action="store_true", help="print the reads left as set/id and any registered diff missing; read nothing, any hour")
    sub.add_parser("score", help="the registered measures and both ship lines, no model")
    args = ap.parse_args(argv)
    if args.cmd == "score":
        print(json.dumps(m67.jsonable(scored(args.out)), indent=1))
        return 0
    if measure is None:
        from llmorch.gpu_run import live_run
        measure, frame = chat, frame or live_run
    print(json.dumps(run(args.out, args.repo, measure, now, fetch, frame or contextlib.nullcontext, args.dry_run,
                         args.records), indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
