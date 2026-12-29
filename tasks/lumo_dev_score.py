"""M-90 after the reads: the void check over Lumo's log and the answers, the shuffled listing for the two labelers, the score of the board's task records against the labels, and the exact union with the stored labeled reads; no model is called."""

import argparse
import hashlib
import json
import random
import re
import subprocess
import sys
from collections import Counter
from itertools import combinations
from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple

from tasks import keeper_log
from tasks import lumo_dev_read as rd

HARNESS = rd.ROOT / "eval_harness"
M76_LABELS, M44_LABELS = HARNESS / "corpus_v2_m76_labels.json", HARNESS / "corpus_v2_opus_labels.json"
CLASS_FILES = (HARNESS / "corpus_v2_labels.json", M76_LABELS)
BOARD = "mcp-llm-orchestrator"
BOARD_AND_FILE_TOOLS = ALLOWED = (BOARD, "filesystem", "tool_results")
FOUR = ("poll_ignored", "poll_needs_filter_at_parse", "drops_unreported_when_saturated", "cumulative_gate_freeze")
VALID = ("real-defect",)
LUMO, M76 = "lumo", "m76"
ADR_0205 = (414, 184)
UNION_K = {M76: 3, "m44": 1}
STORED = re.compile(r"#\d+")
REJECTED = (("already has an item", "a reused number"), ("finding must be your number", "no number"),
            ("the note does not name", "a note with a file unnamed"),
            ("the note names these changed files with neither", "a note with a file unmarked"),
            ("names only code outside the changed part", "a claim naming only code outside the changed part"),
            (" is not in ", "a quote not in the file"), ("severity must be one of", "a bad severity"),
            ("hedges", "a hedge"), ("a blocker needs a cause_file and a cause", "a blocker with no cause"))
Say = Callable[[str], None]


def _load(path: Path) -> dict:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def reads(state: dict, tasks: Path) -> List[dict]:
    """Each answered slot's read from its task record: the stored blockers and concerns after the board's retry, the
    findings that passed on the first attempt, the attempts and the note."""
    out = []
    for s in state.get("slots") or []:
        if s["state"] != rd.ANSWERED:
            continue
        tid = s["tasks"][-1]["task_id"]
        task = _load(tasks / f"{tid}.json")
        res, tries = task.get("result") or {}, task.get("attempts") or []
        items = [{**b, "severity": sev} for sev in ("blocker", "concern") for b in res.get(sev + "s") or []]
        first = {o["finding"] for o in (tries[0]["outcomes"] if tries else []) if o["outcome"] == "passed"}
        note = res.get("note") or (tries[-1].get("note") if tries else "") or ""
        out.append({**s, "task_id": tid, "items": items, "first": first, "attempts": tries, "note": note,
                    "task_claimed_utc": (task.get("claim") or {}).get("claimed_utc")})
    return out


def phrases(manifest: dict, class_files=CLASS_FILES) -> List[str]:
    """The fixture ids, the known_bugs ids and the label classes; a one-word class (deletion) is a plain word, left out."""
    got = [f["id"] for f in manifest["fixtures"]] + [b["id"] for f in manifest["fixtures"] for b in f["known_bugs"]]
    for p in class_files:
        got += [c for c in (_load(p).get("classes") or {}) if re.search(r"[-_]", c)]
    return list(dict.fromkeys(got))


def _holds(text: str, phrase: str) -> bool:
    return re.search(rf"(?<![\w-]){re.escape(phrase)}(?![\w-])", text, re.I) is not None


def tree_holds(root: str, phrase: str, run: Callable = subprocess.run) -> bool:
    """A line of a file at HEAD holds the phrase as the answer is matched: a whole word, so a longer token holds none."""
    out = run(["git", "-C", root, "grep", "-h", "-i", "-F", "--text", "--no-color", "-e", phrase, "HEAD", "--"],
              capture_output=True, check=False)
    lines = out.stdout.decode("utf-8", "replace") if isinstance(out.stdout, bytes) else str(out.stdout or "")
    return out.returncode == 0 and any(_holds(line, phrase) for line in lines.splitlines())


def _texts(sent) -> List[str]:
    """Every text in what a worker sent, of any shape: an attempt's items, the rejected ones included, and its note."""
    if isinstance(sent, str):
        return [sent]
    if isinstance(sent, dict):
        sent = list(sent.values())
    return [s for v in sent for s in _texts(v)] if isinstance(sent, list) else []


def void_check(state: dict, tasks: Path, log: Path, zone: str = "utc", allowed=ALLOWED, words: Optional[List[str]] = None,
               run: Callable = subprocess.run, keep: bool = False, saved: Optional[List[int]] = None) -> Dict[str, List[str]]:
    """Each answered read's reasons to be void: a call of a tool outside the board's and the file tools' in its window from
    claim to answer, or a fixture id, a known_bugs id or a label phrase in its items or note, or in any attempt's items
    (the rejected ones included) or note, that no file of its tree holds as a whole word. A read with no reason maps to
    an empty list. A window with no logged call of the board's connector, where the read made its own board calls, is
    unknown (a wrong zone, a rotated or wrong log, a changed format): the read takes the verdict post saved in its slot
    when it first checked it (its slot number added to saved), and with none it is refused. keep (post's): a read with a
    saved verdict takes it unchecked, and each other read's verdict is saved in its slot."""
    events = keeper_log.parse(log.read_text(encoding="utf-8", errors="replace"), zone=zone)
    words = words if words is not None else phrases(rd.load_manifest())
    slots, out = {s["slot"]: s for s in state.get("slots") or []}, {}
    for r in reads(state, tasks):
        kept = r.get("void_verdict") or {}
        if keep and kept.get("board_call"):
            out[r["task_id"]] = list(kept["reasons"])
            continue
        why = []
        claimed = r.get("claimed_utc") or r.get("task_claimed_utc")
        if not claimed:
            raise rd.ReadError(f"slot {r['slot']} ({r['task_id']}) has no claim time in its slot or its task record: its "
                               "window for the tool calls is unknown, so it is neither void nor clean; add the claim's "
                               "claimed_utc to the slot by hand")
        start = rd._utc(claimed)
        end = rd._utc(r["attempts"][-1]["submitted_utc"]) if r["attempts"] else rd._utc(r["answered_utc"])
        calls = [e for e in events if e.kind in (keeper_log.TOOL, keeper_log.TOOL_FAILED) and start <= e.ts <= end]
        if not any(e.connector == BOARD for e in calls) and kept.get("board_call"):
            out[r["task_id"]] = list(kept["reasons"])
            if saved is not None:
                saved.append(r["slot"])
            continue
        if not any(e.connector == BOARD for e in calls):
            raise rd.ReadError(f"slot {r['slot']} ({r['task_id']}): {log} logs no call of {BOARD} from its claim at "
                               f"{claimed} to its answer at {end.strftime(rd.STAMP)}, though the read made its board "
                               "calls there: its window is unknown (a wrong --log-timezone, a rotated or wrong log, a "
                               "changed log format), so it is neither void nor clean")
        why += [f"a call of {e.connector}.{e.tool} at {e.ts.strftime(rd.STAMP)}" for e in calls if e.connector not in allowed]
        text = "\n".join([r["note"]] + [str(v) for it in r["items"] for k, v in it.items() if isinstance(v, str)]
                         + [s for a in r["attempts"] for s in _texts([a.get("items"), a.get("note")])])
        root = state["repos"][str(r["number"])]["root"]
        why += [f"names {w}, which no file of its tree holds" for w in words if _holds(text, w) and not tree_holds(root, w, run)]
        out[r["task_id"]] = why
        if keep:
            slots[r["slot"]]["void_verdict"] = {"reasons": why, "board_call": True}
    return out


def m76_items(globs: List[str], labels: dict, fixtures: List[str]) -> List[dict]:
    """M-76's stored blockers on the fixtures, in record and number order, from the records its labels file names."""
    from eval_harness.common import load_records, parse_blocker
    known = {rid: r["fixture"] for rid, r in labels["records"].items() if r["fixture"] in fixtures}
    out = []
    for _, rec in load_records(globs):
        rid = (rec.get("metadata") or {}).get("debate_id")
        if rid not in known:
            continue
        blockers = ((rec["outputs"]["round_history"] or [{}])[0].get("reviewer") or {}).get("blockers") or []
        for n, text in enumerate(blockers, 1):
            b = parse_blocker(str(text))
            out.append({"source": M76, "record": rid, "key": f"#{n}", "fixture": known[rid], "file": b["file"],
                        "quote": b["quote"], "claim": b["claim"]})
    return sorted(out, key=lambda x: (x["record"], int(x["key"][1:])))


def listing(rs: List[dict], pool: List[dict]) -> List[dict]:
    """Every stored blocker and concern of the reads, with as many of M-76's stored items drawn by a seed, shuffled and
    numbered; each row keeps its source for the score, and the labelers' view (shown) drops it."""
    lumo = [{"source": LUMO, "task_id": r["task_id"], "finding": it["finding"], "fixture": r["fixture"], "file": it["file"],
             "quote": it["quote"], "claim": it["claim"]} for r in rs for it in r["items"]]
    rows = lumo + random.Random(f"{rd.TAG}:m76").sample(pool, min(len(lumo), len(pool)))
    random.Random(f"{rd.TAG}:listing").shuffle(rows)
    return [{"id": f"item-{n:03}", **row} for n, row in enumerate(rows, 1)]


def shown(rows: List[dict]) -> List[dict]:
    return [{k: row[k] for k in ("id", "fixture", "file", "quote", "claim")} for row in rows]


def digest(rows: List[dict]) -> str:
    return hashlib.sha256(json.dumps(shown(rows), sort_keys=True).encode("utf-8")).hexdigest()[:16]


def rows_digest(rows: List[dict]) -> str:
    """The hash of the whole rows, the source, task, finding, record and number the labelers' view drops included."""
    return hashlib.sha256(json.dumps(rows, sort_keys=True).encode("utf-8")).hexdigest()[:16]


def write_key(path: Path, rows: List[dict]) -> str:
    """The listing's key, each item id to its source, task and finding or record and number, under the digest and the
    whole rows' hash; score and union number the items by it, never by a listing built again from what they are given. A
    key of another digest is kept: labels may already be made against it."""
    d = digest(rows)
    if path.exists() and _load(path).get("digest") != d:
        raise rd.ReadError(f"{path} holds the key of listing {_load(path).get('digest')}, not {d}: labels made against it "
                           "would go to other items; move it aside by hand if none were")
    rd.save_state(path, {"digest": d, "rows_digest": rows_digest(rows), "rows": rows})
    return d


def load_key(path: Path) -> Tuple[List[dict], str]:
    """The key's rows and digest; a key whose rows do not give both its digest and its whole rows' hash was edited."""
    if not path.exists():
        raise rd.ReadError(f"{path} holds no listing key: run listing first, and score and union with the key it wrote")
    got = _load(path)
    if digest(got["rows"]) != got.get("digest") or rows_digest(got["rows"]) != got.get("rows_digest"):
        raise rd.ReadError(f"{path}: its rows do not give its digest {got.get('digest')} and its rows_digest "
                           f"{got.get('rows_digest')}: the key was edited")
    return got["rows"], got["digest"]


def read_labels(path: Path, listing_digest: Optional[str] = None) -> Tuple[Dict[str, List[str]], set]:
    """A labels file; one that names the digest of another listing than the key's is refused."""
    got = _load(path)
    raw = got.get("labels", got) if isinstance(got, dict) else None
    if not isinstance(raw, dict):
        raise rd.ReadError(f"{path}: labels map item ids to lists of known-bug ids and classes")
    if listing_digest and got.get("digest") not in (None, listing_digest):
        raise rd.ReadError(f"{path} labels listing {got['digest']}, not the key's {listing_digest}")
    return ({k: [v] if isinstance(v, str) else list(v) for k, v in raw.items() if k not in ("valid", "digest")},
            set(got.get("valid") or VALID))


def verdict(tags: List[str], bugs: List[str], valid: set) -> str:
    found = sorted(t for t in tags if t in bugs)
    return "find:" + ",".join(found) if found else ("valid" if any(t in valid for t in tags) else "false")


def _bugs(manifest: dict) -> Dict[str, List[str]]:
    return {f["id"]: [b["id"] for b in f["known_bugs"]] for f in manifest["fixtures"]}


def tagged(rs: List[dict], rows: List[dict], labels: Dict[str, List[str]]) -> Tuple[List[dict], int]:
    """The reads with each item's labels (None when unlabeled), and the count of unlabeled items."""
    at = {(r["task_id"], r["finding"]): r["id"] for r in rows if r["source"] == LUMO}
    missing, out = 0, []
    for r in rs:
        items = []
        for it in r["items"]:
            tags = labels.get(at.get((r["task_id"], it["finding"]), ""))
            missing += tags is None
            items.append({**it, "tags": tags or []})
        out.append({**r, "items": items})
    return out, missing


def measures(rs: List[dict], manifest: dict, valid: set, first: bool = False) -> dict:
    """Mean recall over the known bugs (per bug, the share of its fixture's reads with a stored blocker that finds it;
    and with concerns counted; a bug whose fixture has no read is left out of it, and named), the valid share of stored blockers, false blockers a read and stored blockers a read
    on the clean fixtures. first: the first attempt's items alone."""
    bugs, kind = _bugs(manifest), {f["id"]: f["kind"] for f in manifest["fixtures"]}
    per = {b: {"stored": 0, "any": 0, "reads": 0} for bs in bugs.values() for b in bs}
    stored = valid_n = false = clean_stored = clean_reads = 0
    for r in rs:
        items = [it for it in r["items"] if not first or it["finding"] in r["first"]]
        blockers = [it for it in items if it["severity"] == "blocker"]
        for b in bugs[r["fixture"]]:
            per[b]["reads"] += 1
            per[b]["stored"] += any(b in it["tags"] for it in blockers)
            per[b]["any"] += any(b in it["tags"] for it in items)
        good = [verdict(it["tags"], bugs[r["fixture"]], valid) != "false" for it in blockers]
        stored, valid_n, false = stored + len(blockers), valid_n + sum(good), false + good.count(False)
        if kind[r["fixture"]] == "clean":
            clean_stored, clean_reads = clean_stored + len(blockers), clean_reads + 1

    def mean(k):
        rates = [v[k] / v["reads"] for v in per.values() if v["reads"]]
        return sum(rates) / len(rates) if rates else None
    return {"reads": len(rs), "mean_recall": mean("stored"), "mean_recall_any": mean("any"), "per_bug": per,
            "left_out": [b for b, v in per.items() if not v["reads"]], "stored": stored,
            "valid_share": valid_n / stored if stored else None,
            "false_per_read": false / len(rs) if rs else None,
            "clean_stored_per_read": clean_stored / clean_reads if clean_reads else None}


def rejected(rs: List[dict]) -> Counter:
    got = Counter()
    for r in rs:
        for o in (o for a in r["attempts"] for o in a["outcomes"] if o["outcome"] == "rejected"):
            got[next((kind for part, kind in REJECTED if part in str(o.get("why"))), "other")] += 1
    return got


def cause(claim: dict, keeper: List[dict]) -> str:
    """Why a claim ended with no answer: held when post withdrew its slot's task at the 4-claim rule or at a stop rule,
    the app closed or a rate-limit hold in its window by the keeper's actions, the keeper's release after max_nudges,
    the lease, newer board code, or another hand's release."""
    if claim.get("reason") == rd.LOST_WHY:
        return "the 4-claim rule"
    if str(claim.get("reason") or "").startswith(rd.STOPPED_WHY):
        return "a stop rule"
    end = claim.get("expired_utc") or claim.get("withdrawn_utc") or claim.get("superseded_utc") or claim["claimed_utc"]
    near = [k for k in keeper if claim["claimed_utc"] <= str(k.get("utc")) <= end]
    if any(k.get("action") == "relaunch" for k in near):
        return "the app closed"
    if any(k.get("reason") == "rate-limited" for k in near):
        return "a rate-limit hold"
    if str(claim.get("reason") or "").startswith("keeper:"):
        return "the keeper's release after max_nudges"
    if claim.get("expired_utc"):
        return "the lease"
    return "newer board code" if claim.get("superseded_utc") else "released by hand"


def ship(counted: List[dict], m: dict, manifest: dict, both_four: List[str]) -> str:
    per = Counter(r["fixture"] for r in counted)
    thin = [f["id"] for f in manifest["fixtures"] if per[f["id"]] < 2]
    if len(counted) < 24 or thin:
        return f"undecided: {len(counted)} counted reads" + (f", fewer than 2 on {', '.join(thin)}" if thin else "")
    lines = {"(2) false blockers a read at most 0.6": m["false_per_read"] <= 0.6,
             "(3) valid share of stored blockers at least 32%": m["valid_share"] is not None and m["valid_share"] >= 0.32,
             "(4) mean recall at least 0.15, or a find both labelers give of a bug no stored local read holds":
             (m["mean_recall"] or 0) >= 0.15 or bool(both_four)}
    missed = [k for k, ok in lines.items() if not ok]
    if missed:
        return "Lumo stays out of the held-out pool; missed: " + "; ".join(missed)
    return "proposed: Lumo as one read of the held-out pooled test, in that test's own registration (the owner decides)"


def agreement(rows: List[dict], a: Dict[str, List[str]], b: Dict[str, List[str]], bugs: Dict[str, List[str]],
              valid: set) -> Tuple[int, int]:
    both = [r for r in rows if r["id"] in a and r["id"] in b]
    return sum(verdict(a[r["id"]], bugs[r["fixture"]], valid) == verdict(b[r["id"]], bugs[r["fixture"]], valid)
               for r in both), len(both)


def _f(x: Optional[float], d: int = 3) -> str:
    return "n/a" if x is None else f"{x:.{d}f}"


def _say_measures(name: str, m: dict, say: Say) -> None:
    left = m["left_out"]
    say(f"{name}: {m['reads']} read(s); mean recall {_f(m['mean_recall'])}, with concerns {_f(m['mean_recall_any'])}"
        + (f" (over {len(m['per_bug']) - len(left)} of the {len(m['per_bug'])} known bugs; left out, with no read of "
           f"their fixture: {', '.join(left)})" if left else "") + "; "
        f"valid share {_f(m['valid_share'])} of {m['stored']} stored blocker(s); false blockers a read "
        f"{_f(m['false_per_read'], 2)}; stored blockers a read on the clean fixtures {_f(m['clean_stored_per_read'], 2)}")


def score(state: dict, tasks: Path, rows: List[dict], first: Path, second: Optional[Path], voids: Dict[str, List[str]],
          say: Say, keeper: Optional[List[dict]] = None, m76_labels: Optional[dict] = None,
          listing_digest: Optional[str] = None, keeper_path: Optional[Path] = None) -> dict:
    manifest, bugs = rd.load_manifest(), _bugs(rd.load_manifest())
    labels, valid = read_labels(first, listing_digest)
    rs, missing = tagged(reads(state, tasks), rows, labels)
    counted = [r for r in rs if not voids.get(r["task_id"])]
    slots = state["slots"]
    say(f"slots: {len(rs)} answered, {sum(1 for r in rs if voids.get(r['task_id']))} void, "
        f"{sum(1 for s in slots if s['state'] == rd.LOST)} lost, {sum(1 for s in slots if s['state'] == rd.OPEN)} open")
    for r in rs:
        if voids.get(r["task_id"]):
            say(f"  void: slot {r['slot']} ({r['fixture']}): " + "; ".join(voids[r["task_id"]]))
    board = type("B", (), {"dir": tasks})()
    pins = rd._pins(state)
    ended = [c for s in slots for c in rd.slot_claims(board, s, pins)]
    every = code = 0
    posted = [s for s in slots if s.get("tasks")]
    for s in posted:
        for t in s["tasks"]:
            task = rd.raw_task(board, t["task_id"])
            mine = rd.no_answer_claims(task) + ([task["claim"]] if task.get("claim") else [])
            every += len(mine)
            code += len(mine) if t.get("ended") == "code" else sum(rd._other_code(c, pins) for c in mine)
    say(f"claims: {_f(every / len(posted) if posted else None, 2)} a slot over the {len(posted)} posted, {code} of them "
        "outside the 4 for another code hash (under it, or on a task posted again for its live claim under it); ended "
        "with no answer by cause: "
        + (", ".join(f"{k} {n}" for k, n in Counter(cause(c, keeper or []) for c in ended).most_common()) or "none")
        + ("" if keeper else f"; no keeper action row was read{f' from {keeper_path}' if keeper_path else ''}, so a "
                             "closed app or a rate-limit hold counts as the lease or a release"))
    times = [s["answered_utc"] for s in slots if s["state"] == rd.ANSWERED]
    if state.get("first_post") and times:
        days = (rd._utc(max(times)) - rd._utc(state["first_post"])).total_seconds() / 86400
        say(f"days from the first post to the last answer: {days:.1f}")
    m = measures(counted, manifest, valid)
    _say_measures("counted reads", m, say)
    for b, v in m["per_bug"].items():
        say(f"  {b}: stored {v['stored']}, with concerns {v['any']}, of {v['reads']} read(s)")
    _say_measures("first attempt alone", measures(counted, manifest, valid, first=True), say)
    _say_measures("with the void reads", measures(rs, manifest, valid), say)
    same = [r for r in counted if r.get("no_new_chat")]
    say(f"counted reads with no new chat before their claim (reported, not void): {len(same)}"
        + (f", slot(s) {', '.join(str(r['slot']) for r in same)}" if same else ""))
    if same:
        _say_measures("counted reads, no new chat reads left out",
                      measures([r for r in counted if not r.get("no_new_chat")], manifest, valid), say)
    kinds = rejected(rs)
    say(f"rejected items: {sum(kinds.values())} in {len(rs)} read(s) (ADR-0205: {ADR_0205[0]} in {ADR_0205[1]} tasks): "
        + (", ".join(f"{k} {n}" for k, n in kinds.most_common()) or "none"))
    say(f"reads that needed the second attempt: {sum(1 for r in rs if len(r['attempts']) >= 2)}; reads whose claim "
        f"carried a facts file: {sum(1 for r in rs if r.get('facts'))}")
    seen = []
    for r in counted:
        if (r.get("app_version"), r.get("model")) not in seen:
            seen.append((r.get("app_version"), r.get("model")))
    if len(seen) > 1:
        for app, model in seen:
            _say_measures(f"app {app}, model {model}",
                          measures([r for r in counted if (r.get("app_version"), r.get("model")) == (app, model)],
                                   manifest, valid), say)
    two = read_labels(second, listing_digest)[0] if second else {}
    four = both_four(counted, rows, two, bugs)
    if second:
        s, n = agreement([x for x in rows if x["source"] == LUMO], labels, two, bugs, valid)
        say(f"labelers agree on {s} of {n} Lumo item(s)" + (f" ({100 * s / n:.0f}%)" if n else ""))
    if m76_labels is not None:
        own = {x["id"]: (m76_labels["records"].get(x["record"]) or {}).get("labels", {}).get(x["key"])
               for x in rows if x["source"] == M76}
        s, n = agreement([x for x in rows if x["source"] == M76], labels, {k: v for k, v in own.items() if v}, bugs, valid)
        say(f"the first labeler agrees with M-76's own labels on {s} of {n} mixed-in item(s)")
    verdict_line = (f"undecided: {missing} Lumo item(s) carry no label" if missing else ship(counted, m, manifest, four))
    say(verdict_line)
    return {"measures": m, "ship": verdict_line, "rejected": dict(kinds)}


def both_four(counted: List[dict], rows: List[dict], two: Dict[str, List[str]], bugs: Dict[str, List[str]]) -> List[str]:
    """Ship line (4)'s finds: a stored blocker of a counted read that both labelers give one of the four bugs no stored
    local read holds, a bug of that read's own fixture."""
    return [f"{r['task_id']}#{it['finding']}" for r in counted for it in r["items"] if it["severity"] == "blocker"
            for b in FOUR if b in bugs[r["fixture"]] and b in it["tags"] and b in two.get(_id(rows, r, it), [])]


def _id(rows: List[dict], r: dict, it: dict) -> str:
    return next((x["id"] for x in rows if x["source"] == LUMO and x["task_id"] == r["task_id"]
                 and x["finding"] == it["finding"]), "")


def pool_reads(labels: dict, manifest: dict) -> Dict[str, List[Tuple[frozenset, int]]]:
    """Each fixture's stored labeled reads as (the known bugs its stored blockers find, its false stored blockers)."""
    bugs, valid, out = _bugs(manifest), set(labels.get("valid") or VALID), {}
    for rec in labels["records"].values():
        if rec["fixture"] not in bugs:
            continue
        tags = [t for k, t in (rec.get("labels") or {}).items() if STORED.fullmatch(k)]
        found = frozenset(b for t in tags for b in t if b in bugs[rec["fixture"]])
        out.setdefault(rec["fixture"], []).append((found, sum(verdict(t, bugs[rec["fixture"]], valid) == "false" for t in tags)))
    return out


def union(base: Dict[str, list], k: int, manifest: dict, extra: Optional[Dict[str, list]] = None,
          only: Optional[List[str]] = None) -> dict:
    """Exact over every k-subset of each fixture's stored reads, and with extra, every one of its reads added: per bug the
    share of pools that find it, mean recall over the bugs, and false blockers a pool (each fixture's mean, averaged).
    only: the fixtures taken, the rest left out."""
    per, false, left = {}, [], []
    for f in manifest["fixtures"]:
        fid = f["id"]
        subsets, adds = list(combinations(base.get(fid) or [], k)), (extra.get(fid) if extra is not None else [None])
        if not subsets or not adds or (only is not None and fid not in only):
            left.append(fid)
            continue
        pools = [list(s) + ([a] if a else []) for s in subsets for a in adds]
        for b in f["known_bugs"]:
            per[b["id"]] = sum(any(b["id"] in r[0] for r in p) for p in pools) / len(pools)
        false.append(sum(sum(r[1] for r in p) for p in pools) / len(pools))
    return {"per_bug": per, "mean_recall": sum(per.values()) / len(per) if per else None,
            "false_per_pool": sum(false) / len(false) if false else None, "left_out": left}


def lumo_reads(counted: List[dict], valid: set, manifest: dict) -> Dict[str, list]:
    bugs, out = _bugs(manifest), {}
    for r in counted:
        tags = [it["tags"] for it in r["items"] if it["severity"] == "blocker"]
        out.setdefault(r["fixture"], []).append((frozenset(b for t in tags for b in t if b in bugs[r["fixture"]]),
                                                 sum(verdict(t, bugs[r["fixture"]], valid) == "false" for t in tags)))
    return out


def union_report(counted: List[dict], valid: set, pools: Dict[str, dict], say: Say, tag: str = "") -> dict:
    """Each pool alone and with one Lumo read, both over the fixtures with k stored reads and a counted Lumo read, so the
    gain compares like sets; the fixtures left out are listed."""
    manifest, out = rd.load_manifest(), {}
    lumo = lumo_reads(counted, valid, manifest)
    found = {b for rs in lumo.values() for r in rs for b in r[0]}
    for name, labels in pools.items():
        base, k = pool_reads(labels, manifest), UNION_K[name]
        shared = [f["id"] for f in manifest["fixtures"] if len(base.get(f["id"]) or []) >= k and lumo.get(f["id"])]
        alone, more = union(base, k, manifest, only=shared), union(base, k, manifest, lumo, only=shared)
        out[name] = {"alone": alone, "with": more}
        say(f"{name}{tag}: over {len(shared)} fixture(s) with {k} stored read(s) and a counted Lumo read"
            + (f"; left out: {', '.join(alone['left_out'])}" if alone["left_out"] else ""))
        for side, u in (("alone", alone), ("with one Lumo read", more)):
            say(f"{name} {k} read(s) {side}: mean recall {_f(u['mean_recall'])}, false blockers a pool "
                f"{_f(u['false_per_pool'], 2)}")
        theirs = {b for rs in base.values() for r in rs for b in r[0]}
        say(f"known bugs a Lumo read{tag} stores that no stored {name} read does: "
            f"{', '.join(sorted(found - theirs)) or 'none'}")
    return out


def _unions(rs: List[dict], voids: Dict[str, List[str]], valid: set, say: Say) -> None:
    """Each pool's union over the counted reads, again with the void reads when a read is void, as the entry asks of
    each rate, and again without the reads that had no new chat."""
    counted = [r for r in rs if not voids.get(r["task_id"])]
    pools = {M76: _load(M76_LABELS), "m44": _load(M44_LABELS)}
    union_report(counted, valid, pools, say)
    if len(counted) < len(rs):
        union_report(rs, valid, pools, say, " (with the void reads)")
    same = [r for r in counted if r.get("no_new_chat")]
    say(f"counted reads with no new chat before their claim (reported, not void): {len(same)}"
        + (f", slot(s) {', '.join(str(r['slot']) for r in same)}" if same else ""))
    if same:
        union_report([r for r in counted if not r.get("no_new_chat")], valid, pools, say, " (no new chat reads left out)")


def _write_listing(state: dict, tasks: Path, key: Path, m76_records: List[str], write: Optional[str], say: Say) -> int:
    """The listing and its key, refused while posting runs: a key written then is frozen without the reads to come."""
    still = [str(s["slot"]) for s in state["slots"] if s["state"] == rd.OPEN]
    if still and not state.get("stopped"):
        raise rd.ReadError(f"slot(s) {', '.join(still)} are open and post has not stopped: a key written now would "
                           "freeze the listing without their reads; list once post stops or every slot is answered or lost")
    if not m76_records:
        raise rd.ReadError("listing takes --m76-records, the globs of M-76's records whose stored blockers are "
                           "mixed in: with none, every item of the listing is Lumo's")
    fixtures = [f["id"] for f in rd.load_manifest()["fixtures"]]
    pool = m76_items(m76_records, _load(M76_LABELS), fixtures)
    if not pool:
        raise rd.ReadError(f"--m76-records {' '.join(m76_records)} hold no stored blocker of M-76's on the "
                           "fixtures: with none mixed in, every item of the listing is Lumo's")
    rows = listing(reads(state, tasks), pool)
    ours, drawn = (sum(1 for r in rows if r["source"] == s) for s in (LUMO, M76))
    d = write_key(key, rows)
    text = json.dumps(shown(rows), indent=2, ensure_ascii=False)
    if write:
        Path(write).write_text(text + "\n", encoding="utf-8")
    else:
        say(text)
    say(f"listing {d}: {len(rows)} item(s), {ours} of them Lumo's; {drawn} of M-76's drawn against Lumo's {ours}"
        + (f" (M-76's records hold only {len(pool)})" if drawn < ours else "") + f"; key in {key}")
    return 0


def main(argv: Optional[List[str]] = None, say: Say = print) -> int:
    p = argparse.ArgumentParser(prog="python -m tasks.lumo_dev_score", description=__doc__.splitlines()[0])
    p.add_argument("action", choices=("void", "listing", "score", "union"),
                   help="void: each read's reasons to be void from Lumo's log and its answer; listing: the shuffled items "
                        "for the labelers, no reader, round, time or task id, once post stopped or every slot is "
                        "answered or lost; score: every measure, line and agreement of "
                        "the entry from the board's task records and the labels; union: the exact union with M-76's and "
                        "M-44's stored labeled reads over every subset")
    p.add_argument("--state", help="the slots file (default mcp_records/m90_reads/slots.json)")
    p.add_argument("--tasks", help="the board's task folder (default mcp_records/tasks)")
    p.add_argument("--log", help="Lumo's log (void, score and union take it); a read whose window from claim to answer "
                                 f"logs no {BOARD} call takes the void verdict post saved for it, and with none is "
                                 "refused")
    p.add_argument("--log-timezone", default="utc", choices=keeper_log.TIMEZONES)
    p.add_argument("--allow", nargs="*", default=list(ALLOWED), help=f"connectors a read may call (default {' '.join(ALLOWED)})")
    p.add_argument("--m76-records", nargs="*", default=[],
                   help="listing (required): globs of M-76's records, for the mixed-in items")
    p.add_argument("--write", help="listing: write the labelers' listing to this file, not stdout")
    p.add_argument("--key", help="the listing's key, item id to source, task and finding, that listing writes and score and "
                                 "union number the items by (default listing_key.json beside the slots file)")
    p.add_argument("--labels", help="score, union: the Opus-family labels, item id to known-bug ids and classes; a "
                                    "\"digest\" in it must be the key's")
    p.add_argument("--second", help="score: the Sonnet-family labels, for the agreement")
    p.add_argument("--keeper-actions", help="score: the keeper's actions.jsonl, for the causes of the lost claims "
                                            "(default mcp_records/keeper/actions.jsonl, as post's)")
    a = p.parse_args(argv)
    from tasks.board import records_dir
    state_path = Path(a.state) if a.state else rd.default_state()
    state = rd.load_state(state_path)
    tasks = Path(a.tasks) if a.tasks else records_dir() / "tasks"
    key = Path(a.key) if a.key else state_path.parent / "listing_key.json"
    try:
        if not state.get("slots"):
            raise rd.ReadError("the slots file holds no slots: run tasks.lumo_dev_read build and post first")
        if a.action == "listing":
            return _write_listing(state, tasks, key, a.m76_records, a.write, say)
        if not a.log:
            raise rd.ReadError(f"{a.action} takes --log, Lumo's log: with none, no read's window is checked and every "
                               "read would count as clean")
        saved: List[int] = []
        voids = void_check(state, tasks, Path(a.log), a.log_timezone, tuple(a.allow), saved=saved)
        if saved:
            say(f"{len(saved)} read(s) whose window {a.log} no longer covers take the void verdict post saved when it "
                f"first checked them: slot(s) {', '.join(map(str, saved))}")
        if a.action == "void":
            chats = {r["task_id"]: r.get("no_new_chat") for r in reads(state, tasks)}
            for tid, why in voids.items():
                say(f"{tid}: " + ("void: " + "; ".join(why) if why else "not void")
                    + (f"; {chats[tid]} (reported, not void)" if chats.get(tid) else ""))
            return 0
        if not a.labels:
            raise rd.ReadError(f"{a.action} takes --labels")
        rows, d = load_key(key)
        say(f"listing {d}, from {key}")
        if a.action == "score":
            actions = Path(a.keeper_actions) if a.keeper_actions else rd.default_keeper_actions()
            score(state, tasks, rows, Path(a.labels), Path(a.second) if a.second else None, voids, say,
                  rd.keeper_rows(actions), _load(M76_LABELS), d, actions)
            return 0
        labels, valid = read_labels(Path(a.labels), d)
        rs, missing = tagged(reads(state, tasks), rows, labels)
        if missing:
            say(f"undecided: {missing} Lumo item(s) carry no label, so no union is counted")
            return 0
        _unions(rs, voids, valid, say)
        return 0
    except (rd.ReadError, OSError, ValueError, KeyError) as exc:
        say(f"error: {exc}")
        return 1


if __name__ == "__main__":
    sys.exit(main())
