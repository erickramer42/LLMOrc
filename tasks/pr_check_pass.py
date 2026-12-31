"""A coordinator passes one of LLMOrc's own checks for one non-safety pull request at one head over a wrong refusal, with a reason: logged, shown in the pull request's status and sent to the LLMOrc coordinator as a bug report, owed until its inbox takes it (ADR-0204)."""

import json
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Dict, Iterable, List, Optional, Tuple

from tasks import job_guard, post_text, pr_notify
from tasks.board import Board, TaskError
from tasks.projects import ProjectError, load_project

LOG = "check_passes.jsonl"
LLMORC = "llmorch"
SHORT = 7
RECORD_HEAD = " (the job record's head, which may trail the pull request's)"
OWED = "bug report owed"
LATER = "the next pr-watch pass or pr-check-pass sends it"
PASSABLE: Dict[str, str] = {
    "ready-check": "the ready check, the head merged with the trunk and run through ready_check's commands (ADR-0193)",
    "text-check": "the text check, the review rules that held a review text at the head (ADR-0150); the pass releases "
                  "that text, as pr-hold --release does",
    "overlap": "the merge-order gate, an earlier open pull request sharing a changed file, which holds pr-watch's ready "
               "and the dispatcher's arm",
}
NEVER: Dict[str, str] = {
    "review-blocker": "a review blocker is a hand check's: pr-hand-check-blocker, or pr-hold-clear for an item that is "
                      "no blocker",
    "ci": "a red required CI check is fixed or run again, never passed",
    "push-guard": "the push guards hold every job's push, so a job's code never runs past them",
    "deny-rules": "the deny rules hold every job's commands; a rule that is wrong is fixed in its file",
    "safety": "a safety pull request is the owner's",
}


class PassError(TaskError):
    """The check was not passed."""


def log_path(records: Path) -> Path:
    return records / LOG


def _read(records: Path) -> List[dict]:
    """The log's entries; a line that is not a JSON object with a string project, check, head, reason and time and a
    number pr is skipped, so it passes nothing and owes no report."""
    try:
        text = log_path(records).read_text(encoding="utf-8")
    except FileNotFoundError:
        return []
    out = []
    for line in text.splitlines():
        try:
            found = json.loads(line)
        except ValueError:
            continue
        if isinstance(found, dict) and isinstance(found.get("pr"), int) \
                and all(isinstance(found.get(k), str) for k in ("project", "check", "head", "reason", "utc")):
            out.append(found)
    return out


def _key(entry: dict) -> str:
    return f"check-pass {entry['project']} #{entry['pr']} {entry['check']} {entry['head']} {entry['utc']}"


def told(records: Path, entry: dict) -> bool:
    """Whether the pass's bug report reached the LLMOrc coordinator: pr_notify.note keeps its key in the llmorch
    project's noted store once it is sent, so it is never sent twice."""
    return pr_notify.told(Board(records / "tasks"), LLMORC, _key(entry))


def _send(board: Board, entry: dict) -> Tuple[bool, str]:
    """Sends the pass's bug report to the LLMOrc coordinator's inbox (the llmorch project's notify entry): (True, note's
    line) when it was taken, (False, why) when it is still owed: no inbox, an inbox file missing, a pipe closed."""
    text = (f"bug report: {entry['check']} refused {entry['project']} #{entry['pr']} at {entry['head'][:12]} wrongly, and "
            f"it was passed by hand at that head: {entry['reason']}. Fix the check; the pass ends when the head moves.")
    try:
        line = pr_notify.note(board, LLMORC, _key(entry), text)
    except OSError as exc:
        return False, f"the bug report could not be sent: {exc}"
    if line.startswith(("noted:", pr_notify.KEPT, pr_notify.HELD)):
        return True, line
    return False, line or f"the LLMOrc coordinator has no inbox (the {LLMORC} project's notify entry)"


def send_owed(board: Board, project: Optional[str] = None) -> List[str]:
    """Sends each logged pass's bug report still owed, of the project when one is named, once: one line per report
    sent now. A report the inbox still does not take stays owed, and the pass's status says so."""
    records = board.dir.parent
    try:
        entries = _read(records)
    except (OSError, UnicodeDecodeError) as exc:
        return [f"check passes: {log_path(records)} cannot be read, so no owed bug report was sent: {exc}"]
    out = []
    for e in entries:
        if project in (None, e["project"]) and not told(records, e) and _send(board, e)[0]:
            out.append(f"check pass: the owed bug report on {e['project']} #{e['pr']} {e['check']} at {e['head'][:12]} "
                       "was sent to the LLMOrc coordinator")
    return out


def standing(records: Path, project: str, number: int, check: str, head: Optional[str]) -> Optional[dict]:
    """The latest pass of the check for the pull request at exactly this head, or None: a moved head, another check or
    a log that cannot be read passes nothing."""
    if not head:
        return None
    try:
        entries = _read(records)
    except (OSError, UnicodeDecodeError):
        return None
    return next((e for e in reversed(entries) if e.get("project") == project and e.get("pr") == number
                 and e.get("check") == check and e.get("head") == head), None)


def _marks(rule) -> SimpleNamespace:
    """The coordination rule's safety label and globs, as dispatch_end.is_safety reads them; none without a rule."""
    return SimpleNamespace(safety_label=rule.safety_label if rule else None, safety_globs=rule.safety_globs if rule else ())


def taken(records: Path, proj, gh, pull: dict, check: str) -> Optional[dict]:
    """The pass of the check at the pull request's head (standing), unless the pull request is a safety one now: a safety
    label added, or a changed file matching safety_globs, after the pass was granted at the same head ends it, as grant
    would refuse it. The changed files are read only once a pass stands, and a list that cannot be read takes no pass."""
    found = standing(records, proj.name, pull["number"], check, pull.get("head"))
    if not found:
        return None
    from tasks import dispatch_end
    marks = _marks(proj.coordination)
    if marks.safety_label and marks.safety_label in pull.get("labels", ()):
        return None
    try:
        files = gh.pull_files(pull["number"]) if marks.safety_globs else []
    except (TaskError, OSError):
        return None
    if files is None or dispatch_end.is_safety(marks, {"labels": [], "files": files}):
        return None
    return found


def shown(records: Path, project: str, number: int, head: Optional[str], of: str = "",
          checks: Iterable[str] = PASSABLE) -> str:
    """The status suffix naming each of `checks` passed by hand at this head with its reason, and OWED while its bug
    report has not reached the LLMOrc coordinator, or "". A caller that read the head from a record, not from the pull
    request (dispatch status), says so in `of` (RECORD_HEAD), as that head may be behind the pull request's. pr-watch
    names only the checks `taken` still takes, so a pass a safety pull request no longer takes is not shown."""
    found = [e for e in (standing(records, project, number, c, head) for c in checks) if e]
    if not found:
        return ""
    return f"; passed by hand at {head[:SHORT]}{of}: " + "; ".join(
        f"{e['check']} ({e['reason']})" + ("" if told(records, e) else f", {OWED}") for e in found)


def _pull(github: str, number: int) -> dict:
    from tasks.dispatch_hub import Hub, HubError
    try:
        return dict(Hub(github).view(number))
    except HubError as exc:
        raise PassError(f"#{number}: the pull request could not be read, nothing passed: {exc}") from None


def _held_text(board: Board, project: str, number: int, head: str) -> None:
    """PassError unless pr-watch holds the pull request for a text the text check held at this head, with a held-texts
    file and a holds file that can be read, so the pass can release it."""
    from tasks import pr_watch
    try:
        found = post_text.load(board.dir.parent).get(project, {}).get(str(number)) or {}
        held = pr_watch.holds(board, project).get(number, "")
    except (OSError, ValueError, AttributeError, TypeError) as exc:
        raise PassError(f"#{number}: the held text cannot be released, so nothing passed: {exc}") from None
    if post_text.TEXT not in held or found.get("head") != head:
        raise PassError(f"#{number} has no text the text check held at {head[:12]}, so there is nothing to pass")


def grant(board: Board, project: str, number: int, check: str, reason: str, head: str,
          pull: Optional[dict] = None) -> dict:
    """Passes the named check for the pull request at the given head, its first 7 or more characters: refused to a
    dispatcher job, for a check NEVER names or PASSABLE does not, for a pull request that is not open, a safety one (its
    label or a changed file matching safety_globs) and a head that is not the pull request's own. The pass is logged
    first, and a log line that cannot be written passes nothing; then the bug report is sent, told in the result, or
    owed when the LLMOrc coordinator's inbox does not take it (send_owed sends it later); once one is taken, any other
    owed report is sent too. A text-check pass then releases the held text, with a note in the result when that release
    failed and the text is still held. The pass stands at that head only."""
    job_guard.refuse("a check pass")
    reason = reason.strip()
    if not reason or "\n" in reason:
        raise PassError("--reason takes one line")
    if check in NEVER:
        raise PassError(f"{check} is never passed: {NEVER[check]}")
    if check not in PASSABLE:
        raise PassError(f"{check!r} is no check a pass covers: name one of {', '.join(PASSABLE)}")
    from tasks import dispatch_end
    try:
        proj = load_project(project, board.projects_file)
    except (ProjectError, OSError, ValueError) as exc:
        raise PassError(str(exc)) from None
    marks = _marks(proj.coordination)
    pull = pull if pull is not None else _pull(proj.github, number)
    if str(pull.get("state", "OPEN")).upper() != "OPEN":
        raise PassError(f"#{number} is {str(pull['state']).lower()}, not open, so nothing passed")
    if dispatch_end.is_safety(marks, pull):
        raise PassError(f"#{number} is a safety pull request (its label or a changed file matches): {NEVER['safety']}, "
                        "and no check is passed for it")
    at = pull.get("head") or ""
    if len(head) < SHORT or not at.startswith(head):
        raise PassError(f"#{number} is at {at[:12]}, not {head}: pass a check at the head it holds now")
    if check == "text-check":
        _held_text(board, project, number, at)
    entry = {"project": project, "pr": number, "check": check, "head": at, "reason": reason,
             "utc": datetime.now(timezone.utc).isoformat(timespec="seconds")}
    where = log_path(board.dir.parent)
    try:
        where.parent.mkdir(parents=True, exist_ok=True)
        with where.open("a", encoding="utf-8") as log:
            log.write(json.dumps(entry, ensure_ascii=False) + "\n")
    except OSError as exc:
        raise PassError(f"the pass could not be logged in {where}, so nothing passed: {exc}") from None
    sent, line = _send(board, entry)
    out = {**entry, **({"told": line} if sent else {"owed": f"{OWED}: {line}; {LATER}"})}
    earlier = send_owed(board) if sent else []
    if earlier:
        out["owed_sent"] = earlier
    if check == "text-check":
        from tasks import pr_watch
        try:
            pr_watch.hold(board, project, number, None)
        except TaskError as exc:
            out["note"] = (f"the pass is recorded but the text is not released: {exc}; release it with "
                           "pr-hold --release")
    return out
