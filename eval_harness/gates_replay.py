"""The blocker gates (ADR-0090) replayed on labeled corpus v2 round-1 records: valid share, valid blockers lost and recall per known bug for each gate alone and stacked; no model."""

import argparse
import json
import sys
from collections import Counter, defaultdict
from pathlib import Path
from typing import Dict, List, Optional

from eval_harness.common import load_records, parse_blocker, read_input, reviewer_status
from eval_harness.corpus import MANIFEST_V2, load_manifest
from llmorch import blocker_gates as bg
from llmorch.debate import text_sha256
from llmorch.pack_facts import git_reader

CONFIGS = {"none": (), "G1": ("thread",), "G2": ("claim",), "G3": ("vote",),
           "G1+G2": ("thread", "claim"), "G1+G2+G3": ("thread", "claim", "vote")}


def evidence(text: str) -> dict:
    """A stored blocker's fields as normalization's blocker_evidence holds them."""
    fields = parse_blocker(text)
    return {"file": fields["file"].strip(), "quote": fields["quote"].strip(),
            "assertion": fields["claim"].strip(), "claim": fields["hedge_text"]}


def collect_items(records: List[tuple], manifest: dict, labels: dict, repo: Optional[str],
                  m: int, k: int) -> dict:
    """Each labeled stored blocker of the first-attempt records with its
    validity, known bugs and each gate's outcome; the vote groups each
    fixture's runs in record order into groups of k."""
    by_hash = {text_sha256(read_input(str(f["diff_path"]))): f for f in manifest["fixtures"]}
    read = git_reader(repo) if repo else None
    contexts: Dict[str, bg.GateContext] = {}
    valid_classes = set(labels.get("valid", []))
    items, runs = [], defaultdict(list)
    for _, rec in records:
        rid = rec["metadata"]["debate_id"]
        fixture = by_hash.get(rec.get("inputs", {}).get("diff_sha256"))
        rec_labels = (labels["records"].get(rid) or {}).get("labels")
        rounds = rec["outputs"]["round_history"]
        if (fixture is None or rec_labels is None or not rounds
                or reviewer_status(rounds[0]) in ("retry", "failed")):
            continue
        fid = fixture["id"]
        if fid not in contexts:
            index = json.loads(Path(fixture["index_path"]).read_text(encoding="utf-8"))
            contexts[fid] = bg.gate_context(read_input(str(fixture["diff_path"])), index, read,
                                            bg.ALL_GATES, (m, k))
        ctx, bugs = contexts[fid], [b["id"] for b in fixture.get("known_bugs", [])]
        runs[fid].append(rid)
        for n, text in enumerate(rounds[0]["reviewer"].get("blockers") or [], 1):
            tags = rec_labels.get(f"#{n}")
            if tags is None:
                continue
            ev = evidence(str(text))
            found = sorted(set(tags) & set(bugs))
            items.append({"fixture": fid, "rid": rid, "key": f"#{n}", "tags": tags,
                          "bugs": found, "valid": bool(found) or bool(set(tags) & valid_classes),
                          "thread": bg.thread_gate(ev, ctx), "claim": bg.claim_gate(ev, ctx),
                          "spot": bg.location(ev, ctx.sources)})
    group = {}
    for _fid, rids in runs.items():
        for j in range(0, len(rids), k):
            for rid in rids[j:j + k]:
                group[rid] = rids[j:j + k]
    spots = defaultdict(list)
    for it in items:
        if it["spot"]:
            spots[it["rid"]].append(it["spot"])
    for it in items:
        it["vote"] = bg.recurs(it["spot"], [spots[r] for r in group[it["rid"]]]) < m
    known = {f["id"]: [b["id"] for b in f.get("known_bugs", [])] for f in manifest["fixtures"]}
    return {"items": items, "runs": dict(runs), "bugs": {f: known[f] for f in runs}}


def stands(item: dict, gates: tuple) -> bool:
    return not any(item[g] for g in gates)


def summarize(data: dict, gates: tuple) -> dict:
    items, runs = data["items"], data["runs"]
    kept = [i for i in items if stands(i, gates)]
    lost = [i for i in items if i["valid"] and not stands(i, gates)]
    recall = {b: (len({i["rid"] for i in kept if b in i["bugs"]}), len(runs[f]))
              for f, bugs in data["bugs"].items() for b in bugs}
    rates = [n / of for n, of in recall.values() if of]
    return {"kept": len(kept), "valid": sum(i["valid"] for i in kept),
            "lost": dict(Counter(b for i in lost for b in i["bugs"] or i["tags"][:1])),
            "false_cut": dict(Counter(i["tags"][0] for i in items
                                      if not i["valid"] and not stands(i, gates))),
            "recall": recall, "mean_recall": sum(rates) / len(rates) if rates else None}


def main(argv: Optional[List[str]] = None) -> None:
    parser = argparse.ArgumentParser(description="Replay the blocker gates on labeled records")
    parser.add_argument("records", nargs="+", help="Record paths or globs")
    parser.add_argument("--labels", required=True, help="Hand labels (corpus_v2_*labels.json)")
    parser.add_argument("--repo", help="The reviewed repository, for the changed files' bases")
    parser.add_argument("--vote", default="2/5", help="m/k for the recurrence vote")
    parser.add_argument("--json", action="store_true", help="Print the summaries as JSON")
    args = parser.parse_args(argv)
    m, k = bg.vote_rule(args.vote)
    labels = json.loads(Path(args.labels).read_text(encoding="utf-8"))
    data = collect_items(load_records(args.records), load_manifest(MANIFEST_V2), labels,
                         args.repo, m, k)
    out = {name: summarize(data, gates) for name, gates in CONFIGS.items()}
    sys.stdout.reconfigure(encoding="utf-8")
    if args.json:
        print(json.dumps({n: {**s, "recall": {b: f"{a}/{c}" for b, (a, c) in s["recall"].items()}}
                          for n, s in out.items()}, indent=1))
        return
    print(f"runs {sum(map(len, data['runs'].values()))}, vote {m} of {k}")
    for name, s in out.items():
        share = s["valid"] / s["kept"] if s["kept"] else 0.0
        print(f"{name:<9} kept {s['kept']:>3}  valid {s['valid']:>3} ({share:.0%})  "
              f"mean recall {s['mean_recall']:.3f}  valid lost {sum(s['lost'].values())} "
              f"{s['lost']}  false cut {s['false_cut']}")
        print("          recall " + ", ".join(f"{b} {a}/{c}" for b, (a, c) in s["recall"].items()))


if __name__ == "__main__":
    main()
