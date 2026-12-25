"""The hosted check and its shadow routes (ADR-0097) scored against blind labels: each labeled blocker joined to every route's row in the pull request records, a pending Lumo row answered from the board; no model."""

import argparse
import json
import sys
from pathlib import Path
from typing import Dict, List, Optional

from llmorch import hosted_check
from tasks import pr_verify
from tasks.board import Board, TaskError, records_dir
from tasks.pr_shadow import PENDING

HOSTED = "hosted"
ROUTES = (HOSTED, "lumo", "local")
VALID, FALSE = "valid", "false"


def key(record: dict, finding: int) -> str:
    """A blocker's label key: pr<number>_<head, 12 characters>#<finding>."""
    return f"pr{record['pr']}_{record['head'][:12]}#{finding}"


def load(folder: Path) -> List[dict]:
    """The pull request records in the folder that hold a hosted row."""
    out = []
    for path in sorted(folder.glob("*.json")):
        record = json.loads(path.read_text(encoding="utf-8"))
        if (record.get("hosted") or {}).get("items"):
            out.append(record)
    return out


def join(records: List[dict], board: Optional[Board] = None) -> Dict[str, Dict[str, dict]]:
    """Each blocker's row by route; a pending Lumo row takes its task's
    answer when a board is given. A standing hosted row (ADR-0167) is
    read by the release alone and is not scored."""
    out: Dict[str, Dict[str, dict]] = {}
    for record in records:
        for item in record["hosted"]["items"]:
            if item.get("standing"):
                continue
            out.setdefault(key(record, item["finding"]), {})[HOSTED] = item
        for item in (record.get("shadow") or {}).get("items", []):
            if item["verdict"] == PENDING and board is not None and item.get("task_id"):
                try:
                    got = pr_verify.answer(board, {"task_id": item["task_id"]})
                    item = {**item, "verdict": got["verdict"], "reason": got.get("reason")}
                except TaskError:
                    pass
            out.setdefault(key(record, item["finding"]), {})[item["route"]] = item
    return out


def _tally(labels: Dict[str, str], rows: Dict[str, dict]) -> dict:
    """One route's counts over its labeled rows with a verdict; a blocker
    is scored as dropped when its row is refuted or unclear (hosted_check.AGAINST),
    the rule the hosted step applied before hc5 and the one the scored measurements read."""
    final = {k: r for k, r in rows.items() if r["verdict"] != PENDING}
    valid = [k for k in final if labels[k] == VALID]
    false = [k for k in final if labels[k] == FALSE]
    demoted = {k for k, r in final.items() if r["verdict"] in hosted_check.AGAINST}
    answered = [k for k, r in final.items() if r["verdict"] in hosted_check.ANSWERS]
    right = [k for k in final if (k in demoted) == (labels[k] == FALSE)]
    answered_right = [k for k in answered if (final[k]["verdict"] == hosted_check.SUPPORTED)
                      == (labels[k] == VALID)]
    timed = [r["secs"] for r in final.values() if isinstance(r.get("secs"), (int, float))]
    cost = sum(float(r.get("cost_usd") or 0.0) for r in final.values())
    n = len(final)
    return {"n": n, "valid": len(valid), "false": len(false),
            "pending": len(rows) - n,
            "verdicts": {v: sum(r["verdict"] == v for r in final.values())
                         for v in sorted({r["verdict"] for r in final.values()})},
            "accuracy": round(len(right) / n, 4) if n else None,
            "answered_accuracy": round(len(answered_right) / len(answered), 4) if answered else None,
            "false_refutes": sum(final[k]["verdict"] == hosted_check.REFUTED for k in valid),
            "valid_demoted": sum(k in demoted for k in valid),
            "false_kept": sum(k not in demoted for k in false),
            "unclear_rate": round(sum(r["verdict"] == hosted_check.UNCLEAR for r in final.values())
                                  / n, 4) if n else None,
            "no_verdict": n - len(answered),
            "cost_usd": round(cost, 6),
            "cost_per_blocker_usd": round(cost / n, 6) if n else None,
            "mean_secs": round(sum(timed) / len(timed), 1) if timed else None}


def score(labels: Dict[str, str], joined: Dict[str, Dict[str, dict]],
          routes=ROUTES) -> dict:
    """Each route over every labeled blocker it has a row for, and again
    over the blockers every route answered (paired)."""
    bad = sorted(k for k, v in labels.items() if v not in (VALID, FALSE))
    if bad:
        raise ValueError(f"labels must be {VALID} or {FALSE}: {', '.join(bad)}")
    labeled = {k: joined[k] for k in labels if k in joined}
    paired = [k for k, by in labeled.items()
              if all(r in by and by[r]["verdict"] != PENDING for r in routes)]
    return {"labels": len(labels), "unmatched": sorted(k for k in labels if k not in joined),
            "routes": {r: _tally(labels, {k: by[r] for k, by in labeled.items() if r in by})
                       for r in routes},
            "paired": {"n": len(paired),
                       "routes": {r: _tally(labels, {k: labeled[k][r] for k in paired})
                                  for r in routes}}}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--labels", required=True,
                    help='JSON {"labels": {"pr<n>_<head12>#<finding>": "valid" or "false"}}')
    ap.add_argument("--records", type=Path, default=records_dir() / "pr_reviews",
                    help="the pull request records folder")
    ap.add_argument("--board", type=Path, default=None,
                    help="the board folder, to answer Lumo rows still pending")
    args = ap.parse_args(argv)
    labels = json.loads(Path(args.labels).read_text(encoding="utf-8"))["labels"]
    board = Board(args.board) if args.board else None
    try:
        out = score(labels, join(load(args.records), board))
    except ValueError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2
    print(json.dumps(out, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
