"""Adds the route record (ADR-0112) to each recorded pull request head that lacks one, from the project's clone; a dry run unless --apply."""

import argparse
import json
import os
import sys
from collections import Counter
from pathlib import Path
from typing import Dict, List, Optional

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tasks import pr_route  # noqa: E402
from tasks.board import Board  # noqa: E402
from tasks.pr_review import github_project  # noqa: E402
from tasks.pr_rules import pr_records  # noqa: E402
from tasks.projects import Project  # noqa: E402


def route_of(board: Board, proj: Project, record: dict) -> Optional[dict]:
    """The route of a record from today's rules and pool: None when it names no base to read from."""
    if not record.get("base"):
        return None
    sides = proj.pair.sides if proj.pair and record.get("pair_task") else None
    labels = [x for x in record.get("labels") or [] if isinstance(x, str)]
    return pr_route.of_head(board, proj, record["base"], record["head"], labels, sides,
                            read=bool(record.get("task_id")))


def _write(path: Path, record: dict) -> bool:
    """Adds the route to the file as it is now; False when the file gained one meanwhile."""
    now = json.loads(path.read_text(encoding="utf-8"))
    if "route" in now:
        return False
    now["route"] = record["route"]
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(now, indent=2, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, path)
    return True


def backfill(board: Board, proj: Project, apply: bool = False) -> Dict[str, Counter]:
    """Counts by class, by reader and by model of the routes found, and of records skipped."""
    counts: Dict[str, Counter] = {"class": Counter(), "reader": Counter(), "model": Counter(),
                                  "skipped": Counter()}
    for path, record in pr_records(board, proj.github):
        if "route" in record:
            counts["skipped"]["has a route"] += 1
            continue
        found = route_of(board, proj, record)
        if found is None:
            counts["skipped"]["no base recorded"] += 1
            continue
        counts["class"][found["class"]] += 1
        counts["reader"][found["reader"]] += 1
        counts["model"][str(found["model"])] += 1
        if apply and not _write(path, {"route": found}):
            counts["skipped"]["gained a route while running"] += 1
    return counts


def report(counts: Dict[str, Counter], apply: bool) -> List[str]:
    total = sum(counts["class"].values())
    out = [f"{'wrote' if apply else 'would write'} {total} routes"]
    for key in ("class", "reader", "model", "skipped"):
        out.append(f"{key}: " + (", ".join(f"{k} {n}" for k, n in sorted(counts[key].items(), key=lambda x: (-x[1], x[0]))) or "none"))
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="add the route record to recorded pull request heads")
    ap.add_argument("--project", required=True)
    ap.add_argument("--apply", action="store_true", help="write the records; without it, count only")
    args = ap.parse_args(argv)
    board = Board()
    print("\n".join(report(backfill(board, github_project(board, args.project), args.apply), args.apply)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
