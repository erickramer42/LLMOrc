"""Cold reads of the commits merged to a project's main line (ADR-0080): one board read per merge through the pool's side route under its own day cap, a record per merge and a dated digest; never posts to GitHub."""

import contextlib
import json
import subprocess
from datetime import datetime, timedelta
from pathlib import Path
from typing import Callable, List, NamedTuple, Optional, Tuple

from tasks import kinds, pool_budget, pr_escapes, pr_moves, pr_review, pr_service, worker_pool
from tasks.board import DONE, Board, TaskError, _now
from tasks.projects import Project, ProjectError

VERSION = "mr1"
CALLER = "merge-review"
WORKER_PREFIX = "merge-review-"
REF = "origin/main"
WINDOW_HOURS = 24
QUESTION = "Commit {sha} on {ref}{pr}. Report the defects this change brings in."
WORKTREE = "merge-review-{sha}"
SEP = "\x1f"
MIN_QUOTE_CHARS = 8
READ_BEFORE, NOT_READ, CAPPED, WOULD_READ, ERROR = (
    "read before", "not read", "cap reached", "would read", "error")


class Merge(NamedTuple):
    sha: str
    parent: str
    committed: str
    subject: str
    pr: Optional[int]


def merges(proj: Project, ref: str, since: datetime) -> List[Merge]:
    """The commits on the ref's first-parent line committed at or after since,
    oldest first, each with its first parent and the pull request its subject
    names (pr_escapes); a root commit is left out."""
    text = proj.git("log", "--first-parent", "--reverse", f"--since={since.isoformat()}",
                    f"--format=%H{SEP}%P{SEP}%cI{SEP}%s", ref)
    out = []
    for line in text.splitlines():
        sha, parents, when, subject = (line.split(SEP, 3) + ["", "", ""])[:4]
        if not parents.split():
            continue
        m = pr_escapes.MERGED.match(subject) or pr_escapes.SQUASHED.fullmatch(subject)
        out.append(Merge(sha, parents.split()[0], when, subject, int(m.group(1)) if m else None))
    return out


def route_spec(board: Board, project: str) -> pool_budget.PoolSpec:
    """The pool's side route (ADR-0077) as merge-review reads through it: its
    command, model and prices, under pool.merge_review's own day cap; raises
    ProjectError naming the fix."""
    entry = pool_budget.pool_entry(board, project)
    side = pool_budget.route(project, entry)
    if side is None:
        raise ProjectError(f"project {project!r}: merge-review reads through "
                           f"pool.{pool_budget.ROUTE_KEY}; add it (ADR-0077)")
    return pool_budget.PoolSpec(side.command, side.model, side.model, (), WORKER_PREFIX,
                                pool_budget.Limits(pool_budget.merge_cap(project, entry), 0.0),
                                prices=side.prices, estimate_from_prompt=True,
                                max_output_tokens=side.max_output_tokens)


def folder(board: Board) -> Path:
    return board.dir.parent / "merge_reviews"


def record_path(board: Board, repo: str, sha: str) -> Path:
    return folder(board) / f"{repo.replace('/', '__')}_{sha[:12]}.json"


def digest_path(board: Board, project: str, day: str) -> Path:
    return folder(board) / f"{project}_digest_{day}.txt"


def lock_path(board: Board, project: str) -> Path:
    return pool_budget.folder(board) / f"{project}.merge_review.lock"


def question(merge: Merge, ref: str) -> str:
    return QUESTION.format(sha=merge.sha[:12], ref=ref,
                           pr=f", pull request #{merge.pr}" if merge.pr else "")


def _checkout(proj: Project, sha: str) -> Optional[Path]:
    """None when a checkout is at the commit, else the worktree made for it."""
    try:
        proj.checkout(sha)
        return None
    except ProjectError:
        return proj.add_worktree(sha, WORKTREE.format(sha=sha[:12]))


def read_merge(board: Board, proj: Project, spec: pool_budget.PoolSpec, merge: Merge, ref: str,
               run: Callable, timeout: float, cut: Optional[dict] = None
               ) -> Tuple[dict, List[str]]:
    """One merge's large diff read from its first parent, cut to its unmatched lines when a
    moves plan (pr_moves.plan) is given, held for the route's workers and answered by
    worker_pool.read_one; withdrawn when it ends with no answer, and the worktree made for it
    removed. Returns the read and a line per worktree kept."""
    made, kept = _checkout(proj, merge.sha), []
    try:
        payload = {"base": merge.parent, "files": [], "question": question(merge, ref),
                   **({"moves": cut["payload"]} if cut else {})}
        task_id = board.submit(kinds.LARGE_DIFF_READ, proj.name, merge.sha, payload,
                               caller=CALLER, workers=[spec.prefix + "*"])["task_id"]
        got = worker_pool.read_one(board, proj.name, spec,
                                   {"task_id": task_id, "poster": CALLER, "side": None,
                                    "commit": merge.sha},
                                   spec.strong, run, timeout)
        if got["outcome"] in ("error", "skipped"):
            with contextlib.suppress(TaskError):
                board.withdraw(task_id, f"{CALLER}: {got['why']}")
    finally:
        if made:
            try:
                proj.remove_worktree(made, merge.sha)
            except ProjectError as exc:
                kept.append(f"kept {made}: {exc}")
    return got, kept


def findings(view: dict, show: Callable[[str], Optional[str]]) -> List[dict]:
    """The read's checked blockers and concerns, each with the line its quote
    starts on at the merge; an unverified item is not a finding."""
    result = view.get("result") or {}
    return [{"severity": i["severity"], "file": i["file"],
             "line": pr_review.line_of(show(i["file"]), i["quote"]), "quote": i["quote"],
             "claim": i["claim"]}
            for i in (result.get("blockers") or []) + (result.get("concerns") or [])]


def reviewed(board: Board, repo: str, pr: Optional[int]) -> Optional[List[dict]]:
    """The checked findings of every read on the pull request's own review
    records, each with its task; None when no record of it is kept."""
    records = [r for _, r in pr_review.pr_records(board, repo, pr)] if pr else []
    if not records:
        return None
    out = []
    for rec in records:
        for task_id in filter(None, (rec.get("task_id"), rec.get("pair_task"),
                                     *(rec.get("group_tasks") or []))):
            try:
                result = board.peek(task_id).get("result") or {}
            except TaskError:
                continue
            out += [{**i, "task_id": task_id}
                    for i in (result.get("blockers") or []) + (result.get("concerns") or [])]
    return out


def _quote_lines(quote: str) -> set:
    lines = (" ".join(line.split()) for line in str(quote).splitlines())
    return {line for line in lines if len(line.replace(" ", "")) >= MIN_QUOTE_CHARS}


def _same_file(a: str, b: str) -> bool:
    a, b = a.strip().strip("/"), b.strip().strip("/")
    return a == b or a.endswith("/" + b) or b.endswith("/" + a)


def named_in(finding: dict, prior: Optional[List[dict]]) -> Optional[List[str]]:
    """The review reads whose finding quotes a line of this one's quote in the
    same file, whitespace collapsed; None when the pull request has no record."""
    if prior is None:
        return None
    want = _quote_lines(finding["quote"])
    return sorted({p["task_id"] for p in prior
                   if _same_file(str(p.get("file") or ""), finding["file"])
                   and want & _quote_lines(p.get("quote") or "")})


def _base(project: str, repo: str, ref: str, merge: Merge) -> dict:
    return {"version": VERSION, "project": project, "repo": repo, "ref": ref, "sha": merge.sha,
            "parent": merge.parent, "subject": merge.subject, "pr": merge.pr,
            "committed": merge.committed}


def _cost(got: dict) -> float:
    return round(sum(c["total_cost_usd"] for c in got.get("calls") or []), 4)


def _answered(board: Board, proj: Project, merge: Merge, ref: str, got: dict) -> dict:
    """The record of a done read: its findings, each with the review reads of
    its pull request that named it."""
    view = board.peek(got["task_id"])
    prior = reviewed(board, proj.github, merge.pr)

    def show(path: str) -> Optional[str]:
        try:
            return proj.show(merge.sha, path)
        except ProjectError:
            return None
    found = [{**f, "named_in": named_in(f, prior)} for f in findings(view, show)]
    result = view.get("result") or {}
    return {**_base(proj.name, proj.github, ref, merge), "outcome": DONE, "read_utc": _now(),
            "task_id": got["task_id"], "model": got.get("model"), "cost_usd": _cost(got),
            "estimated": any(c.get("estimated") for c in got.get("calls") or []),
            "findings": found, "unverified": len(result.get("unverified") or []),
            "note": result.get("note", ""), "pr_reads": None if prior is None else len(prior)}


def _save(path: Path, record: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(record, indent=2, ensure_ascii=False), encoding="utf-8")


def review_merge(board: Board, proj: Project, spec: pool_budget.PoolSpec, merge: Merge, ref: str,
             dry_run: bool, run: Callable, timeout: float,
             now: Callable[[], datetime]) -> dict:
    """One merge: skipped when its record exists, recorded unread when its
    diff is empty or over the read cap that moves (ADR-0102) leave it over,
    skipped once the route's day reaches its cap; else read, the read's calls
    added to the pool's ledger as route merge_review, and a record kept only
    for a done read."""
    out = {"sha": merge.sha, "pr": merge.pr, "subject": merge.subject}
    path = record_path(board, proj.github, merge.sha)
    if path.is_file():
        return {**out, "status": READ_BEFORE}
    _, _, lines, files = proj.diff(merge.parent, merge.sha)
    over = lines > kinds.MAX_DIFF_LINES or files > kinds.MAX_DIFF_FILES
    cut = pr_moves.plan(proj, merge.parent, merge.sha) if files and over else None
    if not files or (over and not cut):
        why = (f"{lines} changed lines in {files} files, over the read cap of "
               f"{kinds.MAX_DIFF_LINES} lines and {kinds.MAX_DIFF_FILES} files"
               if files else "no change to read")
        if not dry_run:
            _save(path, {**_base(proj.name, proj.github, ref, merge), "outcome": NOT_READ,
                         "why": why, "read_utc": _now()})
        return {**out, "status": NOT_READ, "why": why}
    ledger = pool_budget.ledger_path(board, proj.name)
    spent = pool_budget.route_spent(pool_budget.entries(ledger), now(), pool_budget.MERGE_ROUTE)
    if spent >= spec.limits.daily_usd:
        return {**out, "status": CAPPED, "why": f"${spent:.2f} of ${spec.limits.daily_usd:g} "
                                                "spent today; not read"}
    if dry_run:
        return {**out, "status": WOULD_READ,
                "why": f"{lines} changed lines in {files} files"
                       + (f", {cut['record']['read_lines']} after moves" if cut else "")}
    try:
        got, kept = read_merge(board, proj, spec, merge, ref, run, timeout, cut)
    except (TaskError, ProjectError) as exc:
        return {**out, "status": ERROR, "why": str(exc)}
    got = {**got, "route": pool_budget.MERGE_ROUTE}
    pool_budget.append(ledger, [pool_budget.entry(got, now())] if got.get("calls") else [])
    out.update(task_id=got["task_id"], cost_usd=_cost(got), kept=kept,
               **({"moves": cut["record"]} if cut else {}))
    if got["outcome"] != DONE:
        why = got.get("why") or board.peek(got["task_id"]).get("failure") or "no reason given"
        return {**out, "status": got["outcome"], "why": why}
    record = {**_answered(board, proj, merge, ref, got),
              **({"moves": cut["record"]} if cut else {})}
    _save(path, record)
    return {**out, "status": DONE, "findings": record["findings"]}


def _named(finding: dict) -> str:
    named = finding["named_in"]
    if named is None:
        return "no review of the pull request on record"
    return "named in its review read " + ", ".join(named) if named else "not in its reviews"


def digest(result: dict) -> List[str]:
    """The run's lines: a head, then per merge its outcome and each finding
    with file:line, whether the pull request's reviews named it, its claim and
    its quote."""
    out = [f"merge-review {result['project']} {result['ref']} since {result['since']}, "
           f"run {result['started']} ({VERSION}): ${result['spent_usd']:.2f} of "
           f"${result['daily_usd']:g} spent today"] + result["lines"]
    for m in result["merges"]:
        title = m["sha"][:12] + (f" #{m['pr']}" if m["pr"] else "") + f" {m['subject']}"
        if m["status"] != DONE:
            out.append(f"{title}: {m['status']}" + (f": {m['why']}" if m.get("why") else ""))
            continue
        out.append(f"{title}: read, {len(m['findings'])} findings, ${m['cost_usd']:.2f}")
        for f in m["findings"]:
            out.append(f"  {f['severity']} {f['file']}:{f['line'] or '?'} ({_named(f)}): "
                       f"{f['claim']}")
            out += [f"    | {line}" for line in f["quote"].splitlines()]
        out += [f"  {line}" for line in pr_moves.lines(m) if line]
        out += [f"  {line}" for line in m.get("kept") or []]
    return out


def notice(result: dict, where: Path) -> Optional[str]:
    """One line for the project's inbox when the run's reads found anything."""
    done = [m for m in result["merges"] if m["status"] == DONE and m["findings"]]
    if not done:
        return None
    count = sum(len(m["findings"]) for m in done)
    new = sum(1 for m in done for f in m["findings"] if not f["named_in"])
    prs = ", ".join(f"#{m['pr']}" if m["pr"] else m["sha"][:12] for m in done)
    return (f"merge-review {result['project']}: {count} findings in {len(done)} merges ({prs}), "
            f"{new} not named in their reviews; digest {where}")


def run_pass(board: Board, project: str, since: Optional[datetime] = None, ref: str = REF,
             dry_run: bool = False, run: Callable = subprocess.run,
             timeout: float = worker_pool.CALL_TIMEOUT_S,
             now: Callable[[], datetime] = datetime.now) -> dict:
    """Reads each merge on the ref since the window's start, oldest first,
    under the project's merge-review lock (pr_service.Busy when held); then,
    unless a dry run, appends the digest and sends the notice. Raises
    TaskError or ProjectError when the project, its route or its ledger
    cannot be read, so nothing is read."""
    with pr_service.lock(lock_path(board, project)):
        started = now().astimezone()
        since = (since or started - timedelta(hours=WINDOW_HOURS)).astimezone()
        proj = pr_review.github_project(board, project)
        spec = route_spec(board, project)
        pool_budget.entries(pool_budget.ledger_path(board, project))
        why = pr_escapes.refresh(proj, ref)
        result = {"project": project, "ref": ref, "since": since.isoformat(timespec="seconds"),
                  "started": started.isoformat(timespec="seconds"), "dry_run": dry_run,
                  "lines": [f"fetch error, read the local {ref}: {why}"] if why else [],
                  "merges": [review_merge(board, proj, spec, m, ref, dry_run, run, timeout, now)
                             for m in merges(proj, ref, since)],
                  "daily_usd": spec.limits.daily_usd}
        result["spent_usd"] = pool_budget.route_spent(
            pool_budget.entries(pool_budget.ledger_path(board, project)), now(),
            pool_budget.MERGE_ROUTE)
        if dry_run:
            return result
        where = digest_path(board, project, pool_budget.day_of(started))
        where.parent.mkdir(parents=True, exist_ok=True)
        with open(where, "a", encoding="utf-8", newline="\n") as f:
            f.write("\n".join(digest(result)) + "\n\n")
        result["digest"] = str(where)
        line = notice(result, where)
        if line:
            unsent = worker_pool.send_inbox(board, project, [line])
            result["notified"] = line + (f" (not sent: {unsent})" if unsent else "")
        return result


def failed(result: dict) -> bool:
    """Whether a merge ended with no answer: an error, a failed read or a
    skipped claim."""
    return any(m["status"] in (ERROR, "failed", "skipped") for m in result["merges"])
