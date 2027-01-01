"""How a pull request read's findings count toward its review, review rules r13 (ADR-0013, ADR-0026, ADR-0028, ADR-0034, ADR-0035, ADR-0036, ADR-0054, ADR-0087, ADR-0092, ADR-0093): delta reads, earlier findings, refutations and answered concerns carried, the gate full read's blockers, follow-up rows, those the last review kept, and what a posted review keeps; reads git through the project, no network."""

import json
import re
from pathlib import Path
from typing import Callable, Dict, List, Optional, Sequence, Set, Tuple

from llmorch import anchor
from llmorch.diff_reader import IDENT, code_like
from tasks import github_host, job_guard, kinds, post_fence, pr_hand_check, pr_hosted, pr_split_claims, text_stand_in
from tasks.board import DONE, Board, TaskError
from tasks.projects import Project, ProjectError, _glob
from tasks.quotes import quote_lines

REVIEW_RULES = "r24"
SETTLED_RULES = 19
GATED = {"items_gate": "g1"}
NO_HOLD = "a concern does not hold a review"
SIDE_B = 2 * kinds.MAX_FINDINGS
SCOPED = 2 * SIDE_B
UNREAD_SHOWN = 20
FULL_LINES = 400
C_LIKE = (".c", ".cc", ".cpp", ".cxx", ".h", ".hh", ".hpp", ".hxx", ".cs", ".java", ".js",
          ".jsx", ".ts", ".tsx", ".rs", ".go", ".swift", ".kt", ".kts", ".scala", ".qml",
          ".glsl", ".frag", ".vert", ".m", ".mm")
HASHED = (".py", ".sh", ".bash", ".yml", ".yaml", ".toml", ".cmake", ".rb", ".pl", ".ps1",
          ".r", ".cfg", ".ini", ".conf", "cmakelists.txt")
MARKS = ((C_LIKE, ("//", "/*", "*")), (HASHED, ("#", '"""', "'''")),
         ((".sql", ".lua", ".hs"), ("--",)), ((".xml", ".html", ".ui", ".qrc", ".svg"), ("<!--",)))
CODE_PUNCTUATION = re.compile(r"[;{}()=\[\]<>:&|!]")
HUNK_NEW = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,(\d+))? @@")
STANDING_KEYS = ("severity", "file", "quote", "claim")
_WHAT = (r"(?:(?!(?:existing|stale|old|outdated|wrong|current|longer|above|this|that|the|a)\b)\w+\s+){0,2}"
         r"(?:comments?|docstrings?)\b")
COMMENT_ASKS = tuple(re.compile(p, re.IGNORECASE) for p in (
    r"\b(?:no|without|lacks?|lacking|missing|omits?|omitted|absent)\s+(?:an?\s+|any\s+|the\s+)?" + _WHAT,
    r"\b(?:add|adds|adding|write|writes|writing|include|includes|including|needs?|needed|requires?|required"
    r"|should\s+(?:have|carry|include|add|get|gain)|must\s+(?:have|carry|include|add|get))"
    r"\s+(?:an?\s+|the\s+|some\s+)?" + _WHAT,
    r"\b(?:undocumented|uncommented)\b",
    r"\bshould\s+(?:be\s+)?(?:documented|explained|annotated)\s+(?:in|with|by)\s+(?:an?\s+)?" + _WHAT))


def comment_marks(path: str) -> Tuple[str, ...]:
    name = path.lower()
    for endings, marks in MARKS:
        if name.endswith(endings):
            return marks
    return ("//", "/*", "*", "#")


def is_prose(quote: str, path: str) -> bool:
    """Every non-blank quoted line is a comment, or holds no name code_like
    accepts and no code punctuation."""
    marks = comment_marks(path)
    lines = [line.strip() for line in quote.splitlines() if line.strip()]
    return bool(lines) and all(
        line.startswith(marks) or (not any(code_like(n) for n in IDENT.findall(line))
                                   and not CODE_PUNCTUATION.search(line)) for line in lines)


def asks_for_comment(claim: str) -> bool:
    """Whether a claim asks for a comment to be added or says one is missing."""
    return any(p.search(claim) for p in COMMENT_ASKS)


def matches(path: str, globs) -> bool:
    return any(_glob(g).fullmatch(path) for g in globs)


def touched(proj: Project, base: str, head: str) -> Dict[str, Set[int]]:
    """The lines at head each file's change from base adds or changes; a
    deletion touches the lines on either side of it."""
    out: Dict[str, Set[int]] = {}
    path = None
    for line in proj.git("diff", "-U0", "--no-color", "--no-ext-diff", base, head).splitlines():
        if line.startswith("+++ "):
            path = line[6:] if line.startswith("+++ b/") else None
            continue
        hunk = HUNK_NEW.match(line)
        if hunk and path:
            start, count = int(hunk[1]), int(hunk[2] if hunk[2] is not None else 1)
            span = range(start, start + count) if count else range(start, start + 2)
            out.setdefault(path, set()).update(span)
    return out


def plan(proj: Project, records: List[dict], head: str, state_of: Callable[[dict], str],
         pr_lines: int = 0, labeled: bool = False) -> dict:
    """A new head's read (ADR-0024): full for the pull request's first read and
    for every read of a labeled (safety or abi) one, else a delta from the last
    done and reviewed read's head (state_of gives a record's read state) with
    the findings that stood after it; full when that head is not an ancestor,
    the commits since it hold a merge or change nothing, it kept no standing
    list, or the changed lines since the last done and reviewed full read pass
    FULL_LINES or half of the pull request's pr_lines. The findings are read
    with every pre-hc5 hosted demotion undone (pr_hosted.restored), and a
    last read whose posted review stands on such a demotion, or whose hosted
    rows cannot say where a concern came from (pr_hosted.needs_review),
    or whose review predates review rules r19 (stale_rules; r21 changes only what a delta read drops, not what a standing means), gives a full read.
    A later full read is given that last read's standing blockers as its
    earlier findings, so each holds until a read shows it fixed (_earlier);
    a standing list that cannot be read raises TaskError, so nothing is read
    or posted (ADR-0181)."""
    reads = [text_stand_in.as_posted(r) for r in records if r.get("task_id") and r["head"] != head]
    number = len(reads) + 1
    full = {"read": "full", "round": number}
    if number == 1:
        return full
    done = [r for r in reads if r.get("review") and _done(r, state_of)]
    kept = [r for r in done if "standing" in r]
    if not kept:
        return full
    last = pr_hosted.restored(max(kept, key=_latest))
    standing = _readable(last)
    blockers = [f for f in standing if f["severity"] == "blocker"]
    full = {**full, **({"earlier_findings": blockers} if blockers else {})}
    if labeled or pr_hosted.stale_demotions(last)[1] or pr_hosted.needs_review(last) or stale_rules(last):
        return full
    try:
        if (proj.git("merge-base", last["head"], head).strip() != last["head"]
                or proj.git("rev-list", "--merges", f"{last['head']}..{head}").strip()
                or not proj.diff(last["head"], head)[0].strip()
                or _grown(proj, done, head, pr_lines)):
            return full
    except ProjectError:
        return full
    return {"read": "delta", "round": number, "delta_from": last["head"], "earlier_findings": standing}


def _readable(record: dict) -> List[dict]:
    """The record's standing findings as their standing keys; TaskError when the list or an entry is not a
    blocker or concern with a file, quote and claim of text, so an unreadable standing holds the pull request."""
    standing = record.get("standing")
    where = f"the standing of the read at {str(record.get('head'))[:12]}"
    if not isinstance(standing, list):
        raise TaskError(f"{where} is not a list, so no later read is posted until it is mended")
    for i, f in enumerate(standing):
        if not (isinstance(f, dict) and f.get("severity") in kinds.SEVERITIES
                and all(isinstance(f.get(k), str) and f[k].strip() for k in STANDING_KEYS[1:])):
            raise TaskError(f"{where} cannot be read at entry {i}, so no later read is posted until it is mended")
    return [standing_item(f) for f in standing]


def standing_item(finding: dict) -> dict:
    """A finding as a record keeps it standing: its standing keys and, when the judge stored one, its
    anchor (llmorch/anchor.py), which fix_gap reads; the read's payload takes the standing keys alone."""
    mark = finding.get("anchor")
    return {**{k: finding[k] for k in STANDING_KEYS}, **({"anchor": mark} if mark is not None else {})}


def stale_rules(record: dict) -> bool:
    """Whether the record's posted review predates review rules r19, or names none: before r19 a
    settled comment could keep a blocker as a concern, so its standing is not carried and its
    approval is not taken (ADR-0094). A held text's stand-in records the rules it was decided
    under (text_stand_in.keep); one that names none is stale too, failing closed."""
    rules = str((record.get("review") or {}).get("review_rules") or "")
    return not (rules[1:].isdigit() and int(rules[1:]) >= SETTLED_RULES)


def rules_of(review: dict) -> dict:
    """The review rules field of a review whose standing a later approval carries as it stood (a re-approval or an
    owner-armed approval), so stale_rules reads that approval as current as the review it carries."""
    return {"review_rules": review["review_rules"]} if review.get("review_rules") else {}


def _latest(record: dict) -> Tuple[str, int]:
    return record["review"]["posted_utc"], record.get("round", 0)


def _done(record: dict, state_of: Callable[[dict], str]) -> bool:
    try:
        return state_of(record) == DONE
    except TaskError:
        return False


def _grown(proj: Project, done: List[dict], head: str, pr_lines: int) -> bool:
    """Whether the change since the last done and reviewed full read passes
    the size line, or there is none."""
    fulls = [r for r in done if r.get("read", "full") == "full"]
    if not fulls:
        return True
    lines = proj.diff(max(fulls, key=_latest)["head"], head)[2]
    return lines > FULL_LINES or 2 * lines > pr_lines > 0


QUOTE_UNREAD = re.compile(r"^the \w+ is not in |^'.*' is not one of the task's |could not be read: |"
                          r"changed since the claim; its quotes cannot be checked$")


def unread_blocker(item: Optional[dict], why: str) -> bool:
    """Whether an unverified finding is a blocker the board left unverified only because its quote
    could not be read at the commit (r19), which holds the review as an unchecked quote does; a
    hedge or a claim naming code outside its hunk releases it."""
    return item is not None and item.get("severity") == "blocker" and bool(QUOTE_UNREAD.search(why))


def is_new(finding: int) -> bool:
    """A finding the read made, not an earlier one it judged; either side's."""
    return finding % SIDE_B < kinds.MAX_FINDINGS


def sent(board: Board, view: dict, unverified: dict) -> Optional[dict]:
    """The item a worker sent for an unverified finding."""
    return unverified.get("item") or board.sent_item(view["task_id"], unverified["finding"])


def frozen(board: Board, proj: Project, records: List[dict], head: str,
           view_of: Optional[Callable[[dict], dict]] = None) -> dict:
    """frozen_from, the head of the pull request's first full read that was
    done and reviewed; a record with it takes no delta rule, so every finding
    holds unless another follow-up rule moves it (M-35); empty at that head,
    when the read predates the marks, rests on one of two first readers, or
    git cannot diff it."""
    for r in sorted(records, key=lambda r: (r["created_utc"], r.get("round", 0))):
        if not (r.get("task_id") and r.get("review") and r.get("read", "full") == "full"):
            continue
        try:
            view = view_of(r) if view_of else board.peek(r["task_id"])
        except TaskError:
            continue
        if view["state"] != DONE:
            continue
        result = view.get("result") or {}
        if r["head"] == head or "partial" not in result or view.get("one_side"):
            return {}
        try:
            proj.diff(r["base"], r["head"])
        except ProjectError:
            return {}
        return {"frozen_from": r["head"]}
    return {}


def covered(board: Board, proj: Project, records: List[dict], head: str,
            view_of: Optional[Callable[[dict], dict]] = None) -> Set[str]:
    """The files an earlier read of the pull request read in full and no push
    changed since: those a done read at another head changed and marked read
    in full (a follow-up read's answer merged in); none for a read that
    predates the marks or rests on one of two first readers."""
    out: Set[str] = set()
    for r in records:
        if not r.get("task_id") or r["head"] == head or r.get("read", "full") != "full":
            continue
        try:
            view = view_of(r) if view_of else board.peek(r["task_id"])
            result = view.get("result") or {}
            if view["state"] != DONE or "partial" not in result or view.get("one_side"):
                continue
            changed = proj.diff(r["base"], r["head"])[1]
            part = set(result.get("partial_any", result["partial"])) | set(
                kinds.partial(result.get("note") or "", changed))
            since = set(touched(proj, r["head"], head))
        except (TaskError, ProjectError):
            continue
        out |= {p for p in changed if p not in part and p not in since}
    return out


def unread_lines(view: dict, why: str) -> List[str]:
    """The review's line naming the changed files the done read did not name as
    read, unless the reason already names them."""
    unread = (view.get("result") or {}).get("unread") or []
    if not unread or unread[0] in why:
        return []
    shown = ", ".join(f"`{p}`" for p in unread[:UNREAD_SHOWN])
    more = f" and {len(unread) - UNREAD_SHOWN} more" if len(unread) > UNREAD_SHOWN else ""
    return ["", f"The read does not name {len(unread)} changed files as read: {shown}{more}."]


def carried(records: List[dict], head: str) -> dict:
    """refuted_before: each finding refuted at another head of the pull
    request, by hand or by a re-read's drop, as its standing keys with that
    head, how and whether by hand, oldest first; none for a refutation kept
    before review rules r6, which kept no finding with it."""
    out, seen = [], set()
    for r in sorted(records, key=lambda r: (r["created_utc"], r.get("round", 0))):
        if r["head"] == head:
            continue
        for review in [r.get("review") or {}] + list(r.get("earlier") or []):
            for row in review.get("refuted") or []:
                item = row.get("item")
                if not item:
                    continue
                ref = {**item, "head": r["head"], "how": row["how"], "by_hand": "by" not in row}
                key = tuple(ref[k] for k in ("head", "severity", "file", "quote", "by_hand"))
                if key not in seen:
                    seen.add(key)
                    out.append(ref)
    return {"refuted_before": out} if out else {}


def _unchanged(proj: Project, record: dict) -> List[Tuple[dict, Set[int]]]:
    """Each refutation of refuted_before, and each concern of answered_before
    (ADR-0034), whose quoted lines at this head, and each line the answer
    cites, no change since its head touched, with the quoted lines; none git
    cannot diff."""
    out, diffs = [], {}
    head = record["head"]
    for ref in ((record.get("refuted_before") or []) + (record.get("answered_before") or [])
                + (record.get("settled_before") or [])):
        try:
            if ref["head"] not in diffs:
                diffs[ref["head"]] = touched(proj, ref["head"], head)
        except ProjectError:
            continue
        lines = diffs[ref["head"]]
        spans = _spans(proj, head, ref)
        cited = [(c["file"], _spans(proj, head, c)) for c in ref.get("cites") or []]
        if (spans and not spans & lines.get(ref["file"], set())
                and all(s and not s & lines.get(f, set()) for f, s in cited)):
            out.append((ref, spans))
    return out


def _refuted_before(item: dict, proj: Project, head: str,
                    refuted: Sequence[Tuple[dict, Set[int]]]) -> Optional[str]:
    """Why a new finding is a follow-up row for a refutation at an earlier
    head whose unchanged lines its quote overlaps; a blocker only for one
    refuted by hand."""
    spans = None
    for ref, lines in refuted:
        if ref["file"] != item["file"] or (item["severity"] == "blocker" and not ref["by_hand"]):
            continue
        spans = _spans(proj, head, item) if spans is None else spans
        if spans & lines:
            verb = "answered" if "reply" in ref else "settled" if "settled" in ref else "refuted"
            return f"{verb} at {ref['head'][:12]}, unchanged: {ref['how']}"
    return None


def _spans(proj: Project, head: str, item: dict) -> Set[int]:
    try:
        return quote_lines(proj.show(head, item["file"]), item["quote"])
    except ProjectError:
        return set()


def _follow_up(item: dict, proj: Project, labeled: bool, lines: Optional[Dict[str, Set[int]]],
               head: str,
               refuted: Sequence[Tuple[dict, Set[int]]] = (), no_comments: bool = False,
               split_claim: Optional[Callable[[dict], Optional[str]]] = None) -> Optional[str]:
    """Why a passed new finding is a follow-up row, or None when it holds.
    lines: what a delta read under r2 changed; refuted:
    refutations at earlier heads with their unchanged lines (r6); no_comments:
    the project forbids comments, so a claim that asks for one is dropped (r12);
    split_claim: a split read's concern that says something is missing that another
    part's files have (r16, pr_split_claims); a blocker is never demoted by it."""
    if no_comments and asks_for_comment(item.get("claim", "")):
        return "it asks for a comment the project forbids"
    if split_claim and (found := split_claim(item)):
        return found
    if lines is not None and not _spans(proj, head, item) & lines.get(item["file"], set()):
        return "outside the change since the last read"
    if item["severity"] != "concern":
        return _refuted_before(item, proj, head, refuted)
    if is_prose(item["quote"], item["file"]):
        return "it quotes comments or prose"
    if matches(item["file"], proj.follow_up_paths) and not (
            labeled and matches(item["file"], proj.test_paths)):
        return "its file is documentation, a changelog or a test"
    return _refuted_before(item, proj, head, refuted)


def _changed(proj: Project, record: dict) -> Optional[Dict[str, Set[int]]]:
    """A delta read's lines under r2; none for a record with frozen_from, which
    takes no delta rule."""
    if not record.get("frozen_from") and record.get("read") == "delta":
        return touched(proj, record["delta_from"], record["head"])
    return None


def fix_gap(proj: Project, record: dict, finding: dict, answer: dict) -> str:
    """Why a delta read's `fixed` answer does not show an earlier blocker fixed (r21), or "" when
    it does: the blocker's quote no longer occurs in its file at the head, and the answer's quote
    lies in a hunk of the delta in that file. A model's label alone drops nothing; a blocker that
    fails either test stands for a hand check. A read that is not a delta read takes no such test.
    From r22 the blocker's anchor (the hunk the judge stored with it, llmorch/anchor.py) must also
    have changed between the anchor's head and this one, and every line of the answer's quote lie in
    that region as it reads at this head (anchor.carry); a blocker with no anchor stands."""
    if record.get("read") != "delta":
        return ""
    head = record["head"]
    if answer["file"] != finding["file"]:
        return "the answer quotes another file"
    if _spans(proj, head, finding):
        return "the blocker's quote is still in its file"
    try:
        changed = touched(proj, record["delta_from"], head).get(finding["file"], set())
    except ProjectError:
        return "the delta cannot be read"
    fix = _spans(proj, head, answer)
    if not fix & changed:
        return "the answer's quote is outside the delta's hunks"
    mark = finding.get("anchor")
    if not anchor.readable(mark) or mark["file"] != finding["file"]:
        return "the blocker carries no anchor, so no region shows it fixed"
    try:
        moved = proj.git("diff", "-U0", "--no-color", "--no-ext-diff", "--no-renames",
                         mark["head"], head, "--", finding["file"])
    except ProjectError:
        return "the anchor's head cannot be read"
    region = anchor.carry(moved, finding["file"], anchor.region(mark))
    if region is None:
        return "the blocker's anchored region did not change"
    return "" if fix <= region else "the answer's quote lies outside the blocker's anchored region"


def fix_in_delta(proj: Project, record: dict, finding: dict, answer: dict) -> bool:
    return not fix_gap(proj, record, finding, answer)


def _earlier(record: dict, result: dict, proj: Optional[Project] = None) -> Tuple[List[dict], List[dict]]:
    """(the earlier findings that stand, as items numbered past MAX_FINDINGS,
    those that dropped with the item that dropped them): a concern drops on a `fixed` or
    `refuted` answer, a blocker only on a `fixed` one that fix_in_delta confirms."""
    verdicts = result.get("earlier") or {}
    passed = {i["earlier"]: i for v in ("fixed", "refuted") for i in verdicts.get(v, [])}
    stand, dropped = [], []
    for k, f in enumerate(record.get("earlier_findings") or []):
        item = passed.get(k)
        if item and (f["severity"] == "concern" or (item["verdict"] == "fixed" and fix_in_delta(proj, record, f, item))):
            dropped.append({**f, "earlier": k, "by": item})
        else:
            stand.append({**f, "finding": kinds.MAX_FINDINGS + k, "earlier": k})
    return stand, dropped


def pr_records(board: Board, repo: str, number: Optional[int] = None) -> List[Tuple[Path, dict]]:
    """The records of one pull request, or of every one, with their paths, each read with its
    pre-hc5 hosted demotions undone (pr_hosted.restored)."""
    folder = board.dir.parent / "pr_reviews"
    pr = str(number) if number is not None else r"\d+"
    name = re.compile(rf"{re.escape(repo.replace('/', '__'))}_pr{pr}_[0-9a-f]{{12}}[.]json")
    paths = sorted(folder.iterdir()) if folder.is_dir() else []
    return [(p, pr_hosted.restored(json.loads(p.read_text(encoding="utf-8"))))
            for p in paths if name.fullmatch(p.name)]


def gate_blockers(board: Board, view: dict, labeled: bool) -> Set[int]:
    """The numbers a full read merged into a safety or abi read gives its own
    blockers, SCOPED on, kept or named as also (ADR-0028)."""
    row = view.get("full_read")
    if not (labeled and row):
        return set()
    result = board.peek(row["task_id"]).get("result") or {}
    return {SCOPED + b["finding"] for b in result.get("blockers") or []}


def _split_claim(board: Board, view: dict) -> Optional[Callable[[dict], Optional[str]]]:
    """For a split read, pr_split_claims.elsewhere over its parts and the whole
    diff's added lines; None for any other read."""
    if not view.get("parts"):
        return None
    added = pr_split_claims.added_lines(board._diff_text(board._read(view["task_id"])))
    return lambda item: pr_split_claims.elsewhere(item, view["parts"], added)


def apply(board: Board, proj: Project, record: dict, view: dict, labeled: bool,
          confirmed) -> Tuple[dict, dict]:
    """The view whose result holds only what holds the review under r3, and
    the rows: follow-ups (new findings that do not hold, unverified ones
    not confirmed) and earlier findings dropped. A new blocker unverified
    only for its quote (unread_blocker) is no follow-up: it stays in the
    result's unverified, so the review is no approval (r19), and the rows
    list it under unread_quotes."""
    if view["state"] != DONE:
        return view, {"followups": [], "dropped": []}
    result = view["result"]
    lines = _changed(proj, record)
    refuted = _unchanged(proj, record)
    no_comments = proj.comments_forbidden()
    split_claim = _split_claim(board, view)
    gate = gate_blockers(board, view, labeled)
    held: Dict[str, List[dict]] = {"blockers": [], "concerns": []}
    followups = []
    split_notes = []
    for key in ("blockers", "concerns"):
        for item in result.get(key) or []:
            whole = key == "blockers" and bool(gate & {item["finding"], item.get("also")})
            why = _follow_up(item, proj, labeled, None if whole else lines, record["head"],
                             refuted, no_comments,
                             split_claim if key == "concerns" else None)
            if key == "blockers" and not why and split_claim and (note := split_claim(item)):
                split_notes.append({**{k: item.get(k) for k in ("finding", "file", "quote")},
                                    "why": note})
            said = _said(why, refuted) if why else {}
            why = why or (NO_HOLD if key == "concerns" else None)
            (followups.append({**item, "why": why, **said}) if why else held[key].append(item))
    unread = []
    for u in result.get("unverified") or []:
        item = sent(board, view, u)
        if is_new(u["finding"]) and unread_blocker(item, u["why"]):
            unread.append({**item, "why": u["why"]})
        elif is_new(u["finding"]) and item:
            followups.append({**item, "why": NO_HOLD if u["finding"] in confirmed else f"unverified: {u['why']}"})
    stand, dropped = _earlier(record, result, proj)
    held["blockers"] += [f for f in stand if f["severity"] == "blocker"]
    for f in stand:
        if f["severity"] == "concern" and (f["file"], f["quote"]) not in {(r["file"], r["quote"]) for r in followups}:
            followups.append({**f, "why": NO_HOLD})
    held_quotes = {u["finding"] for u in unread}
    kept = [u for u in result.get("unverified") or [] if u["finding"] in set(confirmed) | held_quotes]
    return ({**view, "result": {**result, **held, "unverified": kept}},
            {"followups": followups, "dropped": dropped, **({"split_notes": split_notes}
                                                            if split_notes else {}),
             **({"unread_quotes": unread} if unread else {})})


def concern_rows(view: dict, rows: dict) -> Tuple[dict, dict]:
    """Every concern the view still holds (a blocker kept as a concern
    included) is a follow-up row, so a review holds only blockers."""
    result = view.get("result") or {}
    if view["state"] != DONE or not result.get("concerns"):
        return view, rows
    seen = {(r["file"], r["quote"]) for r in rows["followups"]}
    moved = [{**c, "why": NO_HOLD} for c in result["concerns"]
             if (c["file"], c["quote"]) not in seen]
    return ({**view, "result": {**result, "concerns": []}},
            {**rows, "followups": rows["followups"] + moved})


def refutations(board: Board, view: dict, record: dict, refuted: Dict[int, str],
                confirmed) -> Tuple[dict, List[Tuple[dict, str]], List[Tuple[dict, dict]]]:
    """The view less the blockers refuted by hand; each blocker or concern
    that holds it refuted by hand at the head with how: those given, and
    those the posted review kept by hand; and each concern that holds it a
    re-read dropped at the head, with the posted review's row. A blocker
    drops only by hand or as fixed. A refutation given under a dispatcher job is refused (job_guard)."""
    if refuted:
        job_guard.refuse("a refutation by hand")
    rows = (record.get("review") or {}).get("refuted") or []
    kept = {r["finding"]: r["how"] for r in rows if "by" not in r}
    refuted = {**kept, **refuted}
    if refuted and view["state"] != DONE:
        raise TaskError(f"the read is {view['state']}, not done: there is nothing to refute")
    result = view.get("result") or {}
    held = {i["finding"]: i for k in ("blockers", "concerns") for i in result.get(k) or []}
    out = []
    for finding, how in sorted(refuted.items()):
        if finding in confirmed:
            raise TaskError(f"finding {finding} cannot be both confirmed and refuted")
        if finding not in held:
            raise TaskError(f"finding {finding} is not a blocker or a concern that holds this "
                            "read; only those can be refuted by hand")
        if not how.strip():
            raise TaskError(f"finding {finding}: say how it was refuted")
        out.append((held[finding], how.strip()))
    gone = {i["finding"] for i, _ in out}
    reread = [(held[r["finding"]], r) for r in rows if "by" in r and r["finding"] in held
              and r["finding"] not in gone and held[r["finding"]]["severity"] == "concern"]
    if any(b["finding"] in gone for b in result.get("blockers") or []):
        blockers = [b for b in result["blockers"] if b["finding"] not in gone]
        view = {**view, "result": {**result, "blockers": blockers}}
    return view, out, reread


def last_followups(repo: str, records: List[dict],
                   host: str = github_host.DEFAULT_HOST) -> Optional[Tuple[str, Set[Tuple[str, str]]]]:
    """The link to the pull request's latest posted review of a read, and
    the file and quote of each follow-up it kept; None before one."""
    reviews = [r for rec in records for r in list(rec.get("earlier") or []) + [rec.get("review")]
               if r and "followups" in r and r.get("id") is not None]
    if not reviews:
        return None
    last = max(reviews, key=lambda r: r["posted_utc"])
    link = github_host.page_url(repo, f"pull/{records[0]['pr']}#pullrequestreview-{last['id']}", host)
    return link, {(f["file"], f["quote"]) for f in last["followups"]}


def body_lines(rows: dict, line_of) -> List[str]:
    """The review's follow-up rows not kept by the last review (rows'
    `seen`, from last_followups), a link to it for those it kept, and the
    earlier findings dropped."""
    out = []
    link, seen = rows.get("seen") or ("", set())
    new = [f for f in rows["followups"] if (f["file"], f["quote"]) not in seen]
    if new:
        out += ["", "Follow-ups (these do not hold this review):", ""]
        out += [post_fence.item(_where(f, line_of), f["claim"], *_why(f)) for f in new]
    if len(new) < len(rows["followups"]):
        out += ["", f"Follow-ups found again from the last review: "
                    f"{len(rows['followups']) - len(new)}, listed at {link}"]
    if rows.get("unread_quotes"):
        out += ["", "Blockers whose quote the board could not read at this head (each holds this "
                    "review):", ""]
        out += [post_fence.item(f["file"], f["claim"], *_why(f)) for f in rows["unread_quotes"]]
    if rows["dropped"]:
        out += ["", "Earlier findings this push fixed or refuted:", ""]
        out += [post_fence.item(_where(f, line_of), f["claim"], f" {f['by']['verdict'].capitalize()}: ",
                                f["by"]["reason"])
                for f in rows["dropped"]]
    return out


def _why(row: dict) -> Tuple[str, str, str]:
    """A follow-up or unread-quote row's why in parentheses as post_fence.item's tail, said and end: the
    row's `said`, an earlier refutation's how a model wrote (_said), is said when the why ends with it; the
    rest is the board's words, posted as they read with a file name the model gave (_named) in a code span."""
    why, said = str(row["why"]), str(row.get("said") or "")
    if not said or not why.endswith(said):
        return f" ({_named(why)}", "", ")"
    return f" ({_named(why[:len(why) - len(said)])}", said, ")"


NAMED = re.compile(r"""('(?:[^'\\\n]|\\.)*'|"(?:[^"\\\n]|\\.)*")( is not one of the task's )""")


def _named(words: str) -> str:
    """The board's words with the one part a model can fill, the file name the board's check quotes in
    `'<file>' is not one of the task's files` (board_files), in a code span, so it posts inert (r24)."""
    return NAMED.sub(lambda m: post_fence.span(m.group(1)) + m.group(2), words, count=1)


DECIDED = "re-read pr-decide: "


def _said(why: str, refuted: Sequence[Tuple[dict, Set[int]]]) -> dict:
    """The row's `said` for a follow-up _refuted_before names: the how that ends its why of an earlier
    refutation a model made, so a model wrote it; nothing for a how made by hand, a person's decision
    kept by pr-decide (its how opens DECIDED) included, or any other why."""
    hows = [ref["how"] for ref, _ in refuted
            if not ref.get("by_hand") and not str(ref["how"]).startswith(DECIDED)
            and why.endswith(f", unchanged: {ref['how']}")]
    return {"said": hows[0]} if hows else {}


def _where(item: dict, line_of) -> str:
    line = line_of(item["file"], item["quote"])
    return f"{item['file']}:{line}" if line else item["file"]


def dropped(kept: List[Tuple[dict, dict]], reread: Optional[Tuple[str, List[Tuple[dict, dict]]]]
            ) -> List[Tuple[dict, str]]:
    """Each concern a re-read dropped at the head with how: earlier re-reads'
    kept rows, then the re-read posting now."""
    now = [(c, f"re-read {reread[0]}: {r['reason']}") for c, r in reread[1]] if reread else []
    return [(c, r["how"]) for c, r in kept] + now


def _brief(item: dict) -> dict:
    return {k: item[k] for k in STANDING_KEYS}


def _source(prior: Optional[dict]) -> dict:
    """A refutation's source: by hand (pr_hand_check.HAND) when given at this review, else the
    source of the row the review before it kept, none when that row names none."""
    if prior is None:
        return {"source": pr_hand_check.HAND}
    return {"source": prior["source"]} if "source" in prior else {}


def keep_refuted(record: dict, in_part: List[str], gone: List[Tuple[dict, str]],
                 reread: Optional[Tuple[str, List[Tuple[dict, dict]]]],
                 hand: Optional[dict] = None, earlier: Sequence[Tuple[dict, dict]] = ()) -> None:
    """Keeps on the posted review the files read in part, the full read by
    hand, and each refuted finding with how, its source (_source) and its standing keys as item, a
    re-read's with its task, quote and reason, those of earlier re-reads at
    the head included; marks the re-read posted."""
    if in_part:
        record["review"]["read_in_part"] = in_part
    if hand:
        record["review"]["read_by_hand"] = hand
    before = {r["finding"]: r for r in ((record.get("earlier") or [{}])[-1].get("refuted") or []) if "by" not in r}
    rows = [{"finding": i["finding"], "how": how, "item": _brief(i), **_source(before.get(i["finding"]))}
            for i, how in gone]
    rows += [{**r, "item": _brief(c)} for c, r in earlier]
    if reread:
        rows += [{"finding": c["finding"], "how": f"re-read {reread[0]}: {r['reason']}",
                  "by": reread[0], "file": r["file"], "quote": r["quote"], "item": _brief(c)}
                 for c, r in reread[1]]
        for row in record.get("rereads") or []:
            row["settled"] = "posted" if row["task_id"] == reread[0] else row.get("settled")
    if rows:
        record["review"]["refuted"] = rows


def hand_read(proj: Project, record: dict, view: dict,
              given: Optional[Tuple[List[str], str]]) -> Tuple[Optional[dict], List[str]]:
    """The full read by hand at this head with nothing found, given now or
    kept on the posted review, as its files and how, and the files the read
    had in part that it does not name; `all` names every file of the read's diff. A read given under a
    dispatcher job is refused (job_guard)."""
    if given is not None:
        job_guard.refuse("a full read by hand")
    if given is None:
        kept = (record.get("review") or {}).get("read_by_hand")
        if not kept:
            return None, []
        files, how = kept["files"], kept["how"]
    else:
        files, how = given
        if not how.strip():
            raise TaskError("--read-in-full needs --how: say how the files were read")
    try:
        changed = proj.diff(record.get("delta_from", record["base"]), record["head"])[1]
    except ProjectError as exc:
        raise TaskError(f"{exc}; fetch the pull request's head into the clone") from None
    named = list(changed) if list(files) == ["all"] else sorted(set(files))
    outside = [f for f in named if f not in changed]
    if outside:
        raise TaskError(f"--read-in-full names files outside the read's diff: {', '.join(outside)}")
    result = view.get("result") or {}
    part = result["partial"] if "partial" in result else changed
    return {"files": named, "how": how.strip()}, [f for f in part if f not in named]


def lift_unnamed(view: dict, hand: Optional[dict]) -> Tuple[dict, bool]:
    """The view with no changed file left unnamed when the full read by hand
    names every file the note left unnamed (ADR-0054), and whether it lifted any."""
    result = view.get("result") or {}
    unread = result.get("unread") or []
    if not hand or not unread or set(unread) - set(hand["files"]):
        return view, False
    return {**view, "result": {**result, "unread": []}}, True


def refuse_hand_read(labeled: bool, view: dict, approves: bool, event: str, why: str,
                     unnamed: bool = False) -> None:
    """Refuses a full read by hand that lifts no hold: one after which the
    review is not an approval (a file read in part or left unnamed and not
    named, a blocker, a concern, one of two first readers), and, unless it
    lifted the files the note left unnamed (unnamed), one on a pull request
    without the safety or abi label or on a read with no file in part."""
    result = view.get("result") or {}
    if not approves:
        raise TaskError(f"the full read by hand leaves this review a {event}: {why} "
                        "Nothing was posted.")
    if unnamed:
        return
    if not labeled:
        raise TaskError("a full read by hand lifts only a safety or abi hold or the COMMENT "
                        "on files the note left unnamed, and this pull request has neither "
                        "label nor such files; nothing was posted")
    if "partial" in result and not result["partial"]:
        raise TaskError("the read had no file in part, so a full read by hand lifts nothing; "
                        "nothing was posted")


def hand_lines(hand: Optional[dict]) -> List[str]:
    if not hand:
        return []
    return ["", "Read in full by hand at this head, with nothing found: "
                f"{', '.join(hand['files'])}. How: {hand['how']}"]


def followups_path(board: Board, repo: str) -> Path:
    return board.dir.parent / "pr_reviews" / f"{repo.replace('/', '__')}.followups.jsonl"


def standing_items(view: dict, gone: List[Tuple[dict, str]], unread: Sequence[dict] = ()) -> List[dict]:
    """The blockers and concerns that stand after the review, the refuted ones (gone) left out, as a record keeps
    them (standing) for the next head's delta read: a blocker only a settled comment refuted (settled_only, ADR-0094)
    and a blocker whose quote could not be read (unread) included."""
    refuted = {i["finding"] for i, _ in gone}
    result = view.get("result") or {}
    found = (result.get("blockers") or []) + (result.get("settled_only") or []) + (result.get("concerns") or [])
    return [standing_item(f) for f in found + list(unread) if f["finding"] not in refuted]


def keep(board: Board, record: dict, view: dict, rows: dict, gone: List[Tuple[dict, str]]) -> None:
    """Keeps the rules, the follow-ups, the blockers' checks and what stands
    on the posted review's record (a blocker whose quote could not be read
    included, so a later delta read carries it, and a blocker only a settled comment
    refuted, kept a blocker, ADR-0094), and appends each follow-up for the hand
    labels (ADR-0002, Thirty-Third Measurement)."""
    record["review"]["review_rules"] = REVIEW_RULES
    if rows.get("checks"):
        record["review"]["checks"] = rows["checks"]
    if rows.get("hand"):
        record["review"]["hand_checks"] = rows["hand"]
    if rows.get("split_notes"):
        record["review"]["split_notes"] = rows["split_notes"]
    record["review"]["followups"] = [{k: f.get(k) for k in ("finding", "severity", "file",
                                                            "quote", "claim", "why")}
                                     for f in rows["followups"]]
    record["standing"] = standing_items(view, gone, rows.get("unread_quotes") or [])
    if not rows["followups"]:
        return
    where = followups_path(board, record["repo"])
    where.parent.mkdir(parents=True, exist_ok=True)
    with open(where, "a", encoding="utf-8") as out:
        for f in record["review"]["followups"]:
            out.write(json.dumps({"pr": record["pr"], "head": record["head"],
                                  "read": record["task_id"], "round": record.get("round"),
                                  **({"pair_task": record["pair_task"]}
                                     if record.get("first_readers") else {}),
                                  "event": record["review"]["event"],
                                  "posted_utc": record["review"]["posted_utc"], **f},
                                 ensure_ascii=False) + "\n")
