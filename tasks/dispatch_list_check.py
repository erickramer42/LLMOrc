"""The second read after a list's fix round, of the fix commits only, behind dispatch.one_list (ADR-0215)."""

import subprocess
import time
from pathlib import Path
from typing import Callable, List, Optional

from tasks import client_adapter, dispatch_one_list, dispatch_preread, dispatch_state
from tasks.dispatch_config import Config, DispatchError, PreRead

KEY = "list_check"
PASSED, OPEN, FAILED, SKIPPED = "passed", "open", "failed", "skipped"
DIFF_CHARS = 60000
BRIEF = """\
You check the fix commits of pull request #{pr} (branch {branch}, from {base} to {head}). A fix round was given the blockers
below, which the reads of the pull request found at {base}. You are in the pull request's worktree at {head} with read-only
tools (Read, Glob, Grep). Read only what the fix commits change and the code they touch.
For each blocker say whether the fix commits fix it, with the reason in a sentence. Then report each defect the fix commits
bring in, at most {most}; leave out what the fix commits did not change, style and taste. A defect is a "blocker" when it
holds against the code and, shipped, gives a wrong result, loses data or breaks a build or a test; else a "concern".
Answer with one JSON object and nothing else: {{"blockers": [{{"id": "B1", "fixed": true, "why": "..."}}], "findings":
[{{"file": "path/to/file.py", "line": 12, "problem": "...", "fix": "...", "severity": "blocker"}}]}}.

Blockers:
{blockers}

The fix commits ({base}..{head}):
{diff}"""


def taken(cfg: Config, rec: dict) -> List[dict]:
    """The blockers of the list the round took, when the round is one that took a head's list (started from it, or a red or
    conflict round that carried it: `list_head`, the head the list was read at), else []."""
    if not (cfg.one_list and rec.get("kind") == "fix" and rec.get("pr") and rec.get("list_head")):
        return []
    got = dispatch_one_list.sent(cfg, rec["pr"], rec["list_head"])
    return [b for b in got.get("blockers") or [] if isinstance(b, dict)] if got.get("round") else []


def _ask(found: List[dict]) -> str:
    return "\n".join(f"B{i}. {b['file']}:{b['line']}: {b['problem']}" + (f" Fix: {b['fix']}" if b.get("fix") else "")
                     for i, b in enumerate(found, 1))


def _open(found: List[dict], answers: object) -> List[dict]:
    """The blockers the read did not say are fixed, each with its id and the read's reason."""
    said = {str(a.get("id")).strip().upper(): a for a in (answers if isinstance(answers, list) else []) if isinstance(a, dict)}
    out = []
    for i, b in enumerate(found, 1):
        a = said.get(f"B{i}") or {}
        if a.get("fixed") is not True:
            out.append({"id": f"B{i}", "file": b["file"], "line": b["line"], "problem": b["problem"],
                        "why": " ".join(str(a.get("why") or "the read did not answer it").split())[:300]})
    return out


def read(cfg: Config, rec: dict, found: List[dict], head: str, tree: Path, run: Callable = subprocess.run,
         client: Optional[dispatch_preread.Client] = None) -> dict:
    """The second read at `head`: the diff from the round's start head (the fix commits), the blockers as its checklist, with
    the pre_read model and its client; the record kept under the job record's `list_check`."""
    pre, base, pr = cfg.pre_read or PreRead(), str(rec["list_head"]), rec["pr"]
    out = {"model": pre.model, "pr": pr, "base": base, "head": head, "at": dispatch_state.stamp(),
           "blockers": len(found), "open": [], "broke": [], "concerns": [], "cost": 0.0, "secs": 0.0}
    if head == base:
        return {**out, "state": OPEN, "open": _open(found, []), "note": "open: the round pushed no fix commit"}
    if (dispatch_preread._git(run, tree, "rev-parse", "HEAD") or "").strip() != head:
        return {**out, "state": SKIPPED, "note": f"skipped: the worktree is not at the pushed head {head[:7]}"}
    diff = dispatch_preread._git(run, tree, "diff", "--no-color", f"{base}..HEAD")
    if not (diff or "").strip():
        return {**out, "state": SKIPPED, "note": f"skipped: no diff from {base[:7]} could be read"}
    if len(diff) > DIFF_CHARS:
        diff = diff[:DIFF_CHARS] + "\n[the diff is cut here: read the rest of the changed files in the worktree]\n"
    prompt = BRIEF.format(pr=pr, branch=rec.get("branch"), base=base[:12], head=head[:12], most=dispatch_preread.MAX_FINDINGS,
                          blockers=_ask(found), diff=diff)
    started, cost = time.monotonic(), 0.0
    try:
        adapter = client_adapter.of(cfg)
        settings = dispatch_preread.settings_of(cfg, pr, head, run)
        obj = (client or dispatch_preread.run_client)(dispatch_preread.argv(cfg, pre, settings), prompt, tree, pre.timeout_min * 60.0)
        cost = adapter.cost(obj)
        if not adapter.succeeded(obj):
            raise ValueError(f"the client said: {str(obj.get('result'))[:200]}")
        got = dispatch_preread.answer(adapter.text(obj))
        if not isinstance(got, dict) or not isinstance(got.get("blockers"), list):
            raise ValueError("no blockers list in the answer")
        new, _ = dispatch_preread.checked(got.get("findings") if isinstance(got.get("findings"), list) else [], tree)
    except (DispatchError, subprocess.TimeoutExpired, OSError, ValueError, AttributeError, TypeError) as exc:
        return {**out, "state": FAILED, "cost": round(cost, 4), "secs": round(time.monotonic() - started, 1),
                "note": f"failed: {' '.join(str(exc).split())[:200]}"}
    still = _open(found, got["blockers"])
    broke = [f for f in new if f["severity"] == dispatch_preread.BLOCKER]
    state = OPEN if still or broke else PASSED
    said = (f"open: {len(still)} of {len(found)} blocker(s) not fixed, {len(broke)} new blocker(s) from the fix" if state == OPEN
            else f"passed: the {len(found)} blocker(s) are fixed and the fix commits bring in no blocker")
    return {**out, "state": state, "open": still, "broke": broke, "concerns": [f for f in new if f not in broke],
            "cost": round(cost, 4), "secs": round(time.monotonic() - started, 1), "note": said}


def fields(cfg: Config, rec: dict, changes: dict, tree: Optional[Path], run: Callable = subprocess.run,
           client: Optional[dispatch_preread.Client] = None) -> dict:
    """The round's `list_check` change when the round took a head's list with blockers and leaves its pull request open, the
    read made before the record leaves running; else nothing. With no blocker there was no round, so there is no read."""
    head = changes.get("head") or rec.get("head")
    if tree is None or not head or changes.get("state") not in dispatch_preread.OPEN or rec.get(KEY):
        return {}
    found = taken(cfg, rec)
    return {KEY: read(cfg, rec, found, head, Path(tree), run, client)} if found else {}


def held(rec: dict, head: str) -> Optional[str]:
    """Why the arm is held: the second read at the head found a blocker still open or a new one from the fix; None otherwise.
    A concern holds nothing, and a read that failed or was skipped holds nothing (its line to report_to says so)."""
    got = rec.get(KEY) or {}
    if got.get("head") != head or got.get("state") != OPEN:
        return None
    return (f"held: the second read at {head[:7]} finds {len(got.get('open') or [])} blocker(s) of the list not fixed and "
            f"{len(got.get('broke') or [])} new from the fix; `dispatch read-list {rec.get('pr')}` and a person's hand check")


def tell(rec: dict, notify: Callable[[str, str], object]) -> Optional[str]:
    """One line to report_to on a second read that did not pass, and on its concerns (filed as follow-ups); None to say nothing."""
    got = rec.get(KEY) or {}
    if not got or (got.get("state") == PASSED and not got.get("concerns")):
        return None
    parts = [f"{rec['item']} #{rec['pr']}: the second read after the list's round {got.get('note')}"]
    parts += [f"{b['file']}:{b['line']} not fixed: {b['why']}" for b in got.get("open") or []]
    parts += [f"{f['file']}:{f['line']} new blocker: {f['problem']}" for f in got.get("broke") or []]
    if got.get("concerns"):
        parts.append(f"{len(got['concerns'])} concern(s) filed as follow-ups: "
                     + " | ".join(f"{f['file']}:{f['line']} {f['problem']}" for f in got["concerns"]))
    line = "; ".join(parts)[:1500]
    notify(f"dispatch:{rec['item']}:{rec['round']}:list-check:{str(got.get('head'))[:7]}", line)
    return line
