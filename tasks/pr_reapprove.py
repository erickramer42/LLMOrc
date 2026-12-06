"""Re-approval of a new head from an approval at an earlier one, with no new read (ADR-0013)."""

from typing import List, Optional, Tuple

from tasks import pr_pair, pr_rules
from tasks.board import Board, TaskError, _now
from tasks.pr_github import GitHub, NotGreen
from tasks.pr_review import (APPROVE, FULL_READ_LABELS, _note, _open_pull, _post, _save,
                             check_attribution, github_project, pr_records, record_path)
from tasks.projects import Project, ProjectError


class NotEligible(TaskError):
    """A head that pr-reapprove does not cover: it needs a full read."""


def _posted(board: Board, repo: str, number: int) -> List[dict]:
    """This pull request's records with a posted review, latest first."""
    return sorted((r for _, r in pr_records(board, repo, number) if r.get("review")),
                  key=lambda r: r["review"]["posted_utc"], reverse=True)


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


def reapprove(board: Board, project: str, number: int, gh: Optional[GitHub] = None) -> dict:
    """Approves a new head whose commits since an approved head change only the
    files that approval's concerns name, or only merge main in, with every check
    at the head passed (ADR-0013); anything else needs a full read from pr-submit."""
    proj = github_project(board, project)
    gh = gh or GitHub(proj.github)
    pull = _open_pull(gh, number)
    labels = sorted(FULL_READ_LABELS.intersection(pull.get("labels") or []))
    if labels:
        raise NotEligible(f"#{number} is labeled {', '.join(labels)}: "
                          "run pr-submit for a full read")
    path = record_path(board, proj.github, number, pull["head"])
    if path.is_file():
        raise TaskError(f"#{number} at {pull['head'][:12]} already has a record: {path.name}")
    try:
        head = proj.resolve(pull["head"])
        prior = _fix_base(proj, _posted(board, proj.github, number), head)
        commits = int(proj.git("rev-list", "--count", f"{prior['head']}..{head}").strip())
        changed = sorted(n for n in proj.git("diff", "-z", "--name-only", prior["head"], head)
                         .split("\0") if n)
    except ProjectError as exc:
        raise TaskError(f"{exc}; fetch the pull request's head into the clone") from None
    files = _concern_files(board, proj, prior)
    outside = [n for n in changed if n not in files]
    base, gone = prior["base"], None
    if not commits or outside:
        try:
            base, gone = _same_change(proj, prior, head, proj.resolve(pull["base"]))
        except (TaskError, ProjectError) as exc:
            raise NotEligible(f"the commits since {prior['head'][:12]} change files no concern "
                              f"names: {', '.join(outside) or 'none changed'}, and {exc}; "
                              "run pr-submit") from None
    note = check_attribution(gh, proj, number)
    got = gh.checks(head, proj.unrun_cancels)
    if not got.green:
        raise NotGreen(head, got)
    checks = got.passed_text()
    if gone is None:
        body = (f"Re-approved {head[:12]}: the {commits} commits since the approval at "
                f"{prior['head'][:12]} change only {', '.join(changed)}, files that approval's "
                f"concerns name, and {checks}. This is not a full read: the commits are "
                "taken to address those concerns.")
    else:
        body = (f"Re-approved {head[:12]}: it merges main into the approval at "
                f"{prior['head'][:12]}, its change against main is byte-identical to the "
                f"approved one apart from files main deleted ({', '.join(gone) or 'none'}), "
                f"and {checks}. This is not a full read of the merged tree.")
    record = {"repo": proj.github, "pr": number, "head": head, "base": base,
              "created_utc": _now(), "task_id": None, "reapproved_from": prior["head"],
              "concern_files": files, "review": _post(gh, proj, number, head, APPROVE, body)}
    _note(record, note)
    _save(path, record)
    return record
