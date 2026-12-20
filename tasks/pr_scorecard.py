"""A pull request review scorecard computed from the stored records: posted reviews, items and how they ended, cost, wait times and lapsed reads (ADR-0068); files and local git, one fetch of the main ref, no model."""

import json
import re
from datetime import date, datetime, time, timezone
from pathlib import Path
from statistics import median
from typing import Dict, List, Optional, Tuple

from tasks import pool_budget, pr_escapes
from tasks.board import Board, TaskError
from tasks.cost_view import STAMP, first_claim
from tasks.pr_review import pr_records
from tasks.projects import STDIO, ProjectError, load_project

MAIN_REF = "origin/main"
POOL, LUMO, TRIBUNAL, OTHER = "pool", "lumo (stdio)", "tribunal", "other"
READERS = (POOL, LUMO, TRIBUNAL, OTHER)
TRIBUNAL_PREFIX = "tribunal-"
CALLER = re.compile(r"(shadow-)?pr-(\d+)")
EVENTS = ("APPROVE", "REQUEST_CHANGES", "COMMENT")
LIVE_ROUTES = (pool_budget.ROUTE, pool_budget.MERGE_ROUTE)
KNOWN_ROUTES = (pool_budget.REPLAY_ROUTE, *LIVE_ROUTES)
ENDINGS = ("refuted_by_hand", "dropped_at_later_head", "still_open")
NOT_DERIVABLE = {
    "bugs_escaped_review": "later fix commits are listed as candidates; an escape needs a hand "
                           "label (--escape-labels)",
    "confirmed_by_hand": "a confirmation lives only in the posted body's Checked lines, and a "
                         "hand check's blockers are free text without file and quote",
    "push_and_open_times": "GitHub's push and open times are not stored; the clock starts when "
                           "the board first held the head",
    "lumo_and_tribunal_cost": "reads by stdio clients and the tribunal are not in the pool ledger",
}


def utc(stamp: str) -> datetime:
    return datetime.strptime(stamp, STAMP).replace(tzinfo=timezone.utc)


def _spread(minutes: List[float]) -> dict:
    ordered = sorted(minutes)
    n = len(ordered)
    return {"n": n, "median_minutes": round(median(ordered), 1) if n else None,
            "p90_minutes": round(ordered[min(n - 1, int(n * 0.9))], 1) if n else None}


def reader(worker: Optional[str], pool_prefix: Optional[str]) -> str:
    """Which kind of reader a worker name is."""
    worker = worker or ""
    if worker.startswith(TRIBUNAL_PREFIX):
        return TRIBUNAL
    if worker == STDIO or worker.startswith(STDIO + "-"):
        return LUMO
    return POOL if pool_prefix and worker.startswith(pool_prefix) else OTHER


def board_tasks(board: Board, project: str) -> List[dict]:
    out = []
    for path in sorted(board.dir.glob("task_*.json")):
        try:
            task = json.loads(path.read_text(encoding="utf-8"))
            task["created_utc"], task["state"]
        except (OSError, ValueError, KeyError, TypeError):
            raise TaskError(f"{path.name} is not a task record") from None
        if task.get("project") == project and CALLER.fullmatch(task.get("caller") or ""):
            out.append(task)
    return out


def _findings(task: dict) -> Dict[int, dict]:
    result = task.get("result") or {}
    rows = [*(result.get("blockers") or []), *(result.get("concerns") or []),
            *(result.get("unverified") or [])]
    return {r["finding"]: r for r in rows if "finding" in r}


def _reviews(record: dict) -> List[dict]:
    return [r for r in [record.get("review"), *(record.get("earlier") or [])]
            if isinstance(r, dict) and r.get("event")]


def posted(records: List[dict]) -> List[dict]:
    """Each posted review once, by GitHub's review id, with its pull request and head."""
    seen: Dict[object, dict] = {}
    for rec in records:
        for rv in _reviews(rec):
            seen.setdefault(rv.get("id") or (rec["pr"], rec["head"], rv["posted_utc"]),
                            {"event": rv["event"], "posted_utc": rv["posted_utc"],
                             "pr": rec["pr"], "head": rec["head"]})
    return list(seen.values())


def _key(item: dict) -> tuple:
    return item["file"], item["quote"]


def _walk(recs: List[dict], findings: Dict[str, Dict[int, dict]], found: dict) -> int:
    """Walks one pull request's posted records oldest first, as the open-items
    check does, filling found[(file, quote)] with severity, first time and
    state; returns the refuted rows whose item no record kept."""
    unmatched = 0
    for rec in recs:
        at = rec["review"]["posted_utc"]
        standing = {_key(f): f for f in rec.get("standing") or []}
        handed = {_key(f) for f in rec.get("earlier_findings") or []}
        if "standing" in rec and rec.get("read") != "delta":
            handed = {k for k, v in found.items() if v["state"] == "still_open"}
        for k in handed - set(standing):
            if k in found and found[k]["state"] == "still_open":
                found[k].update(state="dropped_at_later_head", task_id=rec["task_id"])
        refuted = {}
        for rv in _reviews(rec):
            for row in rv.get("refuted") or []:
                item = row.get("item") or findings.get(rec["task_id"], {}).get(row.get("finding"))
                if item:
                    refuted[_key(item)] = item
                else:
                    unmatched += 1
        for k, item in refuted.items():
            found.setdefault(k, {"severity": item["severity"], "first_utc": at,
                                "found_by": rec["task_id"]}).update(
                state="refuted_by_hand", task_id=rec["task_id"])
        for k, item in standing.items():
            found.setdefault(k, {"first_utc": at, "found_by": rec["task_id"]}).update(
                severity=item["severity"], state="still_open", task_id=rec["task_id"])
    return unmatched


def walked(records: List[dict], tasks: List[dict]) -> Tuple[List[dict], int]:
    """Every blocker and concern on posted reviews, one dict each with its pull
    request, file, severity, first time, state and the record that set the
    state, and the refuted rows whose item no record kept."""
    findings = {t["task_id"]: _findings(t) for t in tasks}
    by_pr: Dict[int, List[dict]] = {}
    for rec in records:
        if (rec.get("review") or {}).get("event"):
            by_pr.setdefault(rec["pr"], []).append(rec)
    out: List[dict] = []
    unmatched = 0
    for pr, recs in by_pr.items():
        recs.sort(key=lambda r: (r["review"]["posted_utc"], r.get("round", 0)))
        found: dict = {}
        unmatched += _walk(recs, findings, found)
        out += [{"pr": pr, "file": k[0], "quote": k[1], **v} for k, v in found.items()]
    return out, unmatched


def items(records: List[dict], tasks: List[dict], since: Optional[datetime]) -> dict:
    """Blockers and concerns on posted reviews since a time, by how each ended."""
    rows, unmatched = walked(records, tasks)
    out = {s: {"stored": 0, **{e: 0 for e in ENDINGS}} for s in ("blocker", "concern")}
    for item in rows:
        if item["severity"] in out and (since is None or utc(item["first_utc"]) >= since):
            out[item["severity"]]["stored"] += 1
            out[item["severity"]][item["state"]] += 1
    out["refuted_rows_without_an_item"] = unmatched
    return out


def _minutes(start: dict, ends: dict, keys: list) -> List[float]:
    return [(ends[k] - start[k]).total_seconds() / 60 for k in keys if k in ends]


def _heads(tasks: List[dict], reviews: List[dict], since: Optional[datetime]) -> dict:
    """Minutes from the board first holding a head to its first claim and
    its first posted review."""
    start: Dict[tuple, datetime] = {}
    claim: Dict[tuple, datetime] = {}
    for t in tasks:
        m = CALLER.fullmatch(t["caller"])
        if m.group(1):
            continue
        key = (int(m.group(2)), t["commit"])
        made = utc(t["created_utc"])
        start[key] = min(start.get(key, made), made)
        c = first_claim(t) if t.get("claim") or t.get("claims") or t.get("superseded_claims") \
            else None
        if c:
            claim[key] = min(claim.get(key, utc(c["claimed_utc"])), utc(c["claimed_utc"]))
    review: Dict[tuple, datetime] = {}
    for r in reviews:
        key = (r["pr"], r["head"])
        review[key] = min(review.get(key, utc(r["posted_utc"])), utc(r["posted_utc"]))
    keys = [k for k, s in start.items() if since is None or s >= since]
    return {"heads": len(keys), "heads_never_claimed": sum(k not in claim for k in keys),
            "heads_without_a_posted_review": sum(k not in review for k in keys),
            "to_first_claim": _spread(_minutes(start, claim, keys)),
            "to_first_posted_review": _spread(_minutes(start, review, keys))}


def _lapsed(tasks: List[dict], since: Optional[datetime]) -> dict:
    states: Dict[str, int] = {}
    moved = 0
    for t in tasks:
        if since is not None and utc(t["created_utc"]) < since:
            continue
        states[t["state"]] = states.get(t["state"], 0) + 1
        why = (t.get("withdrawn") or {}).get("reason") or ""
        moved += t["state"] == "withdrawn" and "moved on" in why
    return {"task_states": dict(sorted(states.items())), "withdrawn_because_the_pr_moved_on": moved}


def _split(rows: List[dict]) -> Dict[str, dict]:
    by_route: Dict[str, List[float]] = {}
    for r in rows:
        by_route.setdefault(str(r["route"]), []).append(r["cost_usd"])
    return {n: {"reads": len(v), "usd": round(sum(v), 2)} for n, v in sorted(by_route.items())}


def _routed(rows: List[dict]) -> dict:
    by_route = _split(rows)
    return {"reads": len(rows), "spent_usd": round(sum(r["cost_usd"] for r in rows), 2),
            "by_route": by_route,
            "unknown_routes": [n for n in by_route if n not in KNOWN_ROUTES]}


def _cost(rows: List[dict], day: Optional[str]) -> dict:
    rows = [r for r in rows if day is None or r["day"] >= day]
    apart = _routed([r for r in rows if r.get("route") and r["route"] not in LIVE_ROUTES])
    rows = [r for r in rows if not r.get("route") or r["route"] in LIVE_ROUTES]
    live_routes = _split([r for r in rows if r.get("route")])
    per_pr: Dict[int, float] = {}
    models: Dict[str, List[float]] = {}
    for r in rows:
        if isinstance(r.get("pr"), int):
            per_pr[r["pr"]] = per_pr.get(r["pr"], 0.0) + r["cost_usd"]
        models.setdefault(r.get("model") or "unknown", []).append(r["cost_usd"])
    total = sum(r["cost_usd"] for r in rows)
    costs = sorted(per_pr.values())
    return {"pool_reads": len(rows), "not_done": sum(r.get("outcome") != "done" for r in rows),
            "spent_usd": round(total, 2),
            "usd_per_read": round(total / len(rows), 2) if rows else None,
            "prs_with_cost": len(per_pr),
            "usd_per_pr_mean": round(sum(costs) / len(costs), 2) if costs else None,
            "usd_per_pr_median": round(median(costs), 2) if costs else None,
            "live_routes": live_routes, "routed": apart,
            "by_model": {m: {"reads": len(v), "usd": round(sum(v), 2),
                             "usd_per_read": round(sum(v) / len(v), 2)}
                         for m, v in sorted(models.items())}}


def _hand_checks(board: Board, repo: str) -> dict:
    folder = board.dir.parent / "pr_reviews"
    pattern = f"{repo.replace('/', '__')}_pr*_*.hand_check.json"
    files = sorted(folder.glob(pattern)) if folder.is_dir() else []
    rows = [json.loads(p.read_text(encoding="utf-8")) for p in files]
    return {"records": len(rows), "blockers_listed": sum(len(r.get("blockers") or []) for r in rows)}


def _skipped(board: Board, project: str, since: Optional[datetime]) -> int:
    path = board.dir.parent / "pr_skipped.jsonl"
    if not path.is_file():
        return 0
    rows = [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines() if x.strip()]
    return sum(r.get("project") == project and (since is None or utc(r["seen_utc"]) >= since)
               for r in rows)


def pool_approved(tasks: List[dict], records: List[dict], prefix: Optional[str],
                  since: Optional[datetime]) -> Dict[int, str]:
    """Pull requests whose last posted review is an approval from a pool read,
    since a time, with that review's time."""
    pool = {t["task_id"] for t in tasks
            if reader((t.get("claim") or {}).get("worker"), prefix) == POOL}
    return {pr: at for pr, at in pr_escapes.approved_by_pool(records, pool).items()
            if since is None or utc(at) >= since}


def _escapes(board: Board, project: str, records: List[dict], tasks: List[dict],
             prefix: Optional[str], since: Optional[datetime], ref: str,
             labels: Optional[Path]) -> dict:
    approved = pool_approved(tasks, records, prefix, since)
    try:
        proj = load_project(project, board.projects_file)
        marks = pr_escapes.read_labels(labels) if labels else None
        stale = pr_escapes.refresh(proj, ref)
        found = pr_escapes.candidates(proj, ref, approved)
    except ProjectError as exc:
        return {"ref": ref, "error": str(exc)}
    return {"ref": ref, "not_fetched": stale, "approved_by_pool": len(approved),
            **pr_escapes.summarize(found, marks)}


def inputs(board: Board, project: str) -> Tuple[str, Optional[str], List[dict], List[dict]]:
    """The project's github repository, pool worker prefix, board tasks and stored review records."""
    try:
        repo = load_project(project, board.projects_file).github
    except ProjectError as exc:
        raise TaskError(str(exc)) from None
    if not repo:
        raise TaskError(f"project {project!r} names no github repository in projects.json")
    try:
        prefix = pool_budget.pool_spec(board, project).prefix
    except ProjectError:
        prefix = None
    return repo, prefix, board_tasks(board, project), [rec for _, rec in pr_records(board, repo)]


def scorecard(board: Board, project: str, since: Optional[date] = None, ref: str = MAIN_REF,
              labels: Optional[Path] = None) -> dict:
    """Every figure of the scorecard for the project's pull requests since a local date."""
    repo, prefix, tasks, records = inputs(board, project)
    start = datetime.combine(since, time.min).astimezone(timezone.utc) if since else None
    reviews = [r for r in posted(records) if start is None or utc(r["posted_utc"]) >= start]
    live = [t for t in tasks if start is None or utc(t["created_utc"]) >= start]
    done = [t for t in live if t["state"] == "done" and not CALLER.fullmatch(t["caller"]).group(1)]
    shadow = [t for t in live if t["state"] == "done" and CALLER.fullmatch(t["caller"]).group(1)]
    by_reader = {k: 0 for k in READERS}
    for t in done + shadow:
        by_reader[reader((t.get("claim") or {}).get("worker"), prefix)] += 1
    ledger = pool_budget.ledger_path(board, project)
    escapes = _escapes(board, project, records, tasks, prefix, start, ref, labels)
    return {
        "project": project, "repo": repo, "since": since.isoformat() if since else None,
        "prs_read": len({int(CALLER.fullmatch(t["caller"]).group(2)) for t in live
                         if not CALLER.fullmatch(t["caller"]).group(1)}),
        "reads_done": len(done) + len(shadow), "reads_done_by_reader": by_reader,
        "posted_reviews": {"total": len(reviews),
                           **{e: sum(r["event"] == e for r in reviews) for e in EVENTS}},
        "items": items(records, tasks, start),
        "cost": _cost(pool_budget.entries(ledger), since.isoformat() if since else None),
        "wait": _heads(tasks, posted(records), start),
        "lapsed": {**_lapsed(tasks, start), "heads_replaced_before_a_read": _skipped(board, project, start)},
        "hand_checks": _hand_checks(board, repo),
        "escape_candidates": escapes,
        "not_derivable": {k: v for k, v in NOT_DERIVABLE.items()
                          if k != "bugs_escaped_review" or not escapes.get("labels")},
        "sources": {"records": str(board.dir.parent / "pr_reviews"), "board": str(board.dir),
                    "pool_ledger": str(ledger)}}


def show(card: dict) -> List[str]:
    """The scorecard as one screen of lines, each count with its source."""
    p, c, w, i = card["posted_reviews"], card["cost"], card["wait"], card["items"]
    since = f" since {card['since']}" if card["since"] else ""
    rd = card["reads_done_by_reader"]
    lines = [f"{card['project']} ({card['repo']}) pull request scorecard{since}",
             f"PRs read {card['prs_read']}, reads done {card['reads_done']} "
             + ", ".join(f"{k} {rd[k]}" for k in READERS) + "  [board]",
             f"posted reviews {p['total']}: " + ", ".join(f"{e} {p[e]}" for e in EVENTS)
             + "  [records]"]
    for sev in ("blocker", "concern"):
        r = i[sev]
        lines.append(f"{sev}s stored {r['stored']}: refuted by hand {r['refuted_by_hand']}, "
                     f"dropped at a later head (fixed or not re-found) {r['dropped_at_later_head']}, "
                     f"still open at the PR's last review {r['still_open']}  [records]")
    lines.append(f"refuted rows with no item to count {i['refuted_rows_without_an_item']}; "
                 f"hand checks {card['hand_checks']['records']} "
                 f"({card['hand_checks']['blockers_listed']} blockers listed)  [records]")
    lines.append(f"pool cost ${c['spent_usd']:.2f} over {c['pool_reads']} reads "
                 f"({c['not_done']} not done), ${c['usd_per_read'] or 0:.2f} per read, "
                 f"${c['usd_per_pr_mean'] or 0:.2f} mean and ${c['usd_per_pr_median'] or 0:.2f} "
                 f"median per PR over {c['prs_with_cost']} PRs  [pool ledger]")
    lines += [f"  {m}: {v['reads']} reads, ${v['usd']:.2f}, ${v['usd_per_read']:.2f} each"
              for m, v in c["by_model"].items()]
    lines += _routed_lines(c["live_routes"], c["routed"])
    for label, key in (("to first claim", "to_first_claim"),
                       ("to first posted review", "to_first_posted_review")):
        s = w[key]
        lines.append(f"{label}: median {s['median_minutes']} min, p90 {s['p90_minutes']} min "
                     f"over {s['n']} of {w['heads']} heads  [board, records]")
    la = card["lapsed"]
    lines.append(f"heads never claimed {w['heads_never_claimed']}, without a posted review "
                 f"{w['heads_without_a_posted_review']}, replaced before a read "
                 f"{la['heads_replaced_before_a_read']}  [board, pr_skipped]")
    lines.append("tasks " + ", ".join(f"{k} {v}" for k, v in la["task_states"].items())
                 + f"; withdrawn as the PR moved on {la['withdrawn_because_the_pr_moved_on']}  [board]")
    lines += _escape_lines(card["escape_candidates"])
    lines += [f"not derivable, {k.replace('_', ' ')}: {why}" for k, why in card["not_derivable"].items()]
    return lines


def _routed_lines(live_routes: dict, routed: dict) -> List[str]:
    lines = []
    if live_routes:
        lines.append("  of which by route: " + ", ".join(
            f"{n} {v['reads']} (${v['usd']:.2f})" for n, v in live_routes.items()))
    if routed["reads"]:
        parts = ", ".join(f"{n} {v['reads']} (${v['usd']:.2f})" for n, v in routed["by_route"].items())
        lines.append(f"replay and unclassified reads, not in the live figures above: "
                     f"{routed['reads']} reads, ${routed['spent_usd']:.2f}: {parts}  [pool ledger]")
    if routed["unknown_routes"]:
        lines.append("routes this scorecard does not know: " + ", ".join(routed["unknown_routes"]))
    return lines


def _escape_lines(esc: dict) -> List[str]:
    if "error" in esc:
        return [f"escape candidates not computed on {esc['ref']}: {esc['error']}"]
    lines = [f"escape candidates on {esc['ref']}: {esc['candidate_fixes']} later fix commits blame to "
             f"{esc['prs_with_candidates']} of {esc['prs_checked']} merged PRs the pool approved "
             f"({esc['approved_by_pool']} approved); candidates, not escapes  [git, records]"]
    if esc.get("not_fetched"):
        lines.append(f"{esc['ref']} not refreshed, the window may be stale: {esc['not_fetched']}")
    lab = esc["labels"]
    if lab:
        lines.append(f"hand-labeled escapes {lab['escaped_pairs']} PR-fix pairs in {lab['prs_with_an_escape']} "
                     f"PRs, not escapes {lab['not_escaped_pairs']}, unlabeled {lab['unlabeled_pairs']}  [labels]")
    return lines


def parse_since(text: Optional[str]) -> Optional[date]:
    try:
        return date.fromisoformat(text) if text else None
    except ValueError:
        raise TaskError("--since takes a local date, YYYY-MM-DD") from None


def run(board: Board, project: str, since_text: Optional[str], as_json: bool,
        ref: str = MAIN_REF, labels: Optional[str] = None) -> str:
    card = scorecard(board, project, parse_since(since_text), ref, Path(labels) if labels else None)
    return json.dumps(card, indent=2, ensure_ascii=False) if as_json else "\n".join(show(card))
