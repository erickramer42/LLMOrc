"""The Fifty-Fourth Measurement's blind items: each unique blocker of the pull request records and their shadow copies with its code at the head, and the id-to-blocker map kept apart; no model."""

import argparse
import hashlib
import json
import re
from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple

from llmorch import hosted_check
from tasks import pr_hosted, pr_rules
from tasks.board import records_dir

ARM_A, ARM_B = "A", "B"
FINAL = (*hosted_check.ANSWERS, hosted_check.UNVERIFIED)
LIMIT = 80
ITEM_KEYS = ("id", "claim", "file", "quote", "code_id")
CODE_KEYS = ("diff", "pack", "file_at_head")
SALT = "m54-blind-1"
TEXT = re.compile(r"claim: (?P<claim>.*); file: (?P<file>[^;]*); quote: (?P<quote>.*)", re.S)

Show = Callable[[str, str], str]


def blind(*parts: str) -> str:
    """A short id that carries no order, record or arm."""
    return hashlib.sha256("\0".join((SALT, *parts)).encode("utf-8")).hexdigest()[:10]


def parse_text(text: str) -> Optional[dict]:
    """The claim, file and quote of a hosted row's blocker text, else None."""
    m = TEXT.fullmatch(text)
    return None if m is None else {k: m.group(k) for k in ("claim", "file", "quote")}


def same(b: dict) -> Tuple[str, str, str]:
    return (hosted_check.squash(b["claim"]), b["file"], hosted_check.squash(b["quote"]))


def load_records(folder: Path, since: str = "") -> List[dict]:
    """The records holding a hosted row, oldest first."""
    out = []
    for path in sorted(folder.glob("*.json")):
        record = json.loads(path.read_text(encoding="utf-8"))
        if (record.get("hosted") or {}).get("items") and record["created_utc"] >= since:
            out.append(record)
    return sorted(out, key=lambda r: (r["created_utc"], r["head"]))


def task_of(tasks: Path, task_id: Optional[str]) -> Optional[dict]:
    path = tasks / f"{task_id}.json" if task_id else None
    return json.loads(path.read_text(encoding="utf-8")) if path and path.is_file() else None


def source_id(record: dict, finding: int) -> Optional[str]:
    """The task that raised a finding of the record's view."""
    ids = {0: record.get("task_id"), 1: record.get("pair_task"),
           2: (record.get("full_read") or {}).get("task_id")}
    return ids.get(finding // pr_rules.SIDE_B)


def arm_a(records: List[dict], limit: int = LIMIT) -> Tuple[List[dict], dict, set]:
    """Each blocker with a final hosted row, once at its first head, the first limit of them;
    the counts of what was left out and the heads reached. A standing row, made for the release
    of a blocker from an earlier head (ADR-0167), is no hosted check of a new blocker and is left out."""
    seen, out, heads = set(), [], set()
    left = {"not_final": 0, "repeats": 0, "unparsed": 0, "standing": 0}
    for record in records:
        for row in sorted(record["hosted"]["items"], key=lambda r: r["finding"]):
            if row.get("standing"):
                left["standing"] += 1
                continue
            if row["verdict"] not in FINAL:
                left["not_final"] += 1
                continue
            parts = parse_text(row["blocker"])
            if parts is None:
                left["unparsed"] += 1
                continue
            if (record["pr"], same(parts)) in seen:
                left["repeats"] += 1
                continue
            if len(out) >= limit:
                return out, left, heads
            seen.add((record["pr"], same(parts)))
            heads.add((record["pr"], record["head"]))
            out.append({**parts, "pr": record["pr"], "head": record["head"],
                        "task_id": source_id(record, row["finding"]),
                        "arm": ARM_A, "route": record["route"].get("reader"),
                        "key": f"pr{record['pr']}_{record['head'][:12]}#{row['finding']}"})
    return out, left, heads


def arm_b(records: List[dict], tasks: Path) -> Tuple[List[dict], dict]:
    """The blockers of the shadow copies of the heads in records, once each at its first head."""
    seen, out = set(), []
    left = {"no_result": 0, "repeats": 0}
    for record in records:
        for copy in record.get("shadow_copies") or []:
            task = task_of(tasks, copy.get("task_id"))
            result = (task or {}).get("result") if task and task.get("state") == "done" else None
            if not result:
                left["no_result"] += 1
                continue
            for b in sorted(result.get("blockers") or [], key=lambda b: b["finding"]):
                if (record["pr"], copy["pattern"], same(b)) in seen:
                    left["repeats"] += 1
                    continue
                seen.add((record["pr"], copy["pattern"], same(b)))
                out.append({**{k: b[k] for k in ("claim", "file", "quote")}, "pr": record["pr"],
                            "head": record["head"], "task_id": task["task_id"], "arm": ARM_B,
                            "route": copy["pattern"], "key": f"{task['task_id']}#{b['finding']}"})
    return out, left


def code_at(tasks: Path, task: dict, file: str, show: Show) -> dict:
    """The task's diff, the files it reads at its commit as the pack the hosted check saw, and the
    blocker's own file when the pack lacks it."""
    diff = (tasks / task["diff"]["path"]).read_text(encoding="utf-8")
    parts, room, held = [], pr_hosted.PACK_CHARS, set()
    for path in task.get("files") or []:
        try:
            chunk = f"=== {path} ===\n{show(task['commit'], path)}\n"[:room]
        except (OSError, ValueError):
            continue
        parts.append(chunk)
        held.add(path)
        room -= len(chunk)
        if room <= 0:
            break
    own = ""
    if file not in held:
        try:
            own = show(task["commit"], file)[:pr_hosted.PACK_CHARS]
        except (OSError, ValueError):
            own = ""
    return {"diff": diff, "pack": "".join(parts), "file_at_head": own}


def build(found: List[dict], tasks: Path, show: Show) -> dict:
    """The blind items, their code, and the map; a blocker whose task or diff cannot be read is
    listed in unreadable and has no item."""
    items: Dict[str, dict] = {}
    code: Dict[str, dict] = {}
    mapping: Dict[str, dict] = {}
    unreadable = []
    for b in found:
        task = task_of(tasks, b["task_id"])
        try:
            made = code_at(tasks, task, b["file"], show) if task else None
        except (OSError, KeyError, ValueError):
            made = None
        if made is None:
            unreadable.append({"arm": b["arm"], "key": b["key"]})
            continue
        item_id = blind(str(b["pr"]), b["head"], *same(b))
        code_id = blind("code", b["head"], task["task_id"], b["file"])
        code.setdefault(code_id, made)
        items.setdefault(item_id, {"id": item_id, "claim": b["claim"], "file": b["file"],
                                   "quote": b["quote"], "code_id": code_id})
        entry = mapping.setdefault(item_id, {"pr": b["pr"], "head": b["head"], "occurrences": []})
        entry["occurrences"].append({k: b[k] for k in ("arm", "route", "key", "task_id")})
    order = sorted(items)
    return {"items": [items[i] for i in order], "code": code,
            "map": {i: mapping[i] for i in order}, "unreadable": unreadable}


def extract(records: List[dict], tasks: Path, show: Show, limit: int = LIMIT) -> dict:
    a, left_a, heads = arm_a(records, limit)
    kept = [r for r in records if (r["pr"], r["head"]) in heads]
    b, left_b = arm_b(kept, tasks)
    out = build(a + b, tasks, show)
    return {**out, "counts": {"arm_a": len(a), "arm_b": len(b), "items": len(out["items"]),
                              "left_out_a": left_a, "left_out_b": left_b}}


def project_show(name: str) -> Show:
    from tasks.projects import load_project
    return load_project(name).show


def main(argv=None) -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--records", type=Path, default=records_dir() / "pr_reviews")
    ap.add_argument("--tasks", type=Path, default=records_dir() / "tasks")
    ap.add_argument("--project", default="havne")
    ap.add_argument("--since", default="", help="first created_utc kept, e.g. 2026-12-14T00:00:00Z")
    ap.add_argument("--limit", type=int, default=LIMIT)
    ap.add_argument("--items-out", type=Path, required=True)
    ap.add_argument("--map-out", type=Path, required=True)
    args = ap.parse_args(argv)
    result = extract(load_records(args.records, args.since), args.tasks,
                     project_show(args.project), args.limit)
    blind_part = {"items": result["items"], "code": result["code"]}
    args.items_out.write_text(json.dumps(blind_part, indent=1, ensure_ascii=False), encoding="utf-8")
    args.map_out.write_text(json.dumps({"map": result["map"], "unreadable": result["unreadable"],
                                        "counts": result["counts"]}, indent=1, ensure_ascii=False),
                            encoding="utf-8")
    print(json.dumps(result["counts"]))


if __name__ == "__main__":
    main()
