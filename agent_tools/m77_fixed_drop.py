"""M-77's count of the earlier blockers a stored delta read answered fixed that review rules r21 would hold, by git alone."""

import json
import re
import sys
from collections import Counter
from pathlib import Path
from typing import Dict, List, Optional

from tasks import pr_rules
from tasks.board import records_dir
from tasks.projects import Project, ProjectError, load_project, projects_path

NAME = re.compile(r"(?P<repo>.+)_pr(?P<pr>\d+)_(?P<head>[0-9a-f]{12})[.]json")
UNREADABLE = "a head the clone does not hold"


def projects_by_repo(path: Path) -> Dict[str, Project]:
    """Each project of projects.json that names a github repository, by that repository's `owner__name`."""
    entries = json.loads(path.read_text(encoding="utf-8")).get("projects", {})
    out = {}
    for name, entry in entries.items():
        if isinstance(entry, dict) and entry.get("github") and entry.get("root"):
            try:
                out[entry["github"].replace("/", "__")] = load_project(name, path)
            except ProjectError:
                continue
    return out


def _held(proj: Project, commit: str) -> bool:
    try:
        proj.git("cat-file", "-e", f"{commit}^{{commit}}")
    except ProjectError:
        return False
    return True


def rows(records: Path, projects: Dict[str, Project]) -> List[dict]:
    """One row per earlier blocker a stored delta read's task answered `fixed`: the pull request, head, the file and quote
    of the blocker, `before` always a drop, and `after` `drop`, `hold` (with why) or `unreadable`."""
    out = []
    for path in sorted((records / "pr_reviews").iterdir()):
        name = NAME.fullmatch(path.name)
        if not name:
            continue
        record = json.loads(path.read_text(encoding="utf-8"))
        if record.get("read") != "delta" or not record.get("task_id") or not record.get("earlier_findings"):
            continue
        try:
            task = json.loads((records / "tasks" / f"{record['task_id']}.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if task.get("state") != "done":
            continue
        fixed = ((task.get("result") or {}).get("earlier") or {}).get("fixed") or []
        proj = projects.get(name["repo"])
        for answer in fixed:
            finding = record["earlier_findings"][answer["earlier"]]
            if finding["severity"] != "blocker":
                continue
            row = {"repo": name["repo"], "pr": int(name["pr"]), "head": record["head"][:12], "file": finding["file"],
                   "quote": finding["quote"][:80], "before": "drop"}
            if proj is None or not (_held(proj, record["head"]) and _held(proj, record["delta_from"])):
                row.update(after="unreadable", why=UNREADABLE)
            elif gap := pr_rules.fix_gap(proj, record, finding, answer):
                row.update(after="hold", why=gap)
            else:
                row.update(after="drop", why="")
            out.append(row)
    return out


def summary(found: List[dict]) -> dict:
    after = Counter(r["after"] for r in found)
    readable = len(found) - after["unreadable"]
    return {"drops_before": len(found), "unreadable": after["unreadable"], "replayed": readable,
            "still_dropped": after["drop"], "now_held": after["hold"],
            "held_share": round(after["hold"] / readable, 3) if readable else None,
            "held_by_why": dict(Counter(r["why"] for r in found if r["after"] == "hold")),
            "prs_with_a_hold": len({(r["repo"], r["pr"]) for r in found if r["after"] == "hold"})}


def main(argv: Optional[List[str]] = None) -> int:
    """`--records DIR` (default: the board's), `--projects FILE` (default: the board's), `--out FILE` for the rows as JSON."""
    given = dict(zip((argv or sys.argv[1:])[::2], (argv or sys.argv[1:])[1::2]))
    unknown = set(given) - {"--records", "--projects", "--out"}
    if unknown:
        print(main.__doc__)
        return 2
    records = Path(given["--records"]) if "--records" in given else records_dir()
    projects = Path(given["--projects"]) if "--projects" in given else projects_path()
    found = rows(records, projects_by_repo(projects))
    result = {"summary": summary(found), "rows": found}
    if "--out" in given:
        Path(given["--out"]).write_text(json.dumps(result, indent=1) + "\n", encoding="utf-8")
    print(json.dumps(result["summary"], indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
