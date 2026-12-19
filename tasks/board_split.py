"""A pull request read split at a worker's claim into parts of a few files each (ADR-0025), and the parts as one read: its state, its merged answer and where each finding came from; the board's records and git through the project, no network."""

from datetime import datetime, timedelta, timezone
from typing import Dict, List, Optional, Tuple

from llmorch.diff_reader import DEV_NULL, read_diff
from tasks import board_context, kinds
from tasks.projects import CLAIM_MINUTES, Project, ProjectError, SplitRule, worker_matches
from tasks.quotes import same

SPLIT = "split"
STAMP = "%Y-%m-%dT%H:%M:%SZ"


def file_lines(diff_text: str) -> List[Tuple[str, int, bool]]:
    """Each file of the diff with a header, in order: (its path, its changed
    lines, whether the change deletes it)."""
    out: List[list] = []
    old = None
    for tag, text in read_diff(diff_text):
        if tag == "---":
            old = text
        elif tag == "+++":
            gone = text == DEV_NULL
            out.append([old if gone else text, 0, gone])
        elif tag in ("+", "-") and out:
            out[-1][1] += 1
    return [tuple(row) for row in out]


def plan(rule: SplitRule, files: List[Tuple[str, int, bool]]) -> List[List[str]]:
    """The files the change keeps, in diff order, in parts of at most
    part_files files and part_lines changed lines; a file over part_lines
    is a part alone."""
    parts: List[List[str]] = []
    lines = 0
    for path, n, gone in files:
        if gone:
            continue
        if not parts or len(parts[-1]) >= rule.part_files or lines + n > rule.part_lines:
            parts.append([])
            lines = 0
        parts[-1].append(path)
        lines += n
    return parts


def splits(proj: Project, task: dict, worker: str, posted_by_pr) -> bool:
    """Whether the worker's claim splits the open task: a pull request's
    large_diff_read, not paired, with no earlier findings or replies, not
    a part or a cut by moves, whose diff passes the project's size line for the worker."""
    rule = proj.split
    return bool(rule and task["kind"] == kinds.LARGE_DIFF_READ
                and posted_by_pr.fullmatch(task["caller"]) and not task.get("pair")
                and not task["payload"].get("earlier") and not task["payload"].get("replies")
                and not task.get("part") and not task["payload"].get("moves")
                and rule.splits(worker, task["diff"]["changed_files"],
                                task["diff"]["changed_lines"]))


def with_elsewhere(payloads: List[dict]) -> List[dict]:
    """The payloads, each also naming the files of the other parts it does not
    read (ADR-0137)."""
    for k, payload in enumerate(payloads):
        rest = [p for j, o in enumerate(payloads) if j != k for p in o["whole"]
                if p not in payload["whole"]]
        if rest:
            payload["elsewhere"] = list(dict.fromkeys(rest))
    return payloads


def part_payloads(task: dict, rule: SplitRule, diff_text: str, show=None) -> List[dict]:
    """Each part's payload: the read's base, files and question, its own
    whole files, the other parts' files as elsewhere, and in part 1 the files
    the change deletes; fewer than two when the read does not split. With
    show, a project's index_reads, the parts are by connection
    (board_context.part_payloads)."""
    if show is not None:
        return with_elsewhere(board_context.part_payloads(task, diff_text, show))
    files = file_lines(diff_text)
    gone = [path for path, _, deleted in files if deleted]
    out = []
    for k, whole in enumerate(plan(rule, files), start=1):
        payload = {"base": task["diff"]["base"], "files": task["payload"].get("files") or [],
                   "question": task["payload"].get("question"), "whole": whole}
        if k == 1 and gone:
            payload["deleted"] = gone
        out.append(payload)
    return with_elsewhere(out)


def held_part(task: dict) -> bool:
    """An open part still held as its read's split left it: for the split
    rule's pattern the splitting worker matched, or, posted before b24, for
    that worker alone."""
    part = task.get("part")
    return bool(part and task["state"] == "open"
                and task.get("workers") == [part.get("held") or part["worker"]])


def last_active(parts: List[dict]) -> str:
    """When a part of the read was last posted, claimed or answered."""
    stamps = []
    for task in parts:
        stamps.append(task["created_utc"])
        for claim in [task["claim"], *(task.get("claims") or []),
                      *(task.get("superseded_claims") or [])]:
            if claim:
                stamps.append(claim["claimed_utc"])
                stamps += [a["submitted_utc"] for a in claim.get("attempts") or []]
        stamps += [a["submitted_utc"] for a in task["attempts"]]
    return max(stamps)


def idle_due(last: str, lease: int) -> datetime:
    return datetime.strptime(last, STAMP).replace(tzinfo=timezone.utc) + timedelta(minutes=lease)


def numbers(parts: List[dict]) -> Dict[Tuple[int, int], int]:
    """Each part's finding numbers, by (part, number), numbered from 0
    across the parts in order."""
    out: Dict[Tuple[int, int], int] = {}
    for k, task in enumerate(parts, start=1):
        result = task["result"] or {}
        found = {i["finding"] for key in ("blockers", "concerns", "unverified")
                 for i in result.get(key) or []}
        for f in sorted(found):
            out[(k, f)] = len(out)
    return out


def state(parts: List[dict]) -> Tuple[str, Optional[str]]:
    """The read's state from its parts' and why, for failed or withdrawn:
    failed when a part failed, withdrawn when one was withdrawn, done when
    all are, claimed once any was claimed, else open."""
    for k, task in enumerate(parts, start=1):
        if task["state"] == "failed":
            return "failed", f"part {k} ({task['task_id']}) failed: {task['failure']}"
    for k, task in enumerate(parts, start=1):
        if task["state"] == "withdrawn":
            return "withdrawn", (f"part {k} ({task['task_id']}) was withdrawn: "
                                 f"{task['withdrawn']['reason']}")
    states = {task["state"] for task in parts}
    if states == {"done"}:
        return "done", None
    if states & {"claimed", "done"}:
        return "claimed", None
    return "open", None


def merge(parts: List[dict], show, sent) -> Tuple[Optional[dict], Optional[str]]:
    """(the parts' answers as one read's result, None), or (None, why).
    Findings are numbered across the parts (numbers) and each names its
    parts; a finding that overlaps another part's (quotes.same) is one, the
    blocker of the two, else the earlier part's. Files read in part and
    unread are each part's own, so their lists join."""
    num = numbers(parts)
    if len(num) > kinds.MAX_FINDINGS:
        return None, (f"the parts' answers hold {len(num)} findings, over the "
                      f"{kinds.MAX_FINDINGS} one read can number")
    items: List[dict] = []
    unverified: List[dict] = []
    out = {"note": "\n\n".join(f"Part {k}: {t['result'].get('note') or ''}"
                               for k, t in enumerate(parts, start=1)),
           "partial": [], "unread": []}
    for k, task in enumerate(parts, start=1):
        result = task["result"]
        for key in ("blockers", "concerns"):
            for item in result.get(key) or []:
                item = {**item, "finding": num[(k, item["finding"])], "parts": [k]}
                at = next((n for n, i in enumerate(items)
                           if k not in i["parts"] and same(i, item, show)), None)
                if at is None:
                    items.append(item)
                    continue
                old = items[at]
                keep = (item if item["severity"] == "blocker" and old["severity"] != "blocker"
                        else old)
                items[at] = {**keep, "parts": sorted(set(old["parts"]) | {k})}
        for u in result.get("unverified") or []:
            n = num[(k, u["finding"])]
            got = sent(task["task_id"], u["finding"])
            unverified.append({**u, "finding": n, "parts": [k],
                               **({"item": {**got, "finding": n}} if got else {})})
        for key in ("partial", "unread"):
            out[key] += [p for p in result.get(key) or [] if p not in out[key]]
    return {"blockers": [i for i in items if i["severity"] == "blocker"],
            "concerns": [i for i in items if i["severity"] == "concern"],
            "unverified": unverified, **out}, None


def source(parts: List[dict], finding: int) -> Optional[Tuple[str, int]]:
    """The part that raised the read's finding, and its number there."""
    for (k, f), n in numbers(parts).items():
        if n == finding:
            return parts[k - 1]["task_id"], f
    return None


def shower(proj: Optional[Project], commit: str):
    texts: Dict[str, Optional[str]] = {}

    def show(path: str) -> Optional[str]:
        if path not in texts:
            try:
                texts[path] = proj.show(commit, path) if proj else None
            except ProjectError:
                texts[path] = None
        return texts[path]
    return show


def split(board, task: dict, worker: str, posted_by_pr, now: str) -> Optional[str]:
    """Splits the open task into parts held for the split rule's first
    pattern the worker matches, so any worker it matches takes the next
    part, when its claim splits it (splits), marks it split and returns
    part 1; None to claim it whole, also when a part is refused, which the
    task keeps as split_refused."""
    try:
        proj = board._project(task["project"])
    except ProjectError:
        return None
    if not splits(proj, task, worker, posted_by_pr):
        return None
    show = shower(proj, task["commit"]) if proj.index_reads else None
    payloads = part_payloads(task, proj.split, board._diff_text(task), show)
    if len(payloads) < 2:
        return None
    held = next(p for p in proj.split.workers if worker_matches(worker, p))
    ids: List[str] = []
    try:
        for k, payload in enumerate(payloads, start=1):
            part = {"read": task["task_id"], "number": k, "of": len(payloads),
                    "worker": worker, "held": held, "posted_utc": task["created_utc"]}
            ids.append(board._submit(task["kind"], task["project"], task["commit"], payload,
                                     task["caller"], [held], part)["task_id"])
    except ValueError as exc:
        for part_id in ids:
            board.withdraw(part_id, "another part of its read was refused")
        task["split_refused"] = {"worker": worker, "refused_utc": now, "why": str(exc)}
        board._write(task)
        return None
    task["state"] = SPLIT
    task["split"] = {"worker": worker, "split_utc": now, "parts": ids,
                     "rule": proj.split._asdict(), **({"by": "connection"} if show else {})}
    board._write(task)
    return ids[0]


def activity(board, task: dict) -> Optional[Tuple[str, int]]:
    """(when a part of the task's read was last posted, claimed or answered,
    the lease of the worker the read was split for), or None for a task that
    is not a part of a marked split read."""
    part = task.get("part")
    if not part:
        return None
    try:
        lease = board._project(task["project"]).read_lease(part["worker"])
    except ProjectError:
        lease = CLAIM_MINUTES
    split_of = board._read(part["read"]).get("split")
    if not split_of:
        return None
    parts = [task if i == task["task_id"] else board._read(i) for i in split_of["parts"]]
    return last_active(parts), lease


def idle(board, task: dict, now: datetime) -> bool:
    """Holds an open part for the pool, as a read whose claim lapsed falls
    back, once no part of its read was claimed or answered within the lease
    of the worker it was split for. True when the task changed."""
    if not held_part(task):
        return False
    got = activity(board, task)
    if not got or now < idle_due(*got):
        return False
    board._fall_back(task, task["part"]["worker"])
    return not held_part(task)


def part_for(parts: List[dict], worker: str, may_claim) -> Tuple[Optional[str], str]:
    """(the part the worker holds, else the first open part it may claim,
    or None), and each part's state for a refusal."""
    held = [p for p in parts if p["state"] == "claimed" and p["claim"]["worker"] == worker]
    free = [p for p in parts if p["state"] == "open" and may_claim(p, worker)]
    found = (held or free)[0]["task_id"] if held or free else None
    return found, ", ".join(f"{p['task_id']} {p['state']}" for p in parts)


def _finished(task: dict) -> str:
    return task.get("finished_utc") or (task.get("withdrawn") or {}).get("withdrawn_utc") or ""


def part_row(task: dict) -> dict:
    row = {"part": task["part"]["number"], "task_id": task["task_id"], "state": task["state"],
           "files": task["payload"]["whole"]}
    if task["claim"]:
        row["worker"] = task["claim"]["worker"]
    return row


def view(board, task: dict, out: dict) -> dict:
    """The split read's view as one task's: its state from its parts'
    (state), their answers merged once all are done (merge), and a row per
    part; the workers that claimed parts, the first as worker."""
    parts = board._parts(task)
    now, why = state(parts)
    out.update(state=now, parts=[part_row(p) for p in parts],
               split={k: task["split"][k] for k in ("worker", "split_utc")})
    workers = list(dict.fromkeys(p["claim"]["worker"] for p in parts if p["claim"]))
    if workers:
        out["worker"] = workers[0]
    if now == "done":
        try:
            proj = board._project(task["project"])
        except ProjectError:
            proj = None
        result, why = merge(parts, shower(proj, task["commit"]), board.sent_item)
        if result is None:
            now = out["state"] = "failed"
        else:
            out["result"] = result
    if now == "failed":
        out["failure"] = why
    elif now == "withdrawn":
        out["withdrawn"] = {"withdrawn_utc": max(_finished(p) for p in parts), "reason": why}
    if now in ("done", "failed", "withdrawn"):
        out["finished_utc"] = max(_finished(p) for p in parts)
    return out
