"""The Fifty-Second Measurement's blind listing: 40 stored blockers of the corpus v2 baseline, their text and fixture diff only; no model."""

import argparse
import json
import random
from pathlib import Path
from typing import Dict, List

from eval_harness.common import read_input
from eval_harness.corpus import MANIFEST_V2, REPO_ROOT, load_manifest
from llmorch.debate import text_sha256

VERDICTS = REPO_ROOT / "eval_harness" / "corpus_v2_m51_verdicts.json"
SEED = 52
PER_POOL = 20


def draw(verdicts: List[dict], seed: int = SEED, per_pool: int = PER_POOL) -> List[dict]:
    """per_pool supported and per_pool other verdicts, each pool sorted by (record, key)."""
    rng = random.Random(seed)
    order = sorted(verdicts, key=lambda v: (v["record"], v["key"]))
    supported = [v for v in order if v["verdict"] == "supported"]
    others = [v for v in order if v["verdict"] != "supported"]
    if len(supported) < per_pool or len(others) < per_pool:
        raise SystemExit("ERROR: a pool holds fewer verdicts than the sample takes")
    return rng.sample(supported, per_pool) + rng.sample(others, per_pool)


def listing(picked: List[dict], records_dir: Path, seed: int = SEED) -> Dict[str, object]:
    """Blockers grouped by fixture in manifest order, shuffled within a fixture, numbered in that order."""
    rng = random.Random(seed)
    manifest = load_manifest(MANIFEST_V2)
    by_hash = {text_sha256(read_input(str(f["diff_path"]))): f for f in manifest["fixtures"]}
    grouped: Dict[str, List[dict]] = {f["id"]: [] for f in manifest["fixtures"]}
    for v in picked:
        rec = json.loads((records_dir / f"measurement_{v['record']}.json").read_text(encoding="utf-8"))
        fixture = by_hash[rec["inputs"]["diff_sha256"]]
        blockers = rec["outputs"]["round_history"][0]["reviewer"]["blockers"]
        index = int(v["key"].lstrip("#")) - 1
        grouped[fixture["id"]].append({"record": v["record"], "key": v["key"],
                                       "text": str(blockers[index])})
    lines, mapping, n = [], [], 0
    for fixture in manifest["fixtures"]:
        items = grouped[fixture["id"]]
        if not items:
            continue
        rng.shuffle(items)
        lines += [f"===== FIXTURE {fixture['id']} =====", "", "KNOWN BUGS"]
        lines += [f"- {b['id']} ({b['file']}): {b['summary']}" for b in fixture["known_bugs"]]
        lines += ["", "DIFF", read_input(str(fixture["diff_path"])).rstrip("\n"), "", "BLOCKERS", ""]
        for item in items:
            n += 1
            mapping.append({"n": n, "fixture": fixture["id"], "record": item["record"],
                            "key": item["key"]})
            lines += [f"--- {n:02d} ---", item["text"], ""]
    return {"text": "\n".join(lines) + "\n", "mapping": mapping}


def main(argv=None) -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--records-dir", type=Path, required=True)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--map-out", type=Path, required=True)
    args = ap.parse_args(argv)
    verdicts = json.loads(VERDICTS.read_text(encoding="utf-8"))["verdicts"]
    result = listing(draw(verdicts), args.records_dir)
    args.out.write_text(result["text"], encoding="utf-8")
    args.map_out.write_text(json.dumps(result["mapping"], indent=1), encoding="utf-8")
    print(f"wrote {len(result['mapping'])} blockers")


if __name__ == "__main__":
    main()
