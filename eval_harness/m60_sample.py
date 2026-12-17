"""M-60's sample, matching, escape links, cost estimate and scores, from stored records, board tasks, the pool ledger and git; no model, no network."""

import hashlib
import json
from typing import Dict, Iterable, List, Optional, Set

from tasks import pr_escapes, pr_scorecard
from tasks.board import Board
from tasks.pr_rules import pr_records
from tasks.projects import Project

CLASSES = ("standard", "labeled")
READS = ("full", "delta")
CUTOFF = "2026-12-16T23:59:59Z"
CONTROLS = 10
LIGHT_TO_STRONG = 0.57
MIN_VALID = 20
MIN_RECOVERY_PERCENT = 90


def sha1(head: str) -> str:
    return hashlib.sha1(head.encode("ascii")).hexdigest()


def heads(board: Board, project: str, repo: str, cutoff: str = CUTOFF) -> List[dict]:
    """Every head in the classes whose record has a posted review and a full or delta read, created at or before the cutoff,
    with its valid blockers: stored, not refuted by hand, credited to the read that first listed them."""
    pairs = pr_records(board, repo)
    records = [rec for _, rec in pairs]
    names = {rec.get("task_id"): path.name for path, rec in pairs}
    rows, _ = pr_scorecard.walked(records, pr_scorecard.board_tasks(board, project))
    valid: Dict[str, List[dict]] = {}
    for item in rows:
        if item["severity"] == "blocker" and item["state"] != "refuted_by_hand":
            valid.setdefault(item["found_by"], []).append({"file": item["file"], "quote": item["quote"]})
    out = []
    for rec in records:
        review, cls = rec.get("review"), (rec.get("route") or {}).get("class")
        if (isinstance(review, dict) and review.get("event") and rec.get("read") in READS
                and cls in CLASSES and (rec.get("created_utc") or "~") <= cutoff):
            out.append({"class": cls, "pr": rec["pr"], "head": rec["head"], "task_id": rec["task_id"],
                        "read": rec["read"], "record": names[rec["task_id"]],
                        "valid": valid.get(rec["task_id"], [])})
    return out


def select(found: List[dict], controls: int = CONTROLS) -> List[dict]:
    """Per class, every head with a valid blocker, then the first controls heads with none by the SHA-1 of the head's text."""
    out = []
    for cls in CLASSES:
        mine = [h for h in found if h["class"] == cls]
        out += [{**h, "control": False} for h in sorted((h for h in mine if h["valid"]),
                                                        key=lambda h: (h["pr"], h["head"]))]
        none = sorted((h for h in mine if not h["valid"]), key=lambda h: sha1(h["head"]))
        out += [{**h, "control": True} for h in none[:controls]]
    return out


def same_quote(a: str, b: str) -> bool:
    a, b = a.strip(), b.strip()
    return bool(a and b) and (a in b or b in a)


def matches(original: dict, replayed: dict) -> bool:
    """Same file, and one quote contains the other."""
    return original["file"] == replayed["file"] and same_quote(original["quote"], replayed["quote"])


def escape_paths(proj: Project, ref: str, prs: Iterable[int]) -> Dict[int, Set[str]]:
    """Each pull request's paths that a later fix on the ref blames to it."""
    found = pr_escapes.candidate_paths(proj, ref, set(prs))
    return {pr: set().union(*fixes.values()) for pr, fixes in found.items()}


def outcome(board: Board, task_id: Optional[str]) -> dict:
    """A replay task's state and its blockers' files and quotes; a task never posted is absent."""
    try:
        task = json.loads((board.dir / f"{task_id}.json").read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        return {"state": "absent", "blockers": []}
    blockers = (task.get("result") or {}).get("blockers") or []
    return {"state": task["state"], "blockers": [{"file": b["file"], "quote": b["quote"]} for b in blockers]}


def costs(ledger: List[dict], tasks: Iterable[str]) -> Dict[str, float]:
    """Each task's dollars summed over every ledger row it has, failed reads included."""
    want = set(tasks)
    out: Dict[str, float] = {}
    for row in ledger:
        if row.get("task_id") in want:
            out[row["task_id"]] = round(out.get(row["task_id"], 0.0) + row["cost_usd"], 6)
    return out


def score_class(cls: str, rows: List[dict], outcomes: Dict[str, dict], spent: Dict[str, float],
                escapes: Dict[int, Set[str]]) -> dict:
    """One class and reader: the valid blockers the replay's blockers match, the escape-linked ones missed, the replay's
    unmatched blockers for a hand label, its cost, and the ship rule's answer (it labels nothing)."""
    valid = recovered = linked = linked_missed = done = 0
    extra: List[dict] = []
    for row in rows:
        got = outcomes.get(row.get("replay_task")) or {"state": "absent", "blockers": []}
        done += got["state"] == "done"
        for o in row["valid"]:
            hit = any(matches(o, r) for r in got["blockers"])
            link = o["file"] in escapes.get(row["pr"], ())
            valid, recovered = valid + 1, recovered + hit
            linked, linked_missed = linked + link, linked_missed + (link and not hit)
        extra += [{"pr": row["pr"], "head": row["head"], "control": row["control"], **r}
                  for r in got["blockers"] if not any(matches(o, r) for o in row["valid"])]
    usd = round(sum(spent.get(row.get("replay_task"), 0.0) for row in rows), 4)
    allowed = valid >= MIN_VALID and recovered * 100 >= valid * MIN_RECOVERY_PERCENT and linked_missed == 0
    return {"class": cls, "heads": len(rows), "controls": sum(r["control"] for r in rows),
            "reads_done": done, "valid_blockers": valid, "recovered": recovered,
            "recovery": round(recovered / valid, 4) if valid else None,
            "escape_linked": linked, "escape_linked_missed": linked_missed,
            "unmatched_replay_blockers": extra, "cost_usd": usd, "allowed": allowed}


def score(rows: List[dict], outcomes: Dict[str, dict], spent: Dict[str, float],
          escapes: Dict[int, Set[str]]) -> List[dict]:
    return [score_class(cls, [r for r in rows if r["class"] == cls], outcomes, spent, escapes)
            for cls in CLASSES]


def recorded(ledger: List[dict], task_id: str) -> Optional[dict]:
    """A read's ledger spend and the model of its done row; None with no row."""
    mine = [r for r in ledger if r.get("task_id") == task_id]
    if not mine:
        return None
    done = next((r for r in mine if r.get("outcome") == "done"), mine[-1])
    return {"usd": sum(r["cost_usd"] for r in mine), "model": done.get("model")}


def estimate(rows: List[dict], ledger: List[dict], strong: str, light: str) -> List[dict]:
    """Per head, the light model's expected dollars: its original read's ledger cost scaled by the light to strong ratio
    when the strong model read it, as is when the light model did; a head with no such row takes its class's mean."""
    own: Dict[str, Optional[float]] = {}
    for row in rows:
        seen = recorded(ledger, row["task_id"])
        scale = {strong: LIGHT_TO_STRONG, light: 1.0}.get((seen or {}).get("model"))
        own[row["head"]] = round(seen["usd"] * scale, 4) if seen and scale is not None else None
    out = []
    for cls in CLASSES:
        mine = [r for r in rows if r["class"] == cls]
        known = [own[r["head"]] for r in mine if own[r["head"]] is not None]
        mean = round(sum(known) / len(known), 4) if known else 0.0
        out += [{"class": cls, "head": r["head"], "pr": r["pr"], "control": r["control"],
                 "usd": own[r["head"]] if own[r["head"]] is not None else mean,
                 "from": "ledger" if own[r["head"]] is not None else "class mean"} for r in mine]
    return out
