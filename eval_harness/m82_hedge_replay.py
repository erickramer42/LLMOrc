"""M-82's no-model replay of the unchanged hedge check over stored, labeled corpus v2 records, per set and pooled."""

import argparse
import json
import sys
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from eval_harness.common import load_records, parse_blocker
from eval_harness.corpus import MANIFEST_V2, load_manifest, score_records
from llmorch.adjudication import HEDGE_PATTERNS, demote_hedged_blockers

REGISTRATION = "556f419"
TRIGGER = 0.15
POOLED = "pooled"


def hedge_words(text: str) -> List[str]:
    """The HEDGE_PATTERNS words in the text the hedge check reads, lower case, each once, in order."""
    words = [" ".join(m.group(0).lower().split()) for m in HEDGE_PATTERNS.finditer(text)]
    return list(dict.fromkeys(words))


def replay_row(row: dict) -> List[dict]:
    """Every item that reached the hedge check in one scored row: its stored blockers and its recorded hedge-demoted
    items, each with its label key, the text the check reads and whether demote_hedged_blockers demotes it now."""
    items = ([(f"#{i}", b["text"], False) for i, b in enumerate(row["blockers"], 1)]
             + [(f"#h{i}", h["text"], True) for i, h in enumerate(row.get("hedged", []), 1)])
    texts = [parse_blocker(text)["hedge_text"] for _, text, _ in items]
    indices = list(range(len(items)))
    out, _ = demote_hedged_blockers({"verdict": "reject", "blockers": indices,
                                     "blocker_evidence": [{"claim": t} for t in texts]}, "questions")
    moved_indices = set(out.get("questions") or [])
    return [{"key": key, "recorded_hedged": was, "demoted": i in moved_indices, "words": hedge_words(texts[i])}
            for i, (key, _, was) in enumerate(items)]


def _empty() -> dict:
    return {"runs": 0, "demoted_valid": 0, "demoted_false": 0, "stored_valid": 0, "stored_false": 0, "off_false": 0,
            "words": {}, "agree": {"both": 0, "replay_only": 0, "record_only": 0},
            "unlabeled_records": [], "unlabeled_items": [], "excluded": {}, "labels_without_record": 0,
            "fixtures": {}}


def _count(acc: dict, fixture: dict, items: List[dict], rec_labels: dict, valid_classes: set) -> None:
    """One fully labeled run: the demotion counts and the agreement tally from the replay's `demoted` flag, the stored
    figures from the record's own blockers (`recorded_hedged` false) and the check-off figures from every item."""
    bug_ids = [b["id"] for b in fixture.get("known_bugs", [])]
    f = acc["fixtures"].setdefault(fixture["id"], {"runs": 0, "bugs": {b: {"stored": 0, "off": 0} for b in bug_ids}})
    acc["runs"] += 1
    f["runs"] += 1
    stored, off = set(), set()
    for item in items:
        if item["demoted"] or item["recorded_hedged"]:
            agree = ("both" if item["demoted"] and item["recorded_hedged"]
                     else "replay_only" if item["demoted"] else "record_only")
            acc["agree"][agree] += 1
        tags = rec_labels[item["key"]]
        bugs = {t for t in tags if t in bug_ids}
        valid = bool(bugs) or any(t in valid_classes for t in tags)
        off |= bugs
        if not valid:
            acc["off_false"] += 1
        if item["demoted"]:
            acc["demoted_valid" if valid else "demoted_false"] += 1
            for w in item["words"]:
                cell = acc["words"].setdefault(w, {"valid": 0, "false": 0})
                cell["valid" if valid else "false"] += 1
        if not item["recorded_hedged"]:
            stored |= bugs
            acc["stored_valid" if valid else "stored_false"] += 1
    for b in stored:
        f["bugs"][b]["stored"] += 1
    for b in off:
        f["bugs"][b]["off"] += 1


def _finish(acc: dict) -> dict:
    runs = acc["runs"]
    rates: Dict[str, List[float]] = {"stored": [], "off": []}
    for f in acc["fixtures"].values():
        for r in f["bugs"].values():
            for k in rates:
                rates[k].append(r[k] / f["runs"])
    demoted = acc["demoted_valid"] + acc["demoted_false"]
    out = {k: v for k, v in acc.items() if k != "fixtures"}
    out.update({
        "valid_demoted_per_run": acc["demoted_valid"] / runs if runs else None,
        "false_demoted_per_run": acc["demoted_false"] / runs if runs else None,
        "valid_share_demoted": acc["demoted_valid"] / demoted if demoted else None,
        "recall_bugs": len(rates["stored"]),
        "mean_recall_stored": sum(rates["stored"]) / len(rates["stored"]) if rates["stored"] else None,
        "mean_recall_check_off": sum(rates["off"]) / len(rates["off"]) if rates["off"] else None,
        "false_blockers_per_run_stored": acc["stored_false"] / runs if runs else None,
        "false_blockers_per_run_check_off": acc["off_false"] / runs if runs else None,
        "per_bug": {fid: {b: (r["stored"], r["off"], f["runs"]) for b, r in f["bugs"].items()}
                    for fid, f in acc["fixtures"].items()},
    })
    return out


def replay(sets: List[Tuple[str, List[tuple], dict]], manifest: dict) -> dict:
    """Per named set of (path, record) pairs and its labels, and pooled over every set's runs (each fixture's runs
    summed across sets before its per-bug rate), the replay's counts. A first attempt with no label, an item with no
    label, a record the scorer excludes and a labeled record with no record file are each counted and named, never
    scored; a run with any unlabeled item is left out whole, so it enters no rate and no count."""
    pooled = _empty()
    out = {}
    for name, records, labels in sets:
        acc = _empty()
        scores = score_records(records, manifest)
        for _, reason in scores["excluded"]:
            acc["excluded"][reason] = acc["excluded"].get(reason, 0) + 1
        valid_classes = set(labels.get("valid", []))
        seen = set()
        for entry in scores["fixtures"].values():
            for row in entry["rows"]:
                seen.add(row["id"])
                rec_labels = (labels["records"].get(row["id"]) or {}).get("labels")
                if rec_labels is None:
                    acc["unlabeled_records"].append(row["id"])
                    continue
                items = replay_row(row)
                missing = [f"{row['id']} {item['key']}" for item in items if item["key"] not in rec_labels]
                if missing:
                    acc["unlabeled_items"] += missing
                    continue
                for target in (acc, pooled):
                    _count(target, entry["fixture"], items, rec_labels, valid_classes)
        ids = {rec["metadata"]["debate_id"] for _, rec in records}
        acc["labels_without_record"] = sum(1 for r in labels["records"] if r not in ids)
        for k in ("unlabeled_records", "unlabeled_items"):
            pooled[k] += acc[k]
        for reason, n in acc["excluded"].items():
            pooled["excluded"][reason] = pooled["excluded"].get(reason, 0) + n
        pooled["labels_without_record"] += acc["labels_without_record"]
        out[name] = _finish(acc)
    out[POOLED] = _finish(pooled)
    p = out[POOLED]["valid_demoted_per_run"]
    out[POOLED]["trigger"] = {"line": TRIGGER, "reached": p is not None and p >= TRIGGER}
    return out


def _fmt(x: Optional[float], digits: int = 3) -> str:
    return "-" if x is None else f"{x:.{digits}f}"


def print_report(result: dict) -> None:
    print(f"M-82 hedge replay (registered {REGISTRATION}): demote_hedged_blockers unchanged, no model")
    print(f"{'set':<8} {'runs':>4} {'valid':>5} {'false':>5} {'valid/run':>9} {'false/run':>9} {'share':>6} "
          f"{'recall stored':>13} {'recall off':>10} {'FP/run stored':>13} {'FP/run off':>10}")
    for name, s in result.items():
        share = "-" if s["valid_share_demoted"] is None else f"{s['valid_share_demoted']:.0%}"
        print(f"{name:<8} {s['runs']:>4} {s['demoted_valid']:>5} {s['demoted_false']:>5} "
              f"{_fmt(s['valid_demoted_per_run']):>9} {_fmt(s['false_demoted_per_run']):>9} {share:>6} "
              f"{_fmt(s['mean_recall_stored']):>13} {_fmt(s['mean_recall_check_off']):>10} "
              f"{_fmt(s['false_blockers_per_run_stored']):>13} {_fmt(s['false_blockers_per_run_check_off']):>10}")
    for name, s in result.items():
        words = ", ".join(f"{w} {c['valid']}/{c['false']}" for w, c in sorted(s["words"].items()))
        print(f"\n{name}: per hedge word, valid/false demoted: {words or 'none'}")
        a = s["agree"]
        print(f"  against the record: {a['both']} demoted in both, {a['replay_only']} only by the replay, "
              f"{a['record_only']} only in the record")
        left = ", ".join(f"{n} {r}" for r, n in sorted(s["excluded"].items()))
        print(f"  left out: {len(s['unlabeled_records'])} unlabeled first attempt(s), {len(s['unlabeled_items'])} "
              f"unlabeled item(s) (each one's run left out whole), {s['labels_without_record']} labeled record(s) with no file"
              + (f"; excluded by the scorer: {left}" if left else ""))
        for x in s["unlabeled_records"] + s["unlabeled_items"]:
            print(f"  UNLABELED {x}")
    t = result[POOLED]["trigger"]
    print(f"\npooled valid hedge-demoted items per labeled run {_fmt(result[POOLED]['valid_demoted_per_run'])}: "
          f"the {t['line']} trigger is {'reached' if t['reached'] else 'not reached'}")


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--set", nargs=3, action="append", required=True, metavar=("NAME", "RECORDS", "LABELS"),
                    help="a record set: its name, a glob of its measurement records and its labels file; repeatable")
    ap.add_argument("--manifest", default=str(MANIFEST_V2), help="the corpus manifest (default: corpus v2)")
    ap.add_argument("--json", action="store_true", help="print the result as JSON")
    args = ap.parse_args(argv)
    manifest = load_manifest(Path(args.manifest))
    sets = [(name, load_records([pattern]), json.loads(Path(labels).read_text(encoding="utf-8")))
            for name, pattern, labels in args.set]
    result = replay(sets, manifest)
    if args.json:
        print(json.dumps(result, indent=1))
    else:
        print_report(result)
    return 0


if __name__ == "__main__":
    sys.exit(main())
