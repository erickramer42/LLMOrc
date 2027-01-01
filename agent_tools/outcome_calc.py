"""The outcome report's figures from what outcome_read returned, no model: a part whose source could not be read holds the reason and no number, so it never shows as zero."""

import statistics
from collections import Counter, defaultdict
from typing import Callable, Dict, List, Optional, Tuple

from agent_tools import outcome_wait
from agent_tools.outcome_read import Unread, stamp
from tasks import dispatch_fix_arm

NOT_RECORDED = "not recorded"
TOP = 5
CAUSES = {"pre-read": "pre-read", "read-list": "read list", "hand-check": "hand check", "ready-check": "ready check"}
FIX = "fix"
NO_QUEUE = "no recorded queue wait"


def started_client(rec: dict) -> bool:
    return bool(rec.get("client_pid") or rec.get("cost"))


def percentile(values: List[float], share: float) -> float:
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, int(round(share * (len(ordered) - 1))))]


def spread(values: List[float]) -> dict:
    """n, median, mean and p90 of a list; only n for an empty one."""
    if not values:
        return {"n": 0}
    return {"n": len(values), "median": statistics.median(values), "mean": statistics.mean(values),
            "p90": percentile(values, 0.9)}


def unread(why: str) -> dict:
    return {"ok": False, "why": why}


def merged_rows(records: List[dict], prs: List[dict]) -> List[dict]:
    """One row per merged pull request of the window that a job record names: its number, merge time, start (the first
    record's), records and items; the items of a batch share a row."""
    by_number = {p["number"]: p for p in prs}
    by_item: Dict[str, List[dict]] = defaultdict(list)
    for rec in records:
        by_item[rec["item"]].append(rec)
    rows: Dict[int, dict] = {}
    for item, recs in by_item.items():
        recs.sort(key=lambda r: (r.get("started") or "", r["round"]))
        number = next((r["pr"] for r in reversed(recs) if r.get("pr")), None)
        if number not in by_number or not any(r["state"] == "merged" for r in recs):
            continue
        row = rows.setdefault(number, {"number": number, "pr": by_number[number], "items": {}})
        row["items"][item] = recs
    return [rows[k] for k in sorted(rows)]


def _starts(row: dict) -> Optional[float]:
    first = [stamp(r.get("started")) for recs in row["items"].values() for r in recs]
    first = [f for f in first if f]
    return min(first).timestamp() if first else None


def cause_spread(values: List[float]) -> dict:
    """`spread` of one cause's hours per pull request, with their total."""
    return {**spread(values), "total": sum(values)} if values else {"n": 0}


def time_part(rows: List[dict], times_of: Callable[[dict], Dict[str, float]],
              split: Optional[Callable[[dict, float, float, float], Tuple[Dict[str, float], List[str]]]] = None) -> dict:
    """Start to merge per merged pull request in hours, split into model (the client's API time), build (verify, test, check,
    commit and push calls, less the queue waits inside them), queue (the recorded waits for a slot, a test line or memory)
    and wait (the rest: CI, between rounds, hand check, the merge). A pull request whose stream log cannot be read has no
    model, build or wait, and one with a record with no recorded wait has no queue, build or wait; each counts under its
    reason in `unread`. `split(row, start, wait_h, ci_h)` gives each wait's hours by cause (outcome_wait) and the notes on
    what it could not read: `causes` holds each cause's median, p90 and total over the pull requests that have a wait, and
    `cause_notes` counts the notes."""
    totals, parts, why = [], {"model": [], "build": [], "queue": [], "wait": [], "ci": []}, Counter()
    by_cause: Dict[str, List[float]] = defaultdict(list)
    notes: Counter = Counter()
    for row in rows:
        began = _starts(row)
        if began is None:
            why["no start time"] += 1
            continue
        total = (row["pr"]["merged"].timestamp() - began) / 3600
        totals.append(total)
        recs = [r for recs in row["items"].values() for r in recs]
        waits = [r.get("wait_min") for r in recs]
        queue = sum(waits) / 60 if all(isinstance(w, (int, float)) for w in waits) else None
        if queue is None:
            why[NO_QUEUE] += 1
        else:
            parts["queue"].append(queue)
        try:
            seen = [times_of(r) for r in recs if started_client(r)]
        except Unread as exc:
            why[str(exc)] += 1
            continue
        model = sum(s["model"] for s in seen) / 3600
        build = sum(s["build"] for s in seen) / 3600
        parts["model"].append(model)
        parts["ci"].append(sum(s["ci"] for s in seen) / 3600)
        if queue is not None:
            parts["build"].append(max(build - queue, 0.0))
            wait = max(total - model - max(build - queue, 0.0) - queue, 0.0)
            parts["wait"].append(wait)
            if split is not None:
                got, said = split(row, began, wait, parts["ci"][-1])
                for name, hours in got.items():
                    by_cause[name].append(hours)
                notes.update(said)
    out = {"ok": True, "prs": len(rows), "items": sum(len(r["items"]) for r in rows), "total": spread(totals),
           "unread": dict(why)}
    out.update({name: spread(values) for name, values in parts.items()})
    if split is not None:
        out["causes"] = {name: cause_spread(by_cause.get(name, [])) for name in outcome_wait.SLUGS}
        out["cause_notes"] = dict(notes)
    return out


def item_cost(recs: List[dict]) -> dict:
    """One item's cost and tokens over its rounds; `missing` says why they are not whole (a round that started the client
    and has no recorded cost or tokens), else is empty."""
    missing = next((f"a round with no recorded {name}" for r in recs if started_client(r) for name in ("cost", "tokens")
                    if r.get(name) is None), "")
    return {"cost": sum(r.get("cost") or 0 for r in recs)
            + sum((r.get(key) or {}).get("cost") or 0 for r in recs for key in ("pre_read", "push_read")),
            "tokens": sum(r.get("tokens") or 0 for r in recs), "cache_read": sum(r.get("cache_read_tokens") or 0 for r in recs),
            "estimated": sum(1 for r in recs if r.get("cost_est")), "missing": missing}


def cost_part(rows: List[dict], sessions: object, merged_total: int) -> dict:
    """Cost and tokens per merged item for the jobs (the records' own cost and tokens; an item with a round that has none
    is left out and counted under its reason) and for the main checkout's sessions (their list-price cost and tokens over
    every merged pull request of the window, job or not)."""
    items = [item_cost(recs) for row in rows for recs in row["items"].values()]
    whole = [i for i in items if not i["missing"]]
    out = {"ok": True, "items": len(items), "cost": spread([i["cost"] for i in whole]),
           "tokens": spread([i["tokens"] for i in whole]), "cache_read": spread([i["cache_read"] for i in whole]),
           "estimated": sum(i["estimated"] for i in whole), "left_out": dict(Counter(i["missing"] for i in items if i["missing"]))}
    out["sessions"] = session_part(sessions, merged_total)
    return out


def session_part(sessions: object, merged_total: int) -> dict:
    if isinstance(sessions, Unread):
        return unread(str(sessions))
    if not merged_total:
        return unread("no merged pull request in the window to divide by")
    tokens = sum(sessions["buckets"].values())
    out = {"ok": True, "sessions": sessions["sessions"], "calls": sessions["calls"], "pr_count": merged_total,
           "tokens": tokens, "tokens_per_pr": tokens / merged_total,
           "cache_read_per_pr": sessions["buckets"].get("cache_read", 0) / merged_total, "unpriced": sessions["unpriced"]}
    out["cost"] = None if sessions["unpriced"] else sessions["cost"]
    out["cost_per_pr"] = None if out["cost"] is None else out["cost"] / merged_total
    out["why"] = sessions["why"] or (f"no cost: {sum(sessions['unpriced'].values())} calls are of a model with no price"
                                     if sessions["unpriced"] else "")
    return out


def cause_of(rec: dict) -> str:
    """What started a fix round: the cause its record names (`start_cause`, dispatch_cause); for a record from before that, its
    starter when it was not a person's note, else red CI, a conflict, a person's note, or the recorded problem's first word."""
    if rec.get("start_cause"):
        return str(rec["start_cause"])
    by = rec.get("started_by")
    if by:
        return CAUSES.get(by, str(by))
    due = str(rec.get("due") or "").strip()
    if due.startswith("red"):
        return "red CI"
    if due.startswith("conflict"):
        return "conflict"
    if rec.get("owner_note"):
        return "note"
    return due.split(":")[0].split()[0] if due else NOT_RECORDED


def fix_part(rows: List[dict]) -> dict:
    """Fix rounds per merged item and what started each round; a round that stands for the CI wait of a job that ended at
    its push (`ci_round`) is not counted, as a wait that ended red in the job's session is not (its cost is in cost_part)."""
    per_item, causes = [], Counter()
    for row in rows:
        for recs in row["items"].values():
            fixes = [r for r in recs if r.get("kind") == FIX and started_client(r) and not r.get("ci_round")]
            per_item.append(len(fixes))
            causes.update(cause_of(r) for r in fixes)
    zero = sum(1 for n in per_item if n == 0)
    return {"ok": True, "items": len(per_item), "rounds": spread([float(n) for n in per_item]), "zero_share": zero / len(per_item)
            if per_item else None, "causes": dict(causes.most_common())}


def scope_part(commits: object) -> dict:
    if isinstance(commits, Unread):
        return unread(str(commits))
    fixes = [c for c in commits if c["type"] == "fix"]
    count = Counter(c["scope"] or "(none)" for c in fixes)
    return {"ok": True, "commits": len(commits), "fixes": len(fixes),
            "scopes": {k: [n, n / len(fixes)] for k, n in count.most_common()}}


def escape_part(prs: List[dict], commits: object, culprits: Callable[[dict], List[Tuple[str, bool]]],
                merged_total: int) -> dict:
    """Candidate escapes: a fix commit of the window whose changed lines a merged pull request last wrote counts once against
    that pull request, when the lines are code (a line of a markdown or docs file is a shared hot spot and is counted apart).
    A candidate, not a verdict: the fix may mend an older cause the pull request only touched."""
    if isinstance(commits, Unread):
        return unread(str(commits))
    owner = {p["sha"]: p["number"] for p in prs if p["sha"]}
    owner.update({c["sha"]: c["pr"] for c in commits if c["pr"]})
    merged = {p["number"]: p["merged"] for p in prs}
    found: Dict[int, set] = defaultdict(set)
    docs: Dict[int, set] = defaultdict(set)
    skipped = Counter()
    for fix in (c for c in commits if c["type"] == "fix"):
        if len(fix["parents"]) != 1:
            skipped["not a single-parent commit"] += 1
            continue
        try:
            blamed = culprits(fix)
        except Unread as exc:
            skipped[str(exc)] += 1
            continue
        for sha, code in blamed:
            number = owner.get(sha)
            if number and number != fix["pr"] and number in merged:
                (found if code else docs)[number].add(fix["sha"])
    pairs = sum(len(v) for v in found.values())
    top = sorted(found.items(), key=lambda kv: (-len(kv[1]), kv[0]))[:TOP]
    only_docs = sum(len(v - found.get(n, set())) for n, v in docs.items())
    return {"ok": True, "prs": merged_total, "candidates": pairs, "prs_with": len(found), "docs_only": only_docs,
            "per_pr": pairs / merged_total if merged_total else None, "top": [[n, len(v)] for n, v in top],
            "skipped": dict(skipped), "by_pr": {n: len(v) for n, v in found.items()}}


def arm_part(rows: List[dict], escape: dict) -> Optional[dict]:
    """The merged items by their dispatch.fix_model_arm arm (the round-0 record's: its model, or `control` for an
    item the draw left out), each with its cost per merged item (item_cost, the items with whole figures), its fix rounds
    per item (as fix_part counts them), its candidate escapes per merged pull request (escape_part's, a pull request
    counted under each arm among its items) and how many items a sign moved off the arm, by sign. None when no merged
    item has an arm (the key off, or every item from before it)."""
    arms: Dict[str, dict] = {}
    for row in rows:
        for recs in row["items"].values():
            first = min(recs, key=lambda r: r["round"])
            name = dispatch_fix_arm.label(first)
            if name is None:
                continue
            arm = arms.setdefault(name, {"cost": [], "rounds": [], "items": 0, "prs": set(), "moved": Counter()})
            arm["items"] += 1
            arm["prs"].add(row["number"])
            cost = item_cost(recs)
            if not cost["missing"]:
                arm["cost"].append(cost["cost"])
            arm["rounds"].append(float(sum(1 for r in recs if r.get("kind") == FIX and started_client(r) and not r.get("ci_round"))))
            sign = next((r[dispatch_fix_arm.SIGN] for r in sorted(recs, key=lambda r: r["round"]) if r.get(dispatch_fix_arm.SIGN)), None)
            if sign:
                arm["moved"][sign] += 1
    if not arms:
        return None
    by_pr = escape.get("by_pr") if escape.get("ok") else None
    out = {}
    for name in sorted(arms):
        arm = arms[name]
        escapes = None if by_pr is None else sum(by_pr.get(n, 0) for n in arm["prs"]) / len(arm["prs"])
        out[name] = {"items": arm["items"], "prs": len(arm["prs"]), "cost": spread(arm["cost"]), "rounds": spread(arm["rounds"]),
                     "escapes_per_pr": escapes, "moved": dict(arm["moved"].most_common())}
    return {"ok": True, "arms": out, "escape_why": None if by_pr is not None else escape.get("why")}


def refused_part(records: List[dict], since, until, ids_of: Callable[[dict], List[str]]) -> dict:
    """Refused commands by rule id, from the denial ids of the records that started in the window; a record from before the
    ids were kept gets them from its stream log (`ids_of`), and the denials of a record with neither are counted apart."""
    ids, total, plain, recovered, inside = Counter(), 0, 0, 0, 0
    for rec in records:
        when = stamp(rec.get("started"))
        if not when or not since <= when < until:
            continue
        inside += 1
        count = rec.get("denials") or 0
        named = rec.get("denial_ids") or []
        if count > len(named):
            try:
                named, recovered = ids_of(rec), recovered + count
            except Unread:
                pass
        total += count
        ids.update(named)
        plain += max(count - len(named), 0)
    return {"ok": True, "records": inside, "denials": total, "ids": dict(ids.most_common()), "unnamed": plain,
            "from_logs": recovered, "per_record": total / inside if inside else None}


def usage_part(usage: object, own: str = "") -> dict:
    """The exit-2 share of the agent_tools calls of the window, and the share of the caller named like the project's checkout."""
    if isinstance(usage, Unread):
        return unread(str(usage))
    if not usage["calls"]:
        return unread("the usage log holds no call in the window")
    callers = sorted(usage["callers"].items(), key=lambda kv: -kv[1][0])[:3]
    mine = next((v for k, v in usage["callers"].items() if own and k.lower() == own.lower()), None)
    return {"ok": True, "calls": usage["calls"], "misuse": usage["misuse"], "share": usage["misuse"] / usage["calls"],
            "unreadable_lines": usage["bad"], "callers": {k: v for k, v in callers}, "own": own,
            "own_share": mine[1] / mine[0] if mine else None}


def metrics(parts: Dict[str, dict]) -> Dict[str, Optional[float]]:
    """The stored row's numbers, flat; None for a part that could not be read. Refusals are kept as counts and per job round,
    so a change between windows reads the rate."""
    out: Dict[str, Optional[float]] = {}
    time = parts["time"]
    for name in ("total", "model", "build", "queue", "wait"):
        for key in ("median", "p90"):
            out[f"time.{name}.{key}_h"] = time.get(name, {}).get(key) if time.get("ok") else None
    for name, slug in outcome_wait.SLUGS.items():
        stat = time.get("causes", {}).get(name, {}) if time.get("ok") else {}
        for key in ("median", "p90", "total"):
            out[f"time.wait.{slug}.{key}_h"] = stat.get(key)
    out["merged.prs"] = time["prs"] if time.get("ok") else None
    cost = parts["cost"]
    out["cost.job_item.median_usd"] = cost["cost"].get("median") if cost.get("ok") else None
    out["cost.job_item.mean_usd"] = cost["cost"].get("mean") if cost.get("ok") else None
    out["tokens.job_item.median"] = cost["tokens"].get("median") if cost.get("ok") else None
    sess = cost.get("sessions", {})
    out["cost.session_pr_usd"] = sess.get("cost_per_pr") if sess.get("ok") else None
    out["tokens.session_pr"] = sess.get("tokens_per_pr") if sess.get("ok") else None
    fix = parts["fix"]
    out["fix.rounds_per_item.mean"] = fix["rounds"].get("mean") if fix.get("ok") else None
    out["fix.zero_share"] = fix.get("zero_share") if fix.get("ok") else None
    scopes = parts["scope"]
    for scope, (_, share) in (scopes["scopes"].items() if scopes.get("ok") else []):
        out[f"fix_commits.share.{scope}"] = share
    out["escapes.per_pr"] = parts["escape"].get("per_pr") if parts["escape"].get("ok") else None
    refused = parts["refused"]
    out["refused.total"] = refused["denials"] if refused.get("ok") else None
    rounds = refused.get("records") if refused.get("ok") else None
    out["refused.per_round"] = refused["denials"] / rounds if rounds else None
    for rule, count in (refused["ids"].items() if refused.get("ok") else []):
        out[f"refused.id.{rule}"] = count
        if rounds:
            out[f"refused.per_round.id.{rule}"] = count / rounds
    out["agent_tools.exit2_share"] = parts["usage"].get("share") if parts["usage"].get("ok") else None
    out["agent_tools.exit2_share_project"] = parts["usage"].get("own_share") if parts["usage"].get("ok") else None
    for name, arm in ((parts.get("fix_arm") or {}).get("arms") or {}).items():
        out[f"fix_arm.{name}.cost.median_usd"] = arm["cost"].get("median")
        out[f"fix_arm.{name}.rounds_per_item.mean"] = arm["rounds"].get("mean")
        out[f"fix_arm.{name}.escapes.per_pr"] = arm["escapes_per_pr"]
        out[f"fix_arm.{name}.items"] = arm["items"]
    asks = parts.get("asks")
    if asks is not None:
        total = asks.get("totals") or {}
        out["asks.total"], out["asks.without_self_serve"] = total.get("total"), total.get("without")
    return out
