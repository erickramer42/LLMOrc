"""Pull requests to board reads, and back as GitHub reviews through pr_github's client (ADR-0013)."""

import hashlib
import json
import logging
import time
from pathlib import Path
from typing import Callable, Dict, Iterable, List, Optional, Sequence, Tuple

from tasks import (
    job_guard,
    kinds,
    post_text,
    pr_answers,
    pr_carry,
    pr_escalate,
    pr_groups,
    pr_hand_check,
    pr_head_checks,
    pr_hosted,
    pr_intent,
    pr_moves,
    pr_open_items,
    pr_pair,
    pr_pool_read,
    pr_route,
    pr_rules,
    pr_settled,
    pr_verify,
    text_stand_in,
)
from tasks.board import CLAIMED, DONE, FAILED, OPEN, WITHDRAWN, Board, TaskError, _now
from tasks.pr_body import APPROVE, COMMENT, MENTION, REQUEST_CHANGES, _code, line_of, render
from tasks.pr_github import Checks, GitHub, NotGreen
from tasks.pr_rules import pr_records
from tasks.projects import Project, ProjectError, load_project

log = logging.getLogger(__name__)
QUESTION = "Pull request #{n}. Report the defects this change brings in."
FULL_READ_LABELS = frozenset({"safety", "abi"})
DELTA_WHOLE = "every changed file (the read was a delta)"
CHECKS_POLL_S = 30.0
WORKTREE = "board-pr{n}-{head}"
FRESH_READS = 2
POOL_HELD = "pool hold: "
DRAFT_REASON = "this pull request is a draft, and it is approved after it is ready for review."
MERGE_FIELDS = ("allow_merge_commit", "allow_rebase_merge", "squash_merge_commit_title",
                "squash_merge_commit_message")
SQUASH_MESSAGES_WITHOUT_COMMITS = ("PR_BODY", "BLANK")


class NotReplaced(TaskError):
    """A read at the head that a fresh read may not replace."""


class Attributed(TaskError):
    """An approval refused because the pull request's title, body or a commit
    message holds text the project refuses; matches are (where, line) pairs."""

    def __init__(self, number: int, matches: List[Tuple[str, str]]):
        super().__init__(f"#{number} is not approved while it carries refused text: "
                         + "; ".join(f"{where}: {line}" for where, line in matches))
        self.matches = matches


def decide(view: dict, confirmed: Iterable[int] = ()) -> Tuple[Optional[str], str]:
    """The review event for a task's view and why, or (None, "") while it is
    unanswered. A confirmed finding is an unverified concern checked by hand."""
    if view["state"] == FAILED:
        return COMMENT, f"The read failed: {view.get('failure') or 'no reason given'}."
    if view["state"] != DONE:
        return None, ""
    result = view["result"]
    if result["blockers"]:
        return REQUEST_CHANGES, ""
    if result.get("settled_only"):
        return COMMENT, ("A blocker is settled by a comment only, so it stands until a person's hand check "
                         "refutes it: this is not an approval.")
    if set(result.get("unchecked") or []) - set(confirmed):
        return COMMENT, ("A second model's check of a blocker gave no verdict, so this is not "
                         "an approval.")
    if {u["finding"] for u in result["unverified"]} - set(confirmed):
        return COMMENT, ("Not every quote could be checked against the code, "
                         "so this is not an approval.")
    if result.get("unread"):
        return COMMENT, ("The answer does not name these changed files as read: "
                         + ", ".join(result["unread"]) + ". This is not an approval.")
    if not result["concerns"] and not result.get("note", "").strip():
        return COMMENT, "Nothing in the answer shows the diff was read, so this is not an approval."
    return APPROVE, ""


def _read_in_part(view: dict) -> List[str]:
    """The changed files a done read does not show read in full; every
    changed file when the result predates the marks."""
    result = view.get("result") or {}
    if "partial" in result:
        return list(result["partial"])
    return ["every changed file (the read does not mark how each was read)"]


def _holds(low: str, entry: str, word_start: bool = True) -> bool:
    """Whether the folded line holds the folded plain entry. With word_start,
    an entry that starts with a letter or digit matches only where the
    character before it is not a letter or digit, so "generated with" does not
    match inside "regenerated with"; an entry that starts with another
    character, or any entry without word_start, matches anywhere."""
    if not entry:
        return False
    if not word_start or not entry[0].isalnum():
        return entry in low
    at = low.find(entry)
    while at >= 0:
        if at == 0 or not low[at - 1].isalnum():
            return True
        at = low.find(entry, at + 1)
    return False


def refused_lines(texts: List[Tuple[str, str]], refused: Iterable[str],
                  word_start: bool = True) -> List[Tuple[str, str]]:
    """(where, line) for each line of the texts holding a refused string, in any case.
    With word_start, a plain entry that starts with a letter or digit matches
    only from a word's start (the character before it is not a letter or
    digit); without it a plain entry matches anywhere. An entry starting
    with ^ matches only at a line's start, after optional Markdown heading marks
    and spaces."""
    folded = [r.casefold() for r in refused if not r.startswith("^")]
    anchored = [r[1:].casefold() for r in refused if r.startswith("^") and len(r) > 1]
    out = []
    for where, text in texts:
        lines = text.splitlines()
        for n, line in enumerate(lines, 1):
            low = line.casefold()
            start = low.lstrip("# \t") if anchored else ""
            if (any(_holds(low, r, word_start) for r in folded)
                    or any(start.startswith(a) for a in anchored)):
                at = where if where == "title" else f"{where} line {n}"
                out.append((at, line.strip()[:200]))
    return out


def refused_headings(texts: List[Tuple[str, str]], refused: Iterable[str]
                     ) -> List[Tuple[str, str]]:
    """(where, line) for each Markdown heading line of the body holding a
    refused string, in any case; a heading entry matches anywhere in the line,
    inside a word too."""
    return [(where, line) for where, line in
            refused_lines([(w, t) for w, t in texts if w == "body"], refused, word_start=False)
            if line.startswith("#")]


def commit_waiver(gh: GitHub) -> Tuple[bool, str]:
    """Whether commit messages may go unchecked, because no merge the
    repository allows carries them to the base branch, and the note to log."""
    try:
        got = gh.merge_settings()
    except (TaskError, ValueError) as exc:
        return False, f"commit messages checked: the merge settings could not be read ({exc})"
    if not isinstance(got, dict) or any(got.get(f) is None for f in MERGE_FIELDS):
        return False, "commit messages checked: the token cannot read the merge settings"
    if (got["allow_merge_commit"] is False and got["allow_rebase_merge"] is False
            and got["squash_merge_commit_title"] == "PR_TITLE"
            and got["squash_merge_commit_message"] in SQUASH_MESSAGES_WITHOUT_COMMITS):
        return True, ("commit messages not checked: only squash merges, titled PR_TITLE "
                      f"with message {got['squash_merge_commit_message']}")
    return False, ""


def check_attribution(gh: GitHub, proj: Project, number: int) -> str:
    """Raises Attributed when the pull request's text holds a string the
    project refuses; returns the commit waiver's note, or ""."""
    if not proj.refuse_pr_text and not proj.refuse_pr_headings:
        return ""
    waived, note = commit_waiver(gh)
    texts = gh.pull_text(number, commits=not waived)
    matches = refused_lines(texts, proj.refuse_pr_text)
    matches += [m for m in refused_headings(texts, proj.refuse_pr_headings) if m not in matches]
    if matches:
        raise Attributed(number, matches)
    return note


def post_attribution(gh: GitHub, proj: Project, number: int, head: str,
                     matches: List[Tuple[str, str]], event: str = COMMENT) -> dict:
    """Posts the review, a COMMENT by default, that names each refused line
    and where it is."""
    return _post(gh, proj, number, head, event, attribution_body(proj, matches))


def attribution_body(proj: Project, matches: List[Tuple[str, str]]) -> str:
    lines = [f"Not approved: this pull request carries text that {proj.name} refuses in a "
             "pull request (attribution). Remove each line below; the title and body can be "
             "edited without a push, a commit message needs a new commit. The approval is "
             "checked again on the next pass, with no new read.", ""]
    lines += [f"- {where}: {_code(line)}" for where, line in matches]
    return MENTION.sub("&#64;", "\n".join(lines))


def attribution_digest(matches: List[Tuple[str, str]]) -> str:
    return hashlib.sha256(json.dumps(matches).encode("utf-8")).hexdigest()


def recheck(board: Board, gh: GitHub, proj: Project, number: int, head: str, path: Path,
            record: dict) -> Optional[str]:
    """For a head with an APPROVE: refused text found since posts one
    REQUEST_CHANGES naming it, and once the text is gone the approval is
    posted again from the same read, with every check passed and no review
    item open (pr_open_items). The line for what was done or still holds, or
    None when the text stays clean."""
    hold = record.get("attribution_hold")
    try:
        check_attribution(gh, proj, number)
        matches = []
    except Attributed as exc:
        matches = exc.matches
    if matches:
        return _retract(gh, proj, number, head, path, record, matches)
    if not hold:
        return None
    pull = gh.pull(number)
    if pull["draft"]:
        return f"blocked: #{number} is a draft, which gets no approval, so none is posted again"
    got = pr_head_checks.read(gh, proj, head, pull.get("base_ref"))
    if not got.green:
        raise NotGreen(head, got)
    held = pr_open_items.refusal(board, proj, gh, number, head)
    if held:
        return f"blocked: the refused text is gone, and the approval is not posted again: {held}"
    body = ("The refused text is gone, so the approval of this head from the same read "
            "stands again.\n\n" + record["review"]["body"])
    posted = _post(gh, proj, number, head, APPROVE, body,
                   rules=str(record["review"].get("review_rules") or ""))
    del record["attribution_hold"]
    record["attribution_reviews"].append(posted)
    _save(path, record)
    return f"reapproved: {head[:12]} again, the refused text is gone"


def _retract(gh: GitHub, proj: Project, number: int, head: str, path: Path, record: dict,
             matches: List[Tuple[str, str]]) -> str:
    """Posts the REQUEST_CHANGES naming refused text found after the approval, once per text. One the text check
    holds is saved as the hold with the fixed-words review posted in its place (fixed), so the head is never read as
    approved while that blocks it; the named one posts once a person releases its text."""
    where, digest = ", ".join(w for w, _ in matches), attribution_digest(matches)
    hold, body = record.get("attribution_hold"), attribution_body(proj, matches)
    if hold and hold["digest"] == digest and not (hold.get("fixed") and post_text.passes(body)):
        held = " is held for a person, the fixed words posted in its place" if hold.get("fixed") else " is posted"
        return f"blocked: refused text in {where}; the REQUEST_CHANGES naming it{held}"
    entry = {"digest": digest, "matches": [list(m) for m in matches]}
    try:
        posted = _post(gh, proj, number, head, REQUEST_CHANGES, body)
    except post_text.TextHeld as held:
        record["attribution_hold"] = {**entry, "fixed": held.standing}
        record.setdefault("attribution_reviews", []).append(held.standing)
        _save(path, record)
        raise
    record["attribution_hold"] = entry
    record.setdefault("attribution_reviews", []).append(posted)
    _save(path, record)
    return f"posted: REQUEST_CHANGES at {head[:12]}, refused text in {where} after the approval"


def record_path(board: Board, repo: str, number: int, head: str) -> Path:
    name = f"{repo.replace('/', '__')}_pr{number}_{head[:12]}.json"
    return board.dir.parent / "pr_reviews" / name


def _save(path: Path, record: dict) -> None:
    """Writes the record, dropping a stand-in for a held review that a review posted since supersedes
    (text_stand_in.settle)."""
    text_stand_in.settle(record)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(record, indent=2, ensure_ascii=False), encoding="utf-8")


def _post(gh: GitHub, proj: Project, number: int, head: str, event: str, body: str, restored: bool = False,
          rules: str = "") -> dict:
    """The posted review. One the text check holds posts nothing and raises TextHeld (its event named) before its
    route saves anything of it, a held REQUEST_CHANGES posting fixed words in its place (standing); pr-watch keeps
    its stand-in in the head record (text_stand_in), and once a person releases it the route runs again from the
    record, the text check letting that very body through; restored marks it (pr_hosted.mark). rules is the review
    rules version the review was decided under, which a held review's stand-in names (none: stale_rules)."""
    _denied(proj, body)
    try:
        post_text.check(f"the {event} review at {head[:12]}", body)
    except post_text.TextHeld as held:
        if event == REQUEST_CHANGES:
            held.standing = _post_fixed(gh, number, head)
        held.at, held.event, held.rules = (proj.name, int(number), head), event, rules
        raise
    review_id = gh.post_review(number, head, event, body)
    post_text.sent(body, event)
    return {"event": event, "id": review_id, "posted_utc": _now(), "body": body, **pr_hosted.mark(restored)}


def _denied(proj: Project, body: str) -> None:
    if any(p.search(body) for p in proj.deny_patterns()):
        raise TaskError(f"the review matches {proj.name}'s denylist; nothing was posted")


def _post_fixed(gh: GitHub, number: int, head: str) -> dict:
    """A held REQUEST_CHANGES still asks for changes on GitHub, in fixed words with no model or project text, so no
    approval stands and the pull request stays blocked while a person reads the held text. The one this hold posted
    (post_text.standing_id) is kept rather than posted twice while GitHub still lists it at the head in those words
    as requesting changes, with no later review by its account; any other is never taken for it."""
    body = post_text.fixed(number)
    standing = post_text.standing_id()
    listed = gh.reviews(number) if standing is not None else []
    at = next((k for k, r in enumerate(listed) if r.get("id") == standing), None)
    if at is not None:
        mine, login = listed[at], (listed[at].get("user") or {}).get("login")
        if ((mine.get("commit_id"), mine.get("body"), mine.get("state")) == (head, body, "CHANGES_REQUESTED")
                and login and not any((r.get("user") or {}).get("login") == login for r in listed[at + 1:])):
            return {"event": REQUEST_CHANGES, "id": standing, "posted_utc": _now(), "body": body}
    post_text.check(f"the fixed REQUEST_CHANGES at {head[:12]}", body)
    return {"event": REQUEST_CHANGES, "id": gh.post_review(number, head, REQUEST_CHANGES, body),
            "posted_utc": _now(), "body": body}


def _open_pull(gh: GitHub, number: int) -> dict:
    pull = gh.pull(number)
    if pull["state"] != "open":
        raise TaskError(f"pull request #{number} is {pull['state']}")
    return pull


def github_project(board: Board, name: str) -> Project:
    try:
        proj = load_project(name, board.projects_file)
    except ProjectError as exc:
        raise TaskError(str(exc)) from None
    if not proj.github:
        raise TaskError(f"project {name!r} names no github repository in projects.json")
    return proj


def fetch(proj: Project, pulls: List[dict]) -> List[str]:
    """Fetches into the clone each open pull request's head and base it lacks, by
    commit id over https with no credentials; one line when the fetch failed."""
    missing = []
    for sha in dict.fromkeys(s for p in pulls for s in (p["head"], p["base"])):
        try:
            proj.resolve(sha)
        except ProjectError:
            missing.append(sha)
    if not missing:
        return []
    try:
        proj.git("fetch", "--quiet", "--no-tags", proj.clone_url(), *missing)
    except ProjectError as exc:
        return [f"fetch error: {exc}"]
    return []


def submit(board: Board, project: str, number: int, gh: Optional[GitHub] = None,
           pair: Optional[bool] = None, fresh: bool = False, full: bool = False,
           since: Optional[dict] = None, off_pool: Optional[str] = None, asked: bool = False) -> dict:
    """Posts a large_diff_read of the pull request's change at its head, or a
    COMMENT when the change is over the kind's cap. A pair (pr_pair.sides)
    keeps side A's copy as the record's task and side B's as pair_task: two
    first readers whose review takes both answers, or side B measured only
    under a rule without first_read. With fresh,
    a read at the head that failed or was withdrawn before any review, or is
    done but unanswered, is replaced, at most FRESH_READS times, and kept in
    earlier_reads; so is a record marked over_cap (it only posted the
    not-reviewed-over-the-cap comment, no task), so a cap or generated-glob change
    gets its read. With full, the read is a full one, whatever the plan. With
    since (pr_reapprove.delta_since_approval), the plan's read fields are
    those of a delta from an approved ancestor head, unless the read is full.
    On a pull request carrying the project's safety label, a read that is no
    pair is held
    for the pool (pr_pool_read.hold), its patterns kept as held_for. With
    off_pool, the worker outside the pool whose read the head's review
    posted (pr_pool_read.off_pool), that reviewed read is replaced too. With asked, a person's read label
    asked for it: the record says so, and pr-watch never withdraws it for a pool hold."""
    proj = github_project(board, project)
    gh = gh or GitHub(proj.github, host=proj.github_host)
    pull = _open_pull(gh, number)
    path = record_path(board, proj.github, number, pull["head"])
    old = None
    if path.is_file():
        if not fresh:
            raise TaskError(f"#{number} at {pull['head'][:12]} already has a read: {path.name}")
        old = json.loads(path.read_text(encoding="utf-8"))
        earlier = _off_pool_reads(old, off_pool) if off_pool else _earlier_reads(board, proj, old)
    try:
        head = proj.resolve(pull["head"])
        base = proj.git("merge-base", proj.resolve(pull["base"]), head).strip()
        text, changed, lines, files = proj.diff(base, head)
    except ProjectError as exc:
        raise TaskError(f"{exc}; fetch the pull request's head and base into the clone") from None
    records = [r for _, r in pr_records(board, proj.github, number)]
    forced = full or bool(FULL_READ_LABELS.intersection(pull["labels"]))
    plan = pr_rules.plan(proj, records, head, lambda r: pr_pair.state(board, r), lines, forced)
    record = {"repo": proj.github, "pr": number, "head": head, "base": base,
              "labels": pull["labels"], "created_utc": _now(), "task_id": None, "review": None,
              **({"asked": True} if asked else {}),
              **({"design_intent": pull["intent"]} if pull.get("intent") else {}),
              **({**since, "round": plan["round"]} if since and not forced else plan)}
    record.update(pr_rules.frozen(board, proj, records, head,
                                  lambda r: pr_pair.view(board, proj, r)))
    record.update(pr_rules.carried(records, head))
    record.update(pr_settled.carried(board, proj.github, number, head))
    replies = _author_replies(gh, number, pull, records, head)
    record.update(pr_answers.answered(proj, records, replies, head))
    skipped = proj.generated_changed(base, head)
    if skipped:
        record["generated_unread"] = skipped
    read_lines, read_files = _read_size(proj, record, lines, files)
    over = read_lines > kinds.MAX_DIFF_LINES or read_files > kinds.MAX_DIFF_FILES
    cut = pr_moves.plan(proj, record.get("delta_from", base), head) if over else None
    grouped = None
    if over and not cut:
        grouped = pr_groups.plan(proj, record.get("delta_from", base), head)
    sides = None if grouped else pr_pair.sides(board, proj, records, record, changed,
                                               pull["labels"], pair)
    record["route"] = pr_route.route(board, proj, text, changed, lines, files, pull["labels"],
                                     sides, read=not over or bool(cut or grouped))
    if over and not (cut or grouped):
        body = (f"Not reviewed: {read_lines} changed lines in {read_files} files, over the review cap of "
                f"{kinds.MAX_DIFF_LINES} lines and {kinds.MAX_DIFF_FILES} files. "
                "Split the change to get a review.")
        record["review"] = _post(gh, proj, number, head, COMMENT, body)
        record["over_cap"] = True
    else:
        _start_read(board, project, proj, number, base, record, records, changed, replies,
                     (cut, grouped, sides), old)
    if old is not None:
        _replaced(board, old, record, earlier)
    _save(path, record)
    return record


def _start_read(board: Board, project: str, proj: Project, number: int, base: str, record: dict,
                records: list, changed: list, replies: list, plan: tuple,
                old: Optional[dict]) -> None:
    """Posts the read task (or the pair, or the groups) of a submit into the record,
    with its worktree, moves and shadow copies; plan is the cut, groups and sides."""
    cut, grouped, sides = plan
    head = record["head"]
    held = None if sides else pr_pool_read.hold(proj, record["labels"])
    made = _checkout(proj, number, head)
    try:
        payload = {"base": record.get("delta_from", base),
                   "files": pr_settled.rule_files(proj, record),
                   "question": pr_intent.question(QUESTION, number, record.get("design_intent"),
                                                  pr_intent.decided(proj, record)),
                   "earlier": record.get("earlier_findings") or [],
                   **_delta_replies(proj, records, record, replies),
                   **_unread_first(board, proj, records, record, changed),
                   **({"moves": cut["payload"]} if cut else {})}
        if grouped:
            shares = pr_groups.carried(payload["earlier"], grouped["groups"])
            out, record["group_tasks"] = _post_groups(board, project, number, head, payload,
                                                      grouped["groups"], held, shares)
            if payload["earlier"]:
                record["group_earlier"] = shares
        elif sides:
            out = board.submit_pair(kinds.LARGE_DIFF_READ, project, head, payload,
                                    sides, caller=f"pr-{number}")
            out, record["pair_task"] = out["tasks"][0], out["tasks"][1]["task_id"]
        else:
            out = board.submit(kinds.LARGE_DIFF_READ, project, head, payload,
                               caller=f"pr-{number}", workers=held, ahead=record["read"] == "delta")
    except TaskError:
        if made:
            proj.remove_worktree(made, head)
        raise
    record["task_id"] = out["task_id"]
    if held:
        record["held_for"] = held
    if cut or grouped:
        record["moves"] = (cut or grouped)["record"]
    if made:
        record["worktree"] = str(made)
    record.update(_tribunal_shadow(board, proj, number, record, old))
    record.update(_shadow_copies(board, proj, number, record, old))


def _post_groups(board: Board, project: str, number: int, head: str, payload: dict,
                 groups: List[dict], held: Optional[List[str]] = None,
                 shares: Optional[List[List[int]]] = None) -> Tuple[dict, List[str]]:
    """Posts each group of a read in groups (pr_groups.plan) as a task, each held for the
    held patterns and carrying its share of the earlier findings (pr_groups.carried); the
    first and the others' ids. A group the board refuses withdraws those made, so no group
    reads alone."""
    made: List[dict] = []
    try:
        for each in pr_groups.payloads(payload, groups, shares):
            made.append(board.submit(kinds.LARGE_DIFF_READ, project, head, each,
                                     caller=f"pr-{number}", workers=held))
    except TaskError:
        for out in made:
            board.withdraw(out["task_id"], "another group of its read was refused")
        raise
    return made[0], [out["task_id"] for out in made[1:]]


def _read_size(proj: Project, record: dict, lines: int, files: int) -> Tuple[int, int]:
    """(changed lines, files) the read is sized by: a delta read's change since its
    last reviewed head, else, or when that change cannot be diffed, the whole pull request's."""
    if record["read"] != "delta":
        return lines, files
    try:
        _, _, delta_lines, delta_files = proj.diff(record["delta_from"], record["head"])
    except (ProjectError, KeyError):
        return lines, files
    return delta_lines, delta_files


def _unread_first(board: Board, proj: Project, records: List[dict], record: dict,
                  changed: List[str]) -> dict:
    """A full read's first files: those no earlier read of the pull request read
    in full, so each push's read covers what the last ones left (ADR-0093); none
    over the kind's file cap, where the read is a cut or groups and reads them all."""
    if record["read"] != "full":
        return {}
    seen = pr_rules.covered(board, proj, records, record["head"],
                            lambda r: pr_pair.view(board, proj, r))
    first = [p for p in changed if p not in seen]
    return {"first": first} if first and len(first) < len(changed) \
        and len(first) <= kinds.MAX_DIFF_FILES else {}


def _tribunal_shadow(board: Board, proj: Project, number: int, record: dict,
                     old: Optional[dict]) -> dict:
    """The record's tribunal_shadow entry (ADR-0056): none when the project's
    switch is off; the replaced read's entry when it posted a copy at this
    head; else tribunal_worker.shadow's, the copy's task id or None and the
    reason. A failure is logged as the entry's error and never stops the read."""
    if not proj.tribunal_shadow:
        return {}
    kept = (old or {}).get("tribunal_shadow") or {}
    if kept.get("task_id"):
        return {"tribunal_shadow": kept}
    try:
        from tasks import tribunal_worker
        entry = tribunal_worker.shadow(board, proj.name, number, record["task_id"])
    except Exception as exc:  # noqa: BLE001
        entry = {"task_id": None, "error": f"{type(exc).__name__}: {exc}"}
        log.warning("#%s: no tribunal shadow copy: %s", number, entry["error"])
    return {"tribunal_shadow": {**entry, "checked_utc": _now()}}


def _shadow_copies(board: Board, proj: Project, number: int, record: dict,
                   old: Optional[dict]) -> dict:
    """The record's shadow_copies (ADR-0056), one entry per worker pattern in
    the project's shadow_readers: the replaced read's entry when it posted a
    copy at this head, else tribunal_worker.copy's, with its post time. A
    failure is logged as the entry's error and never stops the read."""
    if not proj.shadow_readers:
        return {}
    kept = {e["pattern"]: e for e in (old or {}).get("shadow_copies") or [] if e.get("task_id")}
    out = []
    for pattern in proj.shadow_readers:
        if pattern in kept:
            out.append(kept[pattern])
            continue
        try:
            from tasks import tribunal_worker
            entry = tribunal_worker.copy(board, proj.name, number, record["task_id"], pattern)
        except Exception as exc:  # noqa: BLE001
            entry = {"task_id": None, "error": f"{type(exc).__name__}: {exc}"}
            log.warning("#%s: no shadow copy for %s: %s", number, pattern, entry["error"])
        now = _now()
        out.append({"pattern": pattern, **entry, "checked_utc": now,
                    **({"posted_utc": now} if entry["task_id"] else {})})
    return {"shadow_copies": out}


def _author_replies(gh: GitHub, number: int, pull: dict, records: List[dict],
                    head: str) -> List[dict]:
    """The author's replies on the pull request, once a review at another head
    was posted; none before."""
    if not pull.get("author") or not any(r.get("review") and r["head"] != head
                                         for r in records):
        return []
    return gh.replies(number, pull["author"])


def _delta_replies(proj: Project, records: List[dict], record: dict,
                   replies: List[dict]) -> dict:
    """A delta read's payload replies: those since its last reviewed head
    (pr_answers.for_delta), kept on the record by id; none for a full read."""
    last = next((r for r in records if record.get("read") == "delta"
                 and r["head"] == record["delta_from"] and r.get("review")), None)
    if last is None:
        return {}
    sent, left = pr_answers.for_delta(proj, last, replies)
    if left:
        record["replies_left_out"] = left
    if not sent:
        return {}
    record["replies"] = [r["id"] for r in sent]
    return {"replies": [{k: r[k] for k in ("author", "created_utc", "text")} for r in sent]}


def unanswered(board: Board, proj: Project, record: dict) -> Optional[str]:
    """Why a done read with no review yet would post a COMMENT that is no
    approval, because its answer cannot be trusted (a blocker's check gave no
    verdict, a quote was not checked, a changed file was left unnamed, no sign
    the diff was read), else None; a failed read is not this, and nothing is posted."""
    raw = pr_pair.view(board, proj, record)
    if raw["state"] != DONE or record.get("review"):
        return None
    labeled = bool(FULL_READ_LABELS.intersection(record.get("labels") or []))
    view, _ = pr_verify.apply(board, proj, record, raw, labeled, set())
    event, why = decide(view)
    return why if event == COMMENT else None


def fresh_used(earlier: List[dict]) -> int:
    """The fresh reads a head has used: an earlier read withdrawn by pr-watch for a pool hold (POOL_HELD) is not one."""
    return sum(1 for e in earlier if not str(e.get("why") or "").startswith(POOL_HELD))


def _earlier_reads(board: Board, proj: Project, record: dict) -> List[dict]:
    """The record's earlier reads with its own added, when its read failed or
    was withdrawn before any review, or is done but unanswered or its carry
    refused (ADR-0095), and the head has fresh reads left."""
    at = f"#{record['pr']} at {record['head'][:12]}"
    if record.get("over_cap") and record.get("review") and not record.get("task_id"):
        entry = {"task_id": None, "state": "not_reviewed", "why": "over the review cap",
                 "review": record["review"], "created_utc": record["created_utc"],
                 "replaced_utc": _now()}
        return list(record.get("earlier_reads") or []) + [entry]
    if record.get("review") or not record.get("task_id"):
        raise NotReplaced(f"{at} already has a review")
    view = {**board.peek(record["task_id"]), "state": pr_pair.state(board, record)}
    cannot = unanswered(board, proj, record) or (record.get("carry") or {}).get("refused")
    if view["state"] not in (FAILED, WITHDRAWN) and not cannot:
        raise NotReplaced(f"{at}: read {record['task_id']} is {view['state']}; only a failed, "
                        "withdrawn or unanswered read is replaced")
    earlier = list(record.get("earlier_reads") or [])
    if fresh_used(earlier) >= FRESH_READS:
        raise NotReplaced(f"{at} already had {FRESH_READS} fresh reads")
    why = cannot or view.get("failure") or (view.get("withdrawn") or {}).get("reason") or ""
    entry = {"task_id": record["task_id"], "state": view["state"], "why": why,
             "created_utc": record["created_utc"], "replaced_utc": _now()}
    if record.get("pair_task"):
        entry["pair_task"] = record["pair_task"]
    if record.get("group_tasks"):
        entry["group_tasks"] = record["group_tasks"]
    return earlier + [entry]


def _off_pool_reads(record: dict, worker: str) -> List[dict]:
    """The record's earlier reads with its own added, its posted review kept, when the
    worker who answered it is outside the pool on a safety pull request (pr_pool_read.off_pool);
    the replacing read is held for the pool, so a head is replaced so at most once."""
    if not record.get("task_id") or not record.get("review") or record.get("held_for"):
        raise NotReplaced(f"#{record['pr']} at {record['head'][:12]}: only a posted read "
                          "not held for the pool is replaced for its reader")
    entry = {"task_id": record["task_id"], "state": DONE,
             "why": f"read by {worker}, not a pool reader, on a safety pull request",
             "review": record["review"], "created_utc": record["created_utc"], "replaced_utc": _now()}
    return list(record.get("earlier_reads") or []) + [entry]


def _replaced(board: Board, old: dict, record: dict, earlier: List[dict]) -> None:
    """Carries the old read into the new record: its history, its worktree when
    the new read made none, and its side B withdrawn while open."""
    record["earlier_reads"] = earlier
    if old.get("worktree") and not old.get("worktree_removed_utc") and "worktree" not in record:
        record["worktree"] = old["worktree"]
    for other in filter(None, [old.get("pair_task"), *(old.get("group_tasks") or [])]):
        if board.peek(other)["state"] in (OPEN, CLAIMED):
            board.withdraw(other, f"read {old['task_id']} was {earlier[-1]['state']}; "
                                  f"{record['task_id']} replaces it")


def _checkout(proj: Project, number: int, head: str) -> Optional[Path]:
    """None when a checkout is at the head, else the worktree made for it."""
    try:
        proj.checkout(head)
        return None
    except ProjectError:
        pass
    try:
        return proj.add_worktree(head, WORKTREE.format(n=number, head=head[:12]))
    except ProjectError as exc:
        raise TaskError(str(exc)) from None


def prune_worktrees(board: Board, proj: Project) -> List[str]:
    """Removes each worktree pr-submit or a claim of its read made once the read
    is over (its review posted, or its task failed or withdrawn) and no open task
    is at its commit.
    One line per worktree removed or kept for a reason."""
    out, busy = [], None
    for path, record in pr_records(board, proj.github):
        if record.get("worktree_removed_utc"):
            continue
        try:
            tree = record.get("worktree") or next(filter(None, (
                board.claim_worktree(t) for t in (record.get("task_id"), record.get("pair_task"),
                                                   *(record.get("group_tasks") or []))
                if t)), None)
            state = pr_pair.state(board, record) if record.get("task_id") else None
        except TaskError:
            continue
        if not tree:
            continue
        if not record.get("review") and state not in (FAILED, WITHDRAWN):
            continue
        if busy is None:
            busy = {row["commit"] for s in (OPEN, CLAIMED) for row in board.list(s, 10 ** 6)}
        if record["head"][:12] in busy:
            continue
        try:
            gone = proj.remove_worktree(Path(tree), record["head"])
        except ProjectError as exc:
            out.append(f"kept {tree}: {exc}")
            continue
        record["worktree_removed_utc"] = _now()
        _save(path, record)
        out.append(f"removed {tree}" if gone else f"{tree} was already gone")
    return out


def _confirmations(board: Board, view: dict, confirmed: Dict[int, str]) -> List[Tuple[dict, str]]:
    unverified = {u["finding"]: u for u in (view.get("result") or {}).get("unverified", [])}
    out = []
    for finding, how in sorted(confirmed.items()):
        item = pr_rules.sent(board, view, unverified[finding]) if finding in unverified else None
        if item is None:
            raise TaskError(f"finding {finding} is not unverified in this read")
        if item.get("severity") != "concern":
            raise TaskError(f"finding {finding} was sent as a {item.get('severity')}; "
                            "only an unverified concern can be confirmed by hand")
        if not how.strip():
            raise TaskError(f"finding {finding}: say how it was checked")
        out.append((item, how.strip()))
    return out


def _label_holds(view: dict, labels: List[str], event: str, why: str, by_hand: bool = False,
                 delta: bool = False) -> Tuple[str, str, List[str]]:
    """A safety or abi approval held at COMMENT: while one of two first
    readers did not answer, or, unless read in full by hand (by_hand), the
    read was a delta with no full read merged in (ADR-0024) or a changed file
    was read in part. A concern goes to no owner: it is a follow-up row
    (ADR-0092). Only a blocker requests changes. Returns the event, why and
    the files read in part."""
    if event != APPROVE or not labels:
        return event, why, []
    named = ", ".join(labels)
    if view.get("one_side"):
        return COMMENT, (f"This pull request is labeled {named}, so it is approved "
                         "only when both first readers answered. This is not an approval."), []
    if delta and not by_hand and not view.get("full_read"):
        return COMMENT, (f"This pull request is labeled {named}, so a read of the "
                         "change since the last review does not approve it; a full read of "
                         "the change follows. This is not an approval."), [DELTA_WHOLE]
    in_part = _read_in_part(view)
    if in_part and not by_hand:
        return COMMENT, (f"This pull request is labeled {named}, so it is approved "
                         "only from a read of every changed file in full; the read shows "
                         f"{', '.join(in_part)} in part. This is not an approval."), in_part
    return event, why, []


def review(board: Board, project: str, number: int, gh: Optional[GitHub] = None, **kw) -> dict:
    """Posts the review of the pull request's head (_review). Run by hand, outside a pr-watch pass, the text a
    person released at the head passes the text check as in a pass, the head's record read as a pass reads it, so
    the same command posts it once released and reuses the fixed-words review the hold posted."""
    proj = github_project(board, project)
    gh = gh or GitHub(proj.github, host=proj.github_host)
    if post_text.in_pass():
        return _review(board, project, number, gh, **kw)
    head = _open_pull(gh, number)["head"]
    path = record_path(board, proj.github, number, head)
    shown = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else None
    with post_text.released(board.dir.parent, project, number, head, shown,
                            text_stand_in.keeper(board, proj.github, number)):
        return _review(board, project, number, gh, **kw)


def _review(board: Board, project: str, number: int, gh: GitHub,
            wait: float = 0, confirmed: Optional[Dict[int, str]] = None,
            comment: Optional[str] = None, require_checks: bool = False,
            refuted: Optional[Dict[int, str]] = None,
            reread: Optional[Tuple[str, List[Tuple[dict, dict]]]] = None,
            read_by_hand: Optional[Tuple[List[str], str]] = None, full_read: bool = False,
            hand_gate: bool = False) -> dict:
    """Posts the review of the pull request's head once its task is answered; before that, returns the task's state.
    Confirmed findings replace a COMMENT posted for them; refuted findings replace a COMMENT or a REQUEST_CHANGES, and
    those refuted earlier at the head stay refuted; a REQUEST_CHANGES stays posted unless a blocker was refuted. A
    blocker a hand check at the head refuted (pr_hand_check) is a concern; with hand_gate, a blocker with no hand check
    there posts nothing and the record comes back with it in hand_waiting. A re-read, its task and each (concern,
    refuting item), replaces either whatever the outcome (pr_reread). A full read by hand, (files or ["all"], how), kept
    at the head (pr_rules.hand_read), or with full_read the answer of the full read (pr_full_read), replaces the COMMENT
    of a safety or abi read in part; one by hand also lifts that of files the note left unnamed (ADR-0054). A comment
    reason turns an APPROVE into a COMMENT that states it, and never raises an event. With require_checks, an APPROVE
    waits within `wait` for every check to pass, raising NotGreen instead when one fails, is pending or none ran. An
    approval a resolution read carries (pr_carry.approval) skips the label holds."""
    if comment is not None and not comment.strip():
        raise TaskError("--comment needs the reason this is not an approval")
    until = time.monotonic() + wait
    proj = github_project(board, project)
    pull, path, record = _at_head(board, proj, gh, number)
    head = pull["head"]
    confirmed, refuted = job_guard.hand_inputs(confirmed, refuted, read_by_hand)
    again = pr_hosted.again(board, proj.github, record)
    if _review_posted(record) and not (confirmed or refuted or reread or read_by_hand or full_read or again):
        return record
    _check_replaces(record, number, head, bool(refuted or reread), again)
    if wait:
        pr_pair.wait(board, record, wait)
    raw = pr_pair.view(board, proj, record, board.get)
    labels = sorted(FULL_READ_LABELS.intersection(pull.get("labels") or []))
    view, rows = pr_verify.apply(board, proj, record, raw, bool(labels), set(confirmed))
    view, gone, kept = pr_rules.refutations(board, view, record, refuted, confirmed)
    pr_settled.settle(board, proj, gh, pull, record, view)
    before = record.get("release")
    view, rows, waits = pr_hand_check.gate(board, proj.github, record, view, rows, hand_gate,
                                           pr_verify.releaser(board, proj, record, pull, bool(labels), hand_gate))
    checked = _confirmations(board, raw, confirmed)
    hand, missing = pr_rules.hand_read(proj, record, view, read_by_hand)
    view, unnamed = pr_rules.lift_unnamed(view, hand)
    view, rows = pr_rules.concern_rows(view, rows)
    dropped = pr_rules.dropped(kept, reread)
    event, why = decide(view, set(confirmed) | set(refuted) | {c["finding"] for c, _ in dropped})
    if event is None or waits:
        return _not_posted(path, record, before, view, waits)
    if (checked or gone) and event != APPROVE and not reread:
        raise TaskError(f"the hand checks leave this review a {event}: {why}")
    carried = pr_carry.approval(board, gh, number, record) if event == APPROVE else []
    approving = event == APPROVE
    event, why, in_part = _label_holds(view, [] if carried else labels, event, why,
                                              bool(hand) and not missing, record.get("read") == "delta")
    if read_by_hand is not None:
        pr_rules.refuse_hand_read(bool(labels), view, event == APPROVE, event, why, unnamed)
    event, why, escalated = _escalated(board, proj.github, number, record,
                                       *_lowered(event, why, comment, pull["draft"] and approving))
    _known_readers(proj, number, view)
    note, why = _approval_note(gh, proj, number, head, event, why, until, require_checks, pull.get("base_ref"))
    show = _shower(proj, head)
    if record["review"] and not text_stand_in.unposted(record):
        record.setdefault("earlier", []).append(record["review"])
    record["worker"] = view.get("worker")
    extra = _extra_lines(board, proj, number, rows, show, hand, view, why) + carried
    standing = pr_rules.standing_items(view, gone + dropped, rows.get("unread_quotes") or [])
    event, body, hold = pr_open_items.gate(board, proj, gh, number, head, event, render(
        view, event, why, show, checked, gone, extra, reread, kept, moved=pr_moves.lines(record)),
        pr_open_items.pending(record, standing, rows, gone + dropped))
    record["review"] = _post_standing(gh, proj, number, head, event, body, standing, again or pr_hosted.marked(record))
    pr_open_items.keep(record["review"], hold)
    text_stand_in.replaced(record)
    pr_rules.keep_refuted(record, in_part, gone, reread, hand, kept)
    pr_rules.keep(board, record, view, rows, gone + dropped)
    pr_pair.settle(board, record, view)
    _note(record, note, escalated, labels)
    _save(path, record)
    return record


def _post_standing(gh: GitHub, proj: Project, number: int, head: str, event: str, body: str,
                   items: List[dict], restored: bool = False) -> dict:
    """Posts the review (_post); one the text check holds carries the items that stand after it (items), which its
    stand-in keeps as the posted review's record would (text_stand_in), under the rules the review step decides by."""
    try:
        return _post(gh, proj, number, head, event, body, restored, pr_rules.REVIEW_RULES)
    except post_text.TextHeld as held:
        held.items = items
        raise


def _review_posted(record: dict) -> bool:
    """Whether the record has a posted review, a stand-in for one that never posted (text_stand_in) being none."""
    return bool(record["review"]) and not text_stand_in.unposted(record)


def _check_replaces(record: dict, number: int, head: str, replaces_changes: bool, restored: bool) -> None:
    """Refuses to replace a posted review the call may not replace; a stand-in for a review that never posted
    (text_stand_in), or one standing on a stored pre-hc5 hosted demotion (restored), is no refusal."""
    replaces = (COMMENT, REQUEST_CHANGES) if replaces_changes else (COMMENT,)
    if _review_posted(record) and record["review"]["event"] not in replaces and not restored:
        raise TaskError(f"#{number} at {head[:12]} already has a {record['review']['event']} review")


def _not_posted(path: Path, record: dict, before: Optional[dict], view: dict, waits: List[dict]) -> dict:
    """The record of a review that posts nothing yet; a release entry the hand-check gate wrote is saved."""
    if waits and record.get("release") != before:
        _save(path, {**json.loads(path.read_text(encoding="utf-8")), "release": record["release"]})
    return {**record, "state": view["state"], **({"hand_waiting": waits} if waits else {})}


def _approval_note(gh: GitHub, proj: Project, number: int, head: str, event: str, why: str,
                   until: float, require_checks: bool, base_ref: Optional[str]) -> Tuple[str, str]:
    note = check_attribution(gh, proj, number) if event == APPROVE else ""
    if event == APPROVE and require_checks:
        passed = _green(gh, proj, head, until, base_ref).passed_text()
        why = passed[0].upper() + passed[1:] + "."
    return note, why


def _extra_lines(board: Board, proj: Project, number: int, rows: dict, show: Callable[[str], Optional[str]],
                 hand, view: dict, why: str) -> List[str]:
    rows["seen"] = pr_rules.last_followups(proj.github, [r for _, r in pr_records(board, proj.github, number)],
                                           proj.github_host)
    return (pr_verify.body_lines(rows, lambda f, q: line_of(show(f), q)) + pr_rules.hand_lines(hand)
            + pr_rules.unread_lines(view, why))


def _at_head(board: Board, proj: Project, gh: GitHub, number: int) -> Tuple[dict, Path, dict]:
    """The open pull request, and the path and record of the read at its head."""
    pull = _open_pull(gh, number)
    path = record_path(board, proj.github, number, pull["head"])
    if not path.is_file():
        raise TaskError(f"no read of #{number} at its head {pull['head'][:12]}: run pr-submit")
    return pull, path, pr_hosted.restored(json.loads(path.read_text(encoding="utf-8")))


def draft_clean(review: Optional[dict]) -> bool:
    """Whether the review is the COMMENT a draft's would-be APPROVE became."""
    return bool(review) and review["event"] == COMMENT and DRAFT_REASON in review["body"]


def _lowered(event: str, why: str, comment: Optional[str],
             draft: bool = False) -> Tuple[str, str]:
    """A comment reason turns an APPROVE into a COMMENT that states it; a draft gets no APPROVE. A draft
    whose read would have approved (draft), a safety or abi label's hold on it included, states the reason
    too, so a label-held draft with no blocker is as clean as any (pr_ready.step)."""
    if comment is None and draft and event in (APPROVE, COMMENT):
        comment = DRAFT_REASON
    if comment is None:
        return event, why
    return (COMMENT if event == APPROVE else event,
            f"{why} Not an approval: {comment.strip()}".strip())


def _escalated(board: Board, repo: str, number: int, record: dict, event: str,
               why: str) -> Tuple[str, str, Optional[List[str]]]:
    """A REQUEST_CHANGES after MAX_ROUNDS rounds becomes a COMMENT for the
    owner (pr_escalate), with the rounds it rests on."""
    if event != REQUEST_CHANGES:
        return event, why, None
    heads = pr_escalate.escalates([r for _, r in pr_records(board, repo, number)], record)
    if heads is None:
        return event, why, None
    return COMMENT, f"{pr_escalate.why(heads)} {why}".strip(), heads


def _shower(proj: Project, head: str) -> Callable[[str], Optional[str]]:
    def show(file: str) -> Optional[str]:
        try:
            return proj.show(head, file)
        except ProjectError:
            return None
    return show


def _known_readers(proj: Project, number: int, view: dict) -> None:
    for worker in pr_pair.workers(view):
        if proj.workers and worker not in proj.workers:
            raise TaskError(f"#{number} was read by {worker or 'no worker'}, not one of "
                            f"{proj.name}'s workers in projects.json; nothing was posted")


def _note(record: dict, note: str, escalated: Optional[List[str]] = None,
          labels: Sequence[str] = ()) -> None:
    if labels:
        record["review"]["labels"] = list(labels)
    if escalated is not None:
        record["review"]["escalated"] = {"rounds": escalated}
    if note:
        record["attribution_note"] = note
    else:
        record.pop("attribution_note", None)


def _green(gh: GitHub, proj: Project, head: str, until: float, base_ref: Optional[str]) -> Checks:
    """The head's checks once all passed, polling until a deadline; NotGreen
    as soon as one fails, or at the deadline while any is pending or none ran;
    one the project's advisory_checks excuses apart (pr_head_checks)."""
    while True:
        checks = pr_head_checks.read(gh, proj, head, base_ref)
        if checks.green:
            return checks
        if checks.failed or time.monotonic() >= until:
            raise NotGreen(head, checks)
        time.sleep(min(CHECKS_POLL_S, max(0.0, until - time.monotonic())))
