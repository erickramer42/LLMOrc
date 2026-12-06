"""The Fortieth Measurement's F2 and F3 replay: the audit fixture's findings against the files their board tasks gave; no model."""

import argparse
import json
import subprocess
import sys
from collections import Counter
from pathlib import Path
from typing import Dict, List, Optional

from eval_harness import claim_checks

ROOT = Path(__file__).resolve().parent.parent
FIXTURE = ROOT / "docs" / "fixtures" / "m40_audit" / "findings.json"


class Repo:
    """The reviewed repository's files at a commit, read once each."""

    def __init__(self, path: Path):
        self.path, self.cache = path, {}

    def git(self, *args: str) -> subprocess.CompletedProcess:
        return subprocess.run(["git", "-C", str(self.path), *args], capture_output=True,
                              encoding="utf-8", errors="replace")

    def show(self, commit: str, path: str) -> Optional[str]:
        key = (commit, path)
        if key not in self.cache:
            done = self.git("show", f"{commit}:{path}")
            self.cache[key] = done.stdout if done.returncode == 0 else None
        return self.cache[key]

    def naming(self, commit: str, name: str) -> List[str]:
        done = self.git("grep", "-l", "-w", "-F", name, commit, "--")
        return [line.split(":", 1)[1] for line in done.stdout.splitlines() if ":" in line]


def _squash(text: str) -> str:
    return " ".join(str(text).split())


def task_for(finding: dict, tasks: List[dict]) -> Optional[dict]:
    """The board task at the finding's head whose answer holds its claim."""
    claim = _squash(finding["claim"])
    for task in tasks:
        if task.get("commit", "")[:12] != finding["head"][:12]:
            continue
        for attempt in task.get("attempts", []):
            if any(o.get("item") and _squash(o["item"].get("claim", "")) == claim
                   for o in attempt.get("outcomes", [])):
                return task
    return None


def replay_one(finding: dict, task: dict, repo: Repo, tasks_dir: Path) -> dict:
    commit = task["commit"]
    given = {f["path"]: repo.show(commit, f["path"]) for f in task["claim"]["files"]}
    missing = sorted(p for p, t in given.items() if t is None)
    given = {p: t for p, t in given.items() if t is not None}
    diff = (tasks_dir / task["diff"]["path"]).read_text(encoding="utf-8") if task.get("diff") else ""
    elsewhere: Dict[str, str] = {}
    for name in claim_checks.claim_names(finding["claim"]):
        for path in repo.naming(commit, name):
            if path not in given and path not in elsewhere:
                elsewhere[path] = repo.show(commit, path) or ""
    return {"id": finding["id"], "pr": finding["pr"], "kind": finding["kind"],
            "label": finding["label"], "task": task["task_id"], "given": len(given),
            "unreadable": missing,
            "f3_unfound": claim_checks.unfound_quotes(finding["claim"], given, diff),
            "f2_unread": sorted(claim_checks.unread_names(finding["claim"], given, elsewhere))}


def tally(rows: List[dict]) -> dict:
    f3 = Counter(r["label"] for r in rows if r["f3_unfound"])
    f2 = Counter(r["label"] for r in rows if r["f2_unread"] and not r["f3_unfound"])
    return {"findings": len(rows), "labels": dict(Counter(r["label"] for r in rows)),
            "f3_dropped": dict(f3), "f2_demoted_after_f3": dict(f2),
            "f2_demoted_alone": dict(Counter(r["label"] for r in rows if r["f2_unread"]))}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--repo", required=True, help="a clone of the reviewed repository")
    ap.add_argument("--tasks", required=True, help="the board's task directory")
    ap.add_argument("--fixture", default=str(FIXTURE))
    ap.add_argument("--out", help="write the per-finding rows and the tally here as JSON")
    args = ap.parse_args(argv)
    tasks_dir = Path(args.tasks)
    tasks = []
    for path in sorted(tasks_dir.glob("task_*.json")):
        tasks.append(json.loads(path.read_text(encoding="utf-8")))
    repo, rows = Repo(Path(args.repo)), []
    for finding in json.loads(Path(args.fixture).read_text(encoding="utf-8")):
        task = task_for(finding, tasks)
        if task is None:
            print(f"{finding['id']}: no task holds its claim", file=sys.stderr)
            return 1
        rows.append(replay_one(finding, task, repo, tasks_dir))
    for r in rows:
        if r["f3_unfound"] or r["f2_unread"] or r["unreadable"]:
            print(json.dumps({k: r[k] for k in ("id", "label", "kind", "f3_unfound",
                                                "f2_unread", "unreadable")}))
    out = {"rows": rows, "tally": tally(rows)}
    print(json.dumps(out["tally"], indent=1))
    if args.out:
        Path(args.out).write_text(json.dumps(out, indent=1), encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
