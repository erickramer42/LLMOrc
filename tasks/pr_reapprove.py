"""Re-approval of a new head from an approval at an earlier one, with no new read (ADR-0013) or with a read of a merge's conflict resolution alone (ADR-0095)."""

import contextlib
import json
from pathlib import Path
from typing import Callable, List, Optional, Tuple

from tasks import (
    kinds,
    pr_carry,
    pr_head_checks,
    pr_hosted,
    pr_intent,
    pr_moves,
    pr_open_items,
    pr_pair,
    pr_patch_id,
    pr_route,
    pr_rules,
    pr_settled,
    text_stand_in,
)
from tasks.board import Board, TaskError, _now
from tasks.pr_github import GitHub, NotGreen
from tasks.pr_review import (
    APPROVE,
    FULL_READ_LABELS,
    QUESTION,
    _checkout,
    _note,
    _open_pull,
    _post,
    _save,
    check_attribution,
    github_project,
    pr_records,
    record_path,
)
from tasks.projects import Project, ProjectError


class NotEligible(TaskError):
    """A head that pr-reapprove does not cover: it needs a full read."""


class Resolution(NotEligible):
    """An approval that carries once a read of the head merge's conflict
    resolution holds no blocker (ADR-0095): submit_resolution posts it."""

    def __init__(self, prior: dict, carry: pr_carry.Carry):
        super().__init__(f"the merge at {carry.merges[0][:12]} after the approval at "
                         f"{prior['head'][:12]} resolved conflicts in "
                         f"{', '.join(carry.resolved)}: pr-watch posts the read of its resolution")
        self.prior, self.carry = prior, carry


def _posted(board: Board, repo: str, number: int) -> List[dict]:
    """This pull request's records with a posted review, latest first, a review held for its text read in place of
    the posted one (text_stand_in.as_posted), so an approval never carries past it."""
    shown = (text_stand_in.as_posted(r) for _, r in pr_records(board, repo, number))
    return sorted((r for r in shown if r.get("review")), key=lambda r: r["review"]["posted_utc"], reverse=True)


def _concern_files(board: Board, proj: Project, record: dict) -> List[str]:
    if not record.get("task_id"):
        return list(record.get("concern_files") or [])
    view = pr_pair.view(board, proj, record, board.get)
    result = view.get("result") or {}
    gone = {r["finding"] for r in (record.get("review") or {}).get("refuted") or []}
    files = {c["file"] for c in result.get("concerns", []) if c["finding"] not in gone}
    for u in result.get("unverified", []):
        item = pr_rules.sent(board, view, u) if u["finding"] not in gone else None
        files.update([item["file"]] if item else [])
    return sorted(files)


def _fix_base(proj: Project, posted: List[dict], head: str) -> dict:
    """The review at the nearest earlier head the new head descends from (by
    commits, the latest posted on a tie), when it is an APPROVE."""
    behind = []
    for record in posted:
        try:
            if proj.git("merge-base", record["head"], head).strip() != record["head"]:
                continue
            behind.append((int(proj.git("rev-list", "--count", f"{record['head']}..{head}")),
                           record))
        except ProjectError:
            continue
    if not behind:
        raise NotEligible("no approval at an earlier head that the new head descends from: "
                          "run pr-submit")
    record = min(behind, key=lambda b: b[0])[1]
    if record["review"]["event"] != APPROVE:
        raise NotEligible(f"the latest review this head descends from, at {record['head'][:12]}, "
                          f"is a {record['review']['event']}: run pr-submit")
    if record["review"].get("text_held"):
        raise NotEligible(f"the APPROVE at {record['head'][:12]} never posted, its text held for a person: "
                          "run pr-submit")
    return record


def _same_change(proj: Project, prior: dict, head: str, main: str) -> Tuple[str, List[str]]:
    """The head's merge base with main and the paths main deleted, when the change
    against that base is byte for byte the approved one apart from those paths."""
    base = proj.git("merge-base", main, head).strip()
    gone = [n for n in proj.git("diff", "-z", "--name-only", "--diff-filter=D", prior["base"], base)
            .split("\0") if n]
    spec = ["--", "."] + [f":(exclude,literal){n}" for n in gone]
    old = proj.git("diff", "--no-color", "--no-ext-diff", prior["base"], prior["head"], *spec)
    new = proj.git("diff", "--no-color", "--no-ext-diff", base, head, *spec)
    if not old or old != new:
        raise TaskError("the change against main differs from the approved one")
    return base, gone


def delta_since_approval(board: Board, proj: Project, number: int, pull: dict) -> Optional[dict]:
    """The plan fields of a delta read from the approval the pull request's last
    posted review gave an ancestor of the head, a merge from the base counted
    as its merge-resolution hunks (the approved head merged with the head's
    merge base with the base branch is what the delta runs from); None when
    the last review is no such approval or the change since it passes the
    plan's size line (FULL_LINES, half the pull request's lines), or the
    approval is unsettled (pr_hosted.unsettled) or predates the review rules
    (pr_rules.stale_rules), so the plan decides."""
    try:
        head = proj.resolve(pull["head"])
        posted = _posted(board, proj.github, number)
        prior = posted[0] if posted else None
        if (not prior or prior["review"]["event"] != APPROVE or prior["head"] == head
                or pr_hosted.unsettled(prior) or pr_rules.stale_rules(prior)
                or proj.git("merge-base", prior["head"], head).strip() != prior["head"]):
            return None
        base = proj.git("merge-base", proj.resolve(pull["base"]), head).strip()
        auto = pr_carry.merged_with(proj, prior["head"], base)
        text, _, lines, _ = proj.diff(auto, head)
        if (not text.strip() or lines > pr_rules.FULL_LINES
                or 2 * lines > proj.diff(base, head)[2] > 0):
            return None
    except (ProjectError, pr_carry.NoCarry):
        return None
    return {"read": "delta", "delta_from": auto,
            "earlier_findings": [pr_rules.standing_item(f) for f in prior.get("standing") or []]}


def _fixes(proj: Project, prior: dict, head: str, pull: dict, files: List[str]
           ) -> Tuple[Optional[Callable[[str], str]], dict, str]:
    """The body maker and record fields when the commits since the approval,
    none a merge, change only its concern files, or they only merge main in
    (ADR-0013), else None and why not."""
    try:
        commits = int(proj.git("rev-list", "--count", f"{prior['head']}..{head}").strip())
        merges = proj.git("rev-list", "--merges", f"{prior['head']}..{head}").strip()
        changed = sorted(n for n in proj.git("diff", "-z", "--name-only", prior["head"], head)
                         .split("\0") if n)
    except ProjectError as exc:
        raise TaskError(f"{exc}; fetch the pull request's head into the clone") from None
    outside = [n for n in changed if n not in files]
    if commits and not outside and not merges:
        return (lambda checks: (
            f"Re-approved {head[:12]}: the {commits} commits since the approval at "
            f"{prior['head'][:12]} change only {', '.join(changed)}, files that approval's "
            f"concerns name, and {checks}. This is not a full read: the commits are "
            "taken to address those concerns."), {"base": prior["base"]}, "")
    try:
        base, gone = _same_change(proj, prior, head, proj.resolve(pull["base"]))
    except (TaskError, ProjectError) as exc:
        return None, {}, (f"the commits since {prior['head'][:12]} change files no concern "
                          f"names: {', '.join(outside) or 'none changed'}, and {exc}")
    return (lambda checks: (
        f"Re-approved {head[:12]}: it merges main into the approval at "
        f"{prior['head'][:12]}, its change against main is byte-identical to the "
        f"approved one apart from files main deleted ({', '.join(gone) or 'none'}), "
        f"and {checks}. This is not a full read of the merged tree."), {"base": base}, "")


def _carried(board: Board, gh: GitHub, proj: Project, number: int, prior: dict, head: str,
             pull: dict, why_not: str) -> Tuple[Callable[[str], str], dict]:
    """The body maker and record fields of an approval carried across merges
    of main (ADR-0095); Resolution when it waits on a read of the head
    merge's resolution, NotEligible when it does not carry."""
    try:
        main = proj.resolve(pull["base"])
        carry = pr_carry.plan(proj, prior["head"], head, main)
        base = proj.git("merge-base", main, head).strip()
    except (pr_carry.NoCarry, ProjectError) as exc:
        raise NotEligible(f"{why_not}, and the approval does not carry: {exc}; "
                          "run pr-submit") from None
    refused = pr_carry.refusal(board, gh, proj.github, number, prior["head"])
    if refused:
        raise NotEligible(f"{why_not}, and the approval does not carry: {refused}; run pr-submit")
    if carry.rule == pr_carry.RESOLUTION:
        raise Resolution(prior, carry)
    parts = ([f"{len(carry.merges)} merges whose git show --remerge-diff names no file "
              f"outside {', '.join(proj.carry_paths)}"] if carry.merges else [])
    parts += [f"changes to {', '.join(carry.paths)} alone"] if carry.paths else []
    why = " and ".join(parts) or "commits that change no file"
    return (lambda checks: (
        f"Re-approved {head[:12]}: the approval at {prior['head'][:12]} carries, as the "
        f"commits since it that main lacks are {why}, and {checks}. This is not a full read "
        "of the merged tree."),
        {"base": base, "carried": {"rule": carry.rule, "merges": carry.merges,
                                   "paths": carry.paths}})


def _rebased(board: Board, gh: GitHub, proj: Project, number: int, prior: dict, head: str,
             base: str, patch_id: str) -> Tuple[Callable[[str], str], dict]:
    """The body maker and record fields of an approval carried to a rebased
    head with the approved head's patch-id (ADR-0095), NotEligible when
    GitHub's reviews at the approved head contest it."""
    refused = pr_carry.refusal(board, gh, proj.github, number, prior["head"])
    if refused:
        raise NotEligible(f"the approval at {prior['head'][:12]} has the same patch-id, and "
                          f"does not carry: {refused}; run pr-submit")
    return (lambda checks: (
        f"Re-approved {head[:12]}: the approval at {prior['head'][:12]} carries, as git "
        f"patch-id --stable over the change against main is the same at both heads "
        f"({patch_id[:12]}), and {checks}. This is not a full read of the rebased tree."),
        {"base": base, "carried": {"rule": pr_patch_id.PATCH_ID, "from": prior["head"],
                                   "patch_id": patch_id}})


def _same(board: Board, proj: Project, number: int, pull: dict, head: str
          ) -> Optional[Tuple[dict, str, str]]:
    """The earlier reviewed record with head's patch-id, that patch-id and
    head's merge base with the base branch, or None; None too for an approval
    head descends from, which the fix and merge routes carry with their own
    evidence."""
    try:
        main = proj.resolve(pull["base"])
        found = pr_patch_id.match(board, proj, proj.github, number, head, main)
        if not found:
            return None
        if found[0]["review"]["event"] == APPROVE:
            try:
                proj.git("merge-base", "--is-ancestor", found[0]["head"], head)
                return None
            except ProjectError:
                pass
        return (*found, proj.git("merge-base", main, head).strip())
    except ProjectError:
        return None


def reapprove(board: Board, project: str, number: int, gh: Optional[GitHub] = None) -> dict:
    """Approves a new head from an APPROVE at an earlier head it descends
    from, with every check at the head passed: when the commits since change
    only that approval's concern files or only merge main in (ADR-0013), or,
    on a labeled pull request too, the approval carries across merges of main
    (ADR-0095). A head with the patch-id of an earlier reviewed head, a
    rebase, takes that head's review: an approval re-posted at it, any other
    review kept in a record with no read (ADR-0095). Resolution when the carry
    waits on a read of the head merge's conflict resolution; anything else,
    an unsettled review of any event (pr_hosted.unsettled) included, needs a full read
    from pr-submit."""
    proj = github_project(board, project)
    gh = gh or GitHub(proj.github, host=proj.github_host)
    pull = _open_pull(gh, number)
    if pull["draft"]:
        raise NotEligible(f"#{number} is a draft, which gets no approval")
    labels = sorted(FULL_READ_LABELS.intersection(pull.get("labels") or []))
    path = record_path(board, proj.github, number, pull["head"])
    stale = _unposted(path)
    try:
        head = proj.resolve(pull["head"])
        same = _same(board, proj, number, pull, head)
        prior = same[0] if same else _fix_base(proj, _posted(board, proj.github, number), head)
    except ProjectError as exc:
        raise TaskError(f"{exc}; fetch the pull request's head into the clone") from None
    if pr_hosted.unsettled(prior):
        raise NotEligible(f"the review at {prior['head'][:12]} stands on a blocker a hosted "
                          "answer demoted or a blocker it holds: run pr-submit")
    if pr_rules.stale_rules(prior):
        raise NotEligible(f"the review at {prior['head'][:12]} predates review rules r{pr_rules.SETTLED_RULES}: "
                          "run pr-submit")
    if same and same[0]["review"]["event"] != APPROVE:
        kept = pr_patch_id.keep(board, proj, gh, number, head, same[2], prior, same[1])
        if kept:
            return kept
        raise NotEligible(f"the review at {prior['head'][:12]} no longer stands: run pr-submit")
    files = _concern_files(board, proj, prior)
    if same:
        say, fields = _rebased(board, gh, proj, number, prior, head, same[2], same[1])
    else:
        say, fields, why_not = (None, {}, f"#{number} is labeled {', '.join(labels)}"
                                ) if labels else _fixes(proj, prior, head, pull, files)
        if say is None:
            say, fields = _carried(board, gh, proj, number, prior, head, pull, why_not)
    held = pr_open_items.refusal(board, proj, gh, number, head)
    if held:
        raise NotEligible(f"no approval carries to {head[:12]}: {held}")
    note = check_attribution(gh, proj, number)
    got = pr_head_checks.read(gh, proj, head, pull.get("base_ref"))
    if not got.green:
        raise NotGreen(head, got)
    record = {"repo": proj.github, "pr": number, "head": head, **fields,
              "route": pr_route.of_head(board, proj, pull["base"], head, pull["labels"],
                                        read=False),
              "created_utc": _now(), "task_id": None, "reapproved_from": prior["head"],
              "concern_files": files,
              "review": {**_post(gh, proj, number, head, APPROVE, say(got.passed_text()),
                                 rules=str(prior["review"].get("review_rules") or "")),
                         **pr_rules.rules_of(prior["review"]), **pr_rules.GATED}}
    _note(record, note)
    if stale:
        record["replaced_read"] = stale.get("task_id")
    _save(path, record)
    if stale:
        _retire(board, stale, number, head)
    return record


def _unposted(path: Path) -> Optional[dict]:
    """The record at the head when it holds a read with no posted review, which a carried approval replaces;
    TaskError when a review is posted there."""
    if not path.is_file():
        return None
    record = json.loads(path.read_text(encoding="utf-8"))
    if record.get("review"):
        raise TaskError(f"#{record['pr']} at {record['head'][:12]} already has a record: {path.name}")
    return record


def _retire(board: Board, stale: dict, number: int, head: str) -> None:
    ids = [stale.get("task_id"), stale.get("pair_task"), *(stale.get("group_tasks") or []),
           (stale.get("full_read") or {}).get("task_id"),
           *(c["task_id"] for c in (stale.get("checks") or {}).get("items", []))]
    for task_id in ids:
        if task_id:
            with contextlib.suppress(TaskError):
                board.withdraw(task_id, f"#{number} at {head[:12]} carries an approval: re-approved with no read")


def submit_resolution(board: Board, project: str, number: int, gh: GitHub,
                      found: "Resolution") -> dict:
    """Posts the read of only the head merge's conflict resolution, ahead of
    the other reads: a delta from git's own merge of its parents, with the
    findings that stood at the approval (ADR-0095)."""
    proj = github_project(board, project)
    pull = _open_pull(gh, number)
    path = record_path(board, proj.github, number, pull["head"])
    if path.is_file():
        raise TaskError(f"#{number} at {pull['head'][:12]} already has a record: {path.name}")
    head, prior = proj.resolve(pull["head"]), found.prior
    auto = pr_carry.merged(proj, head)
    records = [r for _, r in pr_records(board, proj.github, number)]
    earlier = [{k: f[k] for k in pr_rules.STANDING_KEYS} for f in prior.get("standing") or []]
    record = {"repo": proj.github, "pr": number, "head": head,
              "base": proj.git("merge-base", proj.resolve(pull["base"]), head).strip(),
              "labels": pull["labels"], "created_utc": _now(), "task_id": None, "review": None,
              **({"design_intent": pull["intent"]} if pull.get("intent") else {}),
              "read": "delta", "round": len([r for r in records if r.get("task_id")]) + 1,
              "delta_from": auto, "earlier_findings": earlier,
              "carry": {"from": prior["head"], "merges": found.carry.merges,
                        "resolved": found.carry.resolved},
              **pr_rules.carried(records, head),
              **pr_settled.carried(board, proj.github, number, head)}
    cut = pr_moves.over_cap(proj, auto, head)
    record["route"] = pr_route.of_head(board, proj, record["base"], head, pull["labels"])
    made = _checkout(proj, number, head)
    try:
        out = board.submit(kinds.LARGE_DIFF_READ, proj.name, head,
                           {"base": auto, "files": pr_settled.rule_files(proj, record),
                            "question": pr_intent.question(QUESTION, number, record.get("design_intent"),
                                                          pr_intent.decided(proj, record)),
                            "earlier": earlier,
                            **({"moves": cut["payload"]} if cut else {})},
                           caller=f"pr-{number}", ahead=True)
    except TaskError:
        if made:
            proj.remove_worktree(made, head)
        raise
    record["task_id"] = out["task_id"]
    if cut:
        record["moves"] = cut["record"]
    record.update({"worktree": str(made)} if made else {})
    _save(path, record)
    return record
