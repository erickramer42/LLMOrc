"""The hosted check of each blocker a pull request read holds (ADR-0091): run at pr-watch's step, a failed one retried on later steps, and kept in the head's record; apply reads the record and never calls a model."""

import time
from typing import Callable, List, Optional, Set, Tuple

from llmorch import config, hosted_check
from llmorch.decisions import Decisions
from tasks import pr_hand_check
from tasks.board import DONE, TaskError
from tasks.projects import Project, ProjectError

PACK_CHARS = 60000


def text_of(blocker: dict) -> str:
    return f"claim: {blocker['claim']}; file: {blocker['file']}; quote: {blocker['quote']}"


def material(board, proj: Project, task: dict) -> Tuple[str, str]:
    """The read's diff, and its files at its commit as the pack, to PACK_CHARS."""
    diff = (board.dir / task["diff"]["path"]).read_text(encoding="utf-8")
    parts, room = [], PACK_CHARS
    for path in task.get("files") or []:
        try:
            chunk = f"=== {path} ===\n{proj.show(task['commit'], path)}\n"[:room]
        except ProjectError:
            continue
        parts.append(chunk)
        room -= len(chunk)
        if room <= 0:
            break
    return diff, "".join(parts)


def current(row: dict) -> bool:
    """A row made under this check version; an older row (OLDER_VERSIONS) decides nothing and is
    checked again."""
    return hosted_check.is_current(row.get("version"))


def stale(item: dict) -> bool:
    """Whether a row holds a demotion this check version did not make: a row of an older version
    marked demoted, or was_demoted. A current (hc6) row's own demotion, a sound refuted answer,
    stands (demotes)."""
    return bool(item.get("was_demoted") or (item.get("demoted") and not current(item)))


def demotes(item: Optional[dict]) -> bool:
    """Whether a row demotes its blocker to a concern: a current row, not standing, marked demoted
    with a refuted verdict (hc6)."""
    return (isinstance(item, dict) and current(item) and item.get("demoted") is True
            and item.get("verdict") in hosted_check.DEMOTING and not item.get("standing"))


def stale_demotions(record: dict) -> Tuple[Set[str], bool]:
    """The blockers (text_of) a hosted answer demoted under a check version before this one (a
    stored row of an older version marked demoted, stale), and whether the record cannot say where
    a concern came from: a hosted entry or row not shaped as stored, or a row with no flag for its
    demotion or no blocker text. A row checked again under this version keeps an old demotion, or
    an old row that cannot say, as was_demoted, which counts as the demotion. A current row's own
    demotion (demotes) is not stale."""
    entry = record.get("hosted")
    if entry is None:
        return set(), False
    items = entry.get("items") if isinstance(entry, dict) else None
    if not isinstance(items, list):
        return set(), True
    found, unknown = set(), False
    for item in items:
        if not isinstance(item, dict) or item.get("demoted") not in (True, False):
            unknown = True
        elif stale(item) and isinstance(item.get("blocker"), str):
            found.add(item["blocker"])
        elif stale(item):
            unknown = True
    return found, unknown


def decided(record: dict) -> Set[int]:
    """The finding of each blocker a person refuted on the record's posted review: a hand check's
    refuted row or a refutation given by hand, each with source pr_hand_check.HAND, kept as the
    review posts, so newer than every hosted row the review read. A settled comment's row
    (pr_settled, source SETTLED), a re-read's refutation (a model's) and a row naming no source
    are none."""
    review = record.get("review")
    if not isinstance(review, dict):
        return set()
    rows = [r for r in review.get("hand_checks") or []
            if isinstance(r, dict) and r.get("verdict") == pr_hand_check.REFUTED]
    rows += [r for r in review.get("refuted") or [] if isinstance(r, dict) and "by" not in r]
    return {r.get("finding") for r in rows if r.get("source") == pr_hand_check.HAND}


def _stale_findings(record: dict) -> dict:
    """Each blocker text (text_of) a pre-hc5 row marked demoted, with the findings of those rows."""
    out: dict = {}
    entry = record.get("hosted")
    items = entry.get("items") if isinstance(entry, dict) else None
    for item in items if isinstance(items, list) else []:
        if isinstance(item, dict) and stale(item) and isinstance(item.get("blocker"), str):
            out.setdefault(item["blocker"], set()).add(item.get("finding"))
    return out


def _demoted(item, stale: dict, people: Set[int]) -> bool:
    try:
        return item["severity"] == "concern" and bool(stale.get(text_of(item), set()) - people)
    except (KeyError, TypeError):
        return False


def restored(record: dict) -> dict:
    """The record with each standing concern a pre-hc5 hosted answer demoted a blocker again
    (stale_demotions), so no stored answer keeps a blocker demoted, unless a person refuted that
    finding since (decided); the record itself when none is."""
    stale = _stale_findings(record)
    standing = record.get("standing")
    people = decided(record)
    if not stale or not isinstance(standing, list) or not any(_demoted(f, stale, people) for f in standing):
        return record
    return {**record, "standing": [{**f, "severity": "blocker"} if _demoted(f, stale, people) else f
                                   for f in standing]}


def needs_review(record: dict) -> bool:
    """Whether the head's posted review, not a REQUEST_CHANGES and not itself such a second review,
    stands on a stored pre-hc5 hosted demotion of a blocker, or on hosted rows that cannot say where
    a concern came from; such a head is reviewed again, never reported as it was posted."""
    review = record.get("review")
    if not review or review.get("event") == "REQUEST_CHANGES" or "hosted_restored" in review:
        return False
    found, unknown = stale_demotions(record)
    return unknown or bool(found)


def settled_checked(board, repo: str, record: dict) -> bool:
    """Whether the head's posted COMMENT stands on a blocker only a settled comment refuted and a
    person's hand check now has a row for it, so the head is reviewed again (ADR-0094)."""
    review = record.get("review") or {}
    held = {h["finding"] for h in review.get("hand_checks") or [] if h.get("source") == pr_hand_check.SETTLED}
    if review.get("event") != "COMMENT" or not held:
        return False
    now = pr_hand_check.rows(pr_hand_check.read(board, repo, record["pr"], record["head"]))
    return any(now.get(f, {}).get("source") == pr_hand_check.HAND for f in held)


def again(board, repo: str, record: dict) -> bool:
    """Whether the head is reviewed again, not reported as posted: needs_review or settled_checked."""
    return needs_review(record) or settled_checked(board, repo, record)


def unsettled(record: dict) -> bool:
    """Whether a later head may not take the record's review as it was posted: it needs_review,
    or it is an APPROVE whose standing, each pre-hc5 hosted demotion undone (restored), holds a
    blocker, as a restored one or one whose quote the board could not read does."""
    standing = restored(record).get("standing")
    return needs_review(record) or ((record.get("review") or {}).get("event") == "APPROVE" and isinstance(
        standing, list) and any(isinstance(f, dict) and f.get("severity") == "blocker" for f in standing))


def mark(restored: bool) -> dict:
    """The field a posted review carries when it replaces one standing on a pre-hc5 hosted demotion (restored), so
    the head is not reviewed again for it."""
    return {"hosted_restored": hosted_check.HOSTED_CHECK_VERSION} if restored else {}


def marked(record: dict) -> bool:
    """Whether the record's posted review is itself a second review of a pre-hc5 hosted
    demotion (hosted_restored), so the review that replaces it is one too."""
    return "hosted_restored" in (record.get("review") or {})


def entry_version(items: List[dict]) -> str:
    """The check version the entry's rows were checked under: this one once every row is current,
    else the oldest version a row still holds."""
    old = [v for v in hosted_check.OLDER_VERSIONS
           if any(str(i.get("version") or "").startswith(v) and not current(i) for i in items)]
    return old[0] if old else hosted_check.HOSTED_CHECK_VERSION


def retryable(row: dict, entry: dict) -> bool:
    """A failed or skipped row with tries left; a row the cap cut off waits
    until the spend is under the cap."""
    if row["verdict"] not in hosted_check.RETRYABLE:
        return False
    if row.get("error") == hosted_check.CAP_REACHED and entry["spent_usd"] >= entry["cap_usd"]:
        return False
    return row.get("attempts", 1) <= config.HOSTED_CHECK_RETRIES


def waiting(entry: dict, blockers: List[dict]) -> List[dict]:
    """The blockers with no row, a row of an older version or a row to retry."""
    rows = {i["finding"]: i for i in entry["items"]}
    return [b for b in blockers if b["finding"] not in rows or not current(rows[b["finding"]])
            or retryable(rows[b["finding"]], entry)]


def step(record: dict, blockers: List[dict], source: Callable[[dict], Tuple[str, str]],
         save: Callable[[], None], runner: Optional[hosted_check.Runner] = None,
         clock: Callable[[], float] = time.monotonic,
         budget_s: Optional[float] = None, decided: Optional[Decisions] = None,
         standing: Optional[Set[int]] = None) -> List[dict]:
    """Check each blocker with no row, then retry each failed or skipped row
    with tries left, one call each, saving the record after each; the caller
    reads the setting. decided is the project's decisions every check carries, named
    in the entry. source gives a blocker's diff and pack. A blocker
    whose material cannot be read, or whose check fails or is cut off by
    the cap, gets a row that keeps it a blocker. No blocker starts once
    budget_s (the setting by default) is spent since the step began, so a
    step overruns by at most one blocker's calls. Returns the blockers still
    waiting: no row, or a row to retry on a later step."""
    entry = record.setdefault("hosted", {"version": hosted_check.HOSTED_CHECK_VERSION,
                                         "items": [], "spent_usd": 0.0})
    entry["cap_usd"] = config.HOSTED_CHECK_CAP_USD
    decided = decided or Decisions()
    if decided.report:
        entry["decisions"] = decided.report
    budget = config.HOSTED_CHECK_STEP_BUDGET_S if budget_s is None else budget_s
    started = clock()
    checker = hosted_check.Checker(entry["cap_usd"], runner, entry["spent_usd"], decisions=decided.text)
    rows = {i["finding"]: i for i in entry["items"]}
    for b in sorted(waiting(entry, blockers), key=lambda b: b["finding"] in rows):
        if clock() - started >= budget:
            break
        prior = rows.get(b["finding"])
        try:
            diff, pack = source(b)
            row = checker.check(text_of(b), diff, pack)
        except (OSError, KeyError, ValueError, TaskError, ProjectError) as exc:
            row = hosted_check.skipped(text_of(b), f"material: {exc}")
        capped = row["verdict"] == hosted_check.SKIPPED and row.get("error") == hosted_check.CAP_REACHED
        tries = prior.get("attempts", 1) if prior is not None and current(prior) else 0
        if prior is not None:
            for k in ("calls", "cost_usd", "secs"):
                row[k] = round(prior.get(k, 0) + row[k], 6)
        item = {"finding": b["finding"], **row, "attempts": tries + (not capped)}
        if prior is not None and (prior.get("was_demoted") or prior.get("demoted") is not False
                                  and not current(prior)):
            item["was_demoted"] = prior.get("was_demoted") or str(prior.get("version"))
        if b["finding"] in (standing or ()):
            item.update(standing=True, demoted=False)
        if prior is None:
            entry["items"].append(item)
        else:
            entry["items"][entry["items"].index(prior)] = item
        rows[b["finding"]] = item
        entry["version"] = entry_version(entry["items"])
        entry["spent_usd"] = round(checker.spent, 6)
        entry["summary"] = hosted_check.summarize(entry["items"], checker.spent, checker.cap)
        save()
    return waiting(entry, blockers)


def apply(record: dict, view: dict, rows: dict) -> Tuple[dict, dict]:
    """The view with each blocker a current row demotes (hc6: a sound refuted
    answer, demotes) a concern, and the checks in rows; a blocker with any
    other row stays (a supported or unclear answer changes nothing, and a
    row's stored 'demoted' from an older version is not read), and a row of
    an older check version is listed as stale."""
    items = {i["finding"]: i for i in (record.get("hosted") or {}).get("items", [])}
    if view["state"] != DONE or not items:
        return view, rows
    result = view["result"]
    blockers, demoted, checks = [], [], []
    for b in result["blockers"]:
        got = items.get(b["finding"])
        if demotes(got):
            demoted.append({**b, "severity": "concern"})
        else:
            blockers.append(b)
        if got is None or got.get("standing"):
            continue
        said = ({k: got.get(k) for k in ("verdict", "reason", "error")} if current(got) else
                {"verdict": "stale", "reason": None,
                 "error": f"checked under {got.get('version')}, not {hosted_check.HOSTED_CHECK_VERSION}"})
        checks.append({"finding": b["finding"], "file": b["file"], "quote": b["quote"], **said,
                       **({"demoted": True} if demotes(got) else {})})
    if not demoted:
        return view, {**rows, "hosted": checks}
    concerns = sorted(list(result["concerns"]) + demoted, key=lambda i: i["finding"])
    return ({**view, "result": {**result, "blockers": blockers, "concerns": concerns}},
            {**rows, "hosted": checks})


def line(check: dict) -> str:
    if check["verdict"] == hosted_check.SUPPORTED:
        return f"holds: the hosted check supported it: {check['reason']}"
    if check.get("demoted"):
        return f"kept as a concern: the hosted check refuted it: {check['reason']}"
    if check["verdict"] in hosted_check.AGAINST:
        return (f"holds: the hosted check answered {check['verdict']}, and only a sound refuted "
                f"answer demotes a blocker: {check['reason']}")
    why = f": {check['error']}" if check.get("error") else ""
    return f"holds: the hosted check gave no verdict ({check['verdict']}{why})"
