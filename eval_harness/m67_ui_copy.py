"""M-67's runs and score, and M-75's rerun on the same fixtures: the current reviewer prompt against the UI-copy prompt, both on the local tribunal, appended to a JSON Lines file; score reads it and the labels, no model."""

import argparse
import contextlib
import json
import os
import re
import subprocess
import sys
from datetime import datetime
from fractions import Fraction
from pathlib import Path
from typing import Callable, Dict, Iterator, List, Optional

from eval_harness.common import m1_hits, parse_blocker, read_input, reviewer_status
from eval_harness.corpus import MANIFEST_V2 as CORPUS_MANIFEST
from eval_harness.corpus import REPO_ROOT, load_manifest
from llmorch import pack_facts, ui_copy_prompt

REGISTRATION = "f745ea5"
FIXTURES = REPO_ROOT / "docs" / "fixtures"
SEEDED = FIXTURES / "m67.json"
CANDIDATES = FIXTURES / "m67_real_candidates.txt"
REAL_LABELS = FIXTURES / "m67_real_labels.json"
OUT = FIXTURES / "m67_runs.jsonl"
LANES = REPO_ROOT / "profiles" / "havne" / "lanes.json"
WINDOW = (23, 4)
ARMS = ("current", "new")
SETS = ("seeded", "clean", "real", "corpus")
SEEDED_MIN = Fraction(60, 100)
CLEAN_MAX = 1
RULES = {"m67": {"measurement": "M-67", "registration": REGISTRATION, "clean_max": CLEAN_MAX},
         "m75": {"measurement": "M-75", "registration": None, "clean_max": 2}}
ITEM_KEYS = ("blockers", "questions", "nits")
UNUSABLE = ("failed", "refused")
LITERAL = re.compile(r"\"((?:[^\"\\]|\\.)*)\"")
MIN_KEY = 8
PROBLEM = re.compile(r"\brepeat|\bduplicat|\bredundan|\brestat|\breiterat|\btwice\b"
                     r"|\balready (?:shown|show|stated|states|said|says|warn|given|present|displayed|covered|on screen)"
                     r"|\bsame (?:warning|message|text|copy|caution|disclaimer|risk)"
                     r"|\bboilerplate|\blegalese|\blegalistic|\blegal(?:ly)? (?:jargon|language|wording|phrasing|tone)"
                     r"|(?<![\w.])hereby\b|\bstacked\b|\bstacking\b")
NEGATION = re.compile(r"\b(?:not|no|never|neither|nor|without|cannot)\b|n't\b")
STOPS = ".!?;"
CLAUSE = re.compile(r"[,:()]|\bbut\b|\s-\s")
END_PUNCT = ".,;:!? "

Measure = Callable[..., dict]
Fetch = Callable[[str, str, List[str]], str]


def in_window(now: datetime) -> bool:
    start, end = WINDOW
    return now.hour >= start or now.hour < end


@contextlib.contextmanager
def arm_env(arm: str) -> Iterator[None]:
    before = os.environ.get(ui_copy_prompt.ENV)
    if arm == "new":
        os.environ[ui_copy_prompt.ENV] = "1"
    else:
        os.environ.pop(ui_copy_prompt.ENV, None)
    try:
        yield
    finally:
        if before is None:
            os.environ.pop(ui_copy_prompt.ENV, None)
        else:
            os.environ[ui_copy_prompt.ENV] = before


def read_rows(out: Path) -> List[dict]:
    if not out.is_file():
        return []
    return [json.loads(line) for line in out.read_text(encoding="utf-8").splitlines() if line.strip()]


def row_key(row: dict) -> tuple:
    return (row["arm"], row["set"], row["id"], row["run"])


def done_keys(rows: List[dict]) -> set:
    return {row_key(r) for r in rows if r["status"] not in UNUSABLE}


def candidates(path: Path = CANDIDATES) -> List[dict]:
    rows = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.strip():
            pr, sha, title = line.split(" ", 2)
            rows.append({"pr": pr, "sha": sha, "title": title})
    return rows


def ui_pathspecs(lanes: Path = LANES) -> List[str]:
    sources = json.loads(lanes.read_text(encoding="utf-8"))["prose"]["ui_sources"]
    return [f":(glob){s['glob']}" for s in sources]


def git_diff(repo: str, sha: str, specs: List[str]) -> str:
    done = subprocess.run(["git", "-C", repo, "diff", f"{sha}^1", sha, "--", *specs],
                          capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120)
    if done.returncode:
        raise RuntimeError(f"git diff {sha}: {done.stderr.strip()}")
    return done.stdout


def units(sets: List[str], repo: Optional[str], fetch: Fetch = git_diff) -> List[dict]:
    """Each diff to read: id, set, proposal, diff, and a corpus fixture's index and manifest name."""
    out: List[dict] = []
    seeded = json.loads(SEEDED.read_text(encoding="utf-8"))["fixtures"]
    for f in seeded:
        if f["set"] in sets:
            out.append({"id": f["id"], "set": f["set"], "proposal": f["proposal"],
                        "diff": read_input(str(REPO_ROOT / f["diff"]))})
    if "real" in sets:
        if not repo:
            raise ValueError("the real set needs --repo, a clone of the project")
        specs = ui_pathspecs()
        for c in candidates():
            out.append({"id": c["pr"], "set": "real", "proposal": c["title"], "diff": fetch(repo, c["sha"], specs)})
    if "corpus" in sets:
        manifest = load_manifest(CORPUS_MANIFEST)
        for f in manifest["fixtures"]:
            if f["kind"] == "bug":
                out.append({"id": f["id"], "set": "corpus", "proposal": f["proposal"],
                            "diff": read_input(str(f["diff_path"])), "index": str(f["index_path"]),
                            "manifest": manifest["name"], "bugs": f["known_bugs"]})
    return out


def sample(unit: dict, arm: str, run: int, measure: Measure) -> dict:
    """One read; both arms with the pack's computed facts off, as M-67 and M-75 registered them, since the local
    reader has them on by default since M-81 (the flag is read at import, so the read is told, not the variable).
    The combined setting (LLMORCH_LOCAL_READER_COMBINED=1, as M-83 reads these units) keeps its own lean facts,
    so its pack and fingerprint stay as measured: the read is told nothing there."""
    kwargs = {} if pack_facts.LEAN else {"facts": False}
    if unit.get("index"):
        kwargs["index_path"] = unit["index"]
    if unit.get("manifest") is not None:
        kwargs["corpus_manifest"] = unit["manifest"]
    with arm_env(arm):
        res = measure(unit["proposal"], unit["diff"], "", header_artifact=False, **kwargs)
    row = {"arm": arm, "set": unit["set"], "id": unit["id"], "run": run, "record_path": res.get("record_path"),
           "status": "refused", "items": [], "cites": [], "bugs": []}
    if "input_refused" in res or not res.get("record_path"):
        return row
    rec = json.loads(Path(res["record_path"]).read_text(encoding="utf-8"))
    rounds = rec["outputs"]["round_history"]
    if not rounds:
        return row
    reply = rounds[0]["reviewer"]
    row["status"] = reviewer_status(rounds[0])
    row["prompt_version"] = rec["metadata"].get("prompt_version")
    row["items"] = [str(x) for key in ITEM_KEYS for x in reply.get(key, []) or []]
    stored = [parse_blocker(str(b))["hedge_text"] for b in reply.get("blockers", []) or []]
    row["cites"] = cited_lines(row["items"], unit["diff"])
    row["bugs"] = sorted({b["id"] for b in unit.get("bugs", []) for s in stored if m1_hits(s, b["symbols"])})
    return row


def run(out: Path, sets: List[str], arms: List[str], runs: int, repo: Optional[str], measure: Measure,
        now: Callable[[], datetime] = datetime.now, fetch: Fetch = git_diff,
        frame: Callable[[], object] = contextlib.nullcontext, dry_run: bool = False) -> dict:
    """Appends one row per (arm, diff, run) not yet done; stops when the 23:00 to 04:00 window closes. Reports each
    arm's reads: all of them, those done and those left; a dry run reads nothing and may run any time."""
    if not dry_run and not in_window(now()):
        raise SystemExit("ERROR: outside the 23:00 to 04:00 window; run again then")
    have = done_keys(read_rows(out))
    made, stopped = 0, False
    todo = units(sets, repo, fetch)
    total = len(todo) * runs
    reads = {a: {"total": total, "done": sum(k[0] == a and k[1] in sets for k in have), "left": 0} for a in arms}
    for a in arms:
        reads[a]["left"] = sum((a, u["set"], u["id"], n) not in have for u in todo for n in range(1, runs + 1))
    if dry_run:
        return {"reads": reads, "written": 0}
    with frame():
        for arm in arms:
            for unit in todo:
                for n in range(1, runs + 1):
                    if (arm, unit["set"], unit["id"], n) in have:
                        continue
                    if not in_window(now()):
                        stopped = True
                        break
                    row = sample(unit, arm, n, measure)
                    with out.open("a", encoding="utf-8", newline="\n") as fh:
                        fh.write(json.dumps(row) + "\n")
                    made += 1
                if stopped:
                    break
            if stopped:
                break
    return {"reads": reads, "written": made, "stopped_at_window_end": stopped}


def norm(text: str) -> str:
    return re.sub(r"\s+", " ", text.replace("\\", "").lower()).strip()


def line_keys(content: str) -> List[str]:
    """What a finding may quote of one diff line: the whole line or one of its string literals."""
    keys = [norm(content)] + [norm(m) for m in LITERAL.findall(content)]
    return [k for k in keys if len(k) >= MIN_KEY]


def cited_lines(items: List[str], diff: str) -> List[str]:
    """The diff's added and unchanged lines (normalized) that any finding quotes."""
    text = norm(" ".join(items))
    found = []
    for line in diff.splitlines():
        if line[:1] in ("+", " ") and not line.startswith("+++"):
            if any(k in text for k in line_keys(line[1:])) and norm(line[1:]) not in found:
                found.append(norm(line[1:]))
    return found


def ui_strings(line: str) -> List[str]:
    """A diff line's UI strings: its string literals of two words or more and MIN_KEY characters, so a key such as
    "flash.warn_power" is not one; closing punctuation is dropped, since a finding often quotes without it."""
    out = [norm(m).rstrip(END_PUNCT) for m in LITERAL.findall(line)]
    return [s for s in out if len(s) >= MIN_KEY and " " in s]


def names_problem(text: str) -> bool:
    """Whether the text asserts a PROBLEM term (a repeated warning or legal boilerplate; "legal" or "disclaimer" alone
    describes the copy and names neither): in a sentence that is not a question, with no negation before it in its
    clause, so "does not repeat a warning" and "does this repeat a warning?" name nothing."""
    for m in PROBLEM.finditer(text):
        start = max(text.rfind(c, 0, m.start()) for c in STOPS) + 1
        ends = [i for i in (text.find(c, m.end()) for c in STOPS) if i >= 0]
        if ends and text[min(ends)] == "?":
            continue
        if not NEGATION.search(CLAUSE.split(text[start:m.start()])[-1]):
            return True
    return False


def ui_flags(items: List[str], lines: List[str]) -> List[str]:
    """The cited lines (normalized) on which one finding quotes a whole UI string and, outside that quote, names a
    repeated warning or legal boilerplate (names_problem). Quoting the line alone, or naming the problem with no quote,
    is no flag."""
    found: List[str] = []
    for item in items:
        text = norm(item)
        for line in lines:
            quoted = [s for s in ui_strings(line) if s in text]
            rest = text
            for s in quoted:
                rest = rest.replace(s, " ")
            if quoted and names_problem(rest) and line not in found:
                found.append(line)
    return found


def flagged(row: dict, problem: Optional[dict]) -> bool:
    """A finding of any severity that names the UI-copy problem on a quoted UI string of a cited line (ui_flags); for a
    seeded diff only the problem line counts. A stored row's items and cites are enough, so M-67's runs rescore."""
    lines = ui_flags(row["items"], row["cites"])
    if problem is None:
        return bool(lines)
    return norm(problem["line"]) in lines


def recall(rows: List[dict], corpus: List[dict]) -> Optional[Fraction]:
    """The mean over known bugs of the share of usable runs whose stored blockers name the bug."""
    rates = []
    for fixture in corpus:
        mine = [r for r in rows if r["id"] == fixture["id"] and r["status"] not in UNUSABLE]
        if mine:
            rates += [Fraction(sum(b["id"] in r["bugs"] for r in mine), len(mine)) for b in fixture["known_bugs"]]
    return sum(rates, Fraction(0)) / len(rates) if rates else None


def arm_score(rows: List[dict], seeded: Dict[str, dict], corpus: List[dict], real_labels: Dict[str, dict]) -> dict:
    """One arm's measures; seeded holds m67.json's fixtures by id, seeded and clean, and a seeded fixture, clean
    control or corpus fixture with no usable sample is listed as unread."""
    usable = [r for r in rows if r["status"] not in UNUSABLE]
    by_set = {s: [r for r in usable if r["set"] == s] for s in SETS}
    hits = [r for r in by_set["seeded"] if flagged(r, seeded[r["id"]]["problem"])]
    clean = sorted({r["id"] for r in by_set["clean"] if flagged(r, None)})

    def unread_of(kind: str) -> List[str]:
        return sorted({k for k, f in seeded.items() if f["set"] == kind} - {r["id"] for r in by_set[kind]})
    unread = unread_of("clean")
    corpus_unread = sorted({f["id"] for f in corpus} - {r["id"] for r in by_set["corpus"]})
    real_false, real_true, real_unlabeled = set(), set(), set()
    for r in by_set["real"]:
        label = real_labels.get(r["id"])
        if label is None:
            real_unlabeled.add(r["id"])
        elif flagged(r, None):
            (real_true if label["problem"] else real_false).add(r["id"])
    per_diff = {s: round(sum(len(ui_flags(r["items"], r["cites"])) for r in by_set[s]) / len(by_set[s]), 2)
                for s in ("seeded", "clean", "real") if by_set[s]}
    return {"seeded": {"samples": len(by_set["seeded"]), "flagged": len(hits),
                       "missed": sorted({r["id"] for r in by_set["seeded"]} - {r["id"] for r in hits}),
                       "unread": unread_of("seeded")},
            "clean": {"controls": len({r["id"] for r in by_set["clean"]}), "false_flags": clean, "unread": unread},
            "real": {"diffs": len({r["id"] for r in by_set["real"]}), "false_flags": sorted(real_false),
                     "flagged_problems": sorted(real_true), "unlabeled": sorted(real_unlabeled)},
            "reads": len(rows), "flags_per_diff": per_diff, "recall": recall(by_set["corpus"], corpus),
            "corpus_unread": corpus_unread,
            "unusable": [f"{r['set']}/{r['id']}#{r['run']}" for r in rows if r["status"] in UNUSABLE]}


def ship_rule(cur: dict, new: dict, clean_max: int = CLEAN_MAX) -> dict:
    """The registered rule: the new prompt flags at least 60% of the seeded problems, flags at most clean_max clean
    controls with every clean control read at least once, and shows no recall drop on the existing review fixtures.
    Each check holds while a fixture it reads has no usable sample (in either arm, for recall), so a failed read never
    lifts it."""
    n = new["seeded"]["samples"]
    checks = {"seeded_flagged_at_least_60_percent": bool(n) and not new["seeded"]["unread"]
              and Fraction(new["seeded"]["flagged"], n) >= SEEDED_MIN,
              f"clean_controls_flagged_at_most_{clean_max}": not new["clean"]["unread"]
              and len(new["clean"]["false_flags"]) <= clean_max,
              "no_recall_drop": new["recall"] is not None and cur["recall"] is not None
              and not new["corpus_unread"] and not cur["corpus_unread"] and new["recall"] >= cur["recall"]}
    return {"ship": all(checks.values()), "checks": checks}


def score(rows: List[dict], seeded: Dict[str, dict], corpus: List[dict], real_labels: Dict[str, dict],
          rule: str = "m67") -> dict:
    """Both arms' measures and the ship rule of M-67 (rule m67, at most 1 clean control) or M-75 (rule m75, the
    rerun on the same fixtures, at most 2); both count flags by ui_flags."""
    arms = {a: arm_score([r for r in rows if r["arm"] == a], seeded, corpus, real_labels) for a in ARMS}
    meta = RULES[rule]
    return {"measurement": meta["measurement"], "registration": meta["registration"], "arms": arms,
            **ship_rule(arms["current"], arms["new"], meta["clean_max"])}


def jsonable(value: object) -> object:
    if isinstance(value, Fraction):
        return {"fraction": str(value), "value": round(float(value), 4)}
    if isinstance(value, dict):
        return {k: jsonable(v) for k, v in value.items()}
    if isinstance(value, list):
        return [jsonable(v) for v in value]
    return value


def load_labels(path: Path = REAL_LABELS) -> Dict[str, dict]:
    return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}


def scored(out: Path, rule: str = "m67") -> dict:
    seeded = {f["id"]: f for f in json.loads(SEEDED.read_text(encoding="utf-8"))["fixtures"]}
    corpus = [f for f in load_manifest(CORPUS_MANIFEST)["fixtures"] if f["kind"] == "bug"]
    return score(read_rows(out), seeded, corpus, load_labels(), rule)


def main(argv=None, measure: Optional[Measure] = None, now: Callable[[], datetime] = datetime.now,
         fetch: Fetch = git_diff, frame: Optional[Callable[[], object]] = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--out", type=Path, default=OUT)
    sub = ap.add_subparsers(dest="cmd", required=True)
    go = sub.add_parser("run", help="read the diffs under both arms, 23:00 to 04:00 only; resumes from --out")
    go.add_argument("--set", dest="sets", action="append", choices=SETS)
    go.add_argument("--arm", dest="arms", action="append", choices=ARMS)
    go.add_argument("--runs", type=int, default=1)
    go.add_argument("--repo", help="a clone of the project, for the real set's diffs")
    go.add_argument("--dry-run", action="store_true", help="print each arm's read count; read nothing, any hour")
    sc = sub.add_parser("score", help="the registered measures and the ship rule, no model")
    sc.add_argument("--rule", choices=sorted(RULES), default="m67",
                    help="whose ship rule: m67 (M-67's runs) or m75 (its rerun, --out docs/fixtures/m75_runs.jsonl)")
    args = ap.parse_args(argv)
    if args.cmd == "score":
        print(json.dumps(jsonable(scored(args.out, args.rule)), indent=1))
        return 0
    if measure is None:
        from llmorch.debate import run_round1_review
        from llmorch.gpu_run import live_run
        measure, frame = run_round1_review, frame or live_run
    print(json.dumps(run(args.out, args.sets or list(SETS), args.arms or list(ARMS), args.runs, args.repo,
                         measure, now, fetch, frame or contextlib.nullcontext, args.dry_run), indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
