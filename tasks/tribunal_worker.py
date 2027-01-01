"""The local tribunal as a board worker (ADR-0055): claims a large diff read held for a tribunal worker, runs the debate on its diff and sends the adjudicated answer; posts pr-watch's shadow copies for it (ADR-0056)."""

import dataclasses
import json
import os
import re
import secrets
import tempfile
from pathlib import Path
from typing import Callable, List, Optional, Tuple

from llmorch import debate, decisions, pack_facts, profiles, step_journal
from llmorch.adjudication import (
    APPROVED_FOR_MERGE,
    APPROVED_WITH_OPEN_QUESTIONS,
    MAX_ROUNDS_VERDICT,
    evidence_sources,
    quote_location,
)
from llmorch.config import MODELS
from llmorch.diff_reader import diff_paths
from tasks import routes
from tasks.board import CLAIMED, OPEN, Board, TaskError
from tasks.kinds import LARGE_DIFF_READ, MAX_TEXT
from tasks.projects import ProjectError, load_project

PREFIX = "tribunal"
SHADOW_CALLER = "shadow-pr-{n}"
SHADOW_POSTER = re.compile(r"shadow-pr-\d+")
DEFERRED = "eligibility is checked when a tribunal worker takes the copy up"
PROPOSAL = "Review the change in the diff."
APPROVALS = (APPROVED_FOR_MERGE, APPROVED_WITH_OPEN_QUESTIONS)
MAX_ROWS = 1_000_000
FIELDS = ("claim", "file", "quote")
NO_FILE = "(no file named)"
NEXT_FIELD = re.compile(r"; (?=[A-Za-z_]\w*: )")


def worker_id(task_id: str) -> str:
    return f"{PREFIX}-{task_id.rsplit('_', 1)[-1]}"


def held(board: Board, project: str) -> List[dict]:
    """The project's open large diff reads held for a tribunal worker pattern,
    in the board's claim order; an unheld read is left to other workers."""
    rows = board.list(OPEN, limit=MAX_ROWS, worker=f"{PREFIX}-0")
    return [r for r in rows if r["project"] == project and r["kind"] == LARGE_DIFF_READ
            and any(p.startswith(PREFIX) for p in r.get("workers") or [])]


def profile_of(board: Board, project: str) -> profiles.Profile:
    """The project's profile, with its clone as the gates' repository."""
    found = load_project(project, board.projects_file)
    return dataclasses.replace(profiles.load(found.profile), repo=found.root,
                               decisions=decisions.load(found.decisions))


def _task(board: Board, task_id: str) -> dict:
    return json.loads((board.dir / f"{task_id}.json").read_text(encoding="utf-8"))


def diff_of(board: Board, task: dict) -> str:
    return (board.dir / task["diff"]["path"]).read_text(encoding="utf-8")


def proposal_of(task: dict) -> str:
    return decisions.strip(task["payload"].get("question") or PROPOSAL)


def note(changed: List[str], result: dict) -> str:
    """The answer's note: the debate and its verdict, and each changed file,
    read in part, as the debate sees the diff and not the whole files."""
    return (f"Local tribunal debate {result['debate_id']}, verdict {result['final_verdict']}. "
            "Read from the diff alone: " + ", ".join(f"{p} (part)" for p in changed) + ".")


def _last_round(result: dict) -> dict:
    """The debate's last round, as its record keeps it."""
    record = json.loads(Path(result["decision_record_path"]).read_text(encoding="utf-8"))
    rounds = record["outputs"]["round_history"]
    return rounds[-1] if rounds else {}


def _last_reviewer(result: dict) -> dict:
    """The reviewer's output in the debate's last round."""
    return _last_round(result).get("reviewer") or {}


def final_blockers(result: dict) -> Tuple[List[str], List[Optional[dict]]]:
    """The reviewer's blockers in the debate's last round, as its record keeps
    them: each quoted, verified against the diff and unhedged, as text, and
    each one's repro, or None, in the same order."""
    last = _last_reviewer(result)
    blockers = list(last.get("blockers") or [])
    repros = list(last.get("blocker_repros") or [])
    return blockers, (repros if len(repros) == len(blockers) else [None] * len(blockers))


def _parts(blocker: str) -> Optional[dict]:
    """A blocker's claim, file and quote, read back from the text the record
    keeps ("claim: ...; file: ...; quote: ..."); None when it holds other fields."""
    out = {}
    for part in NEXT_FIELD.split(blocker):
        key, sep, value = part.partition(": ")
        if not sep or key in out:
            return None
        out[key] = value
    return out if sorted(out) == sorted(FIELDS) else None


def fields(blocker: str, sources: dict) -> Optional[dict]:
    """A blocker's claim, file and quote (_parts), with file the diff's path
    its quote is found in; None when the text holds other fields or the
    quote read back is not found in the diff."""
    out = _parts(blocker)
    found = quote_location(out, sources) if out else None
    return {**out, "file": found[0]} if found else None


def _loose(blocker) -> dict:
    """A demoted blocker as claim, file and quote, whatever its shape: each
    field its text names, else the whole text as claim and quote and
    NO_FILE as file, each cut to MAX_TEXT, so the board takes it as an item
    and its own check holds it unverified."""
    text = blocker if isinstance(blocker, str) else json.dumps(blocker, ensure_ascii=False)
    found = {}
    for part in NEXT_FIELD.split(text):
        key, sep, value = part.partition(": ")
        if sep and key in FIELDS and value.strip():
            found.setdefault(key, value)
    fallback = {"claim": text, "file": NO_FILE, "quote": text}
    return {k: (found.get(k) or fallback[k] or NO_FILE)[:MAX_TEXT] for k in FIELDS}


def unread(result: dict) -> List[dict]:
    """The blockers the debate's last round demoted for a quote it could not
    find (the round's evidence_demotions unread), each read back by _loose
    and never dropped: each goes to the board as a blocker, whose own check
    holds it unverified, so the review is no approval, as on the board's
    route."""
    return [_loose(b) for b in (_last_round(result).get("evidence_demotions") or {}).get("unread") or []]


def answer(result: dict, diff: str) -> Tuple[Optional[list], str]:
    """(items, note) from the debate's verdict, or (None, why) when the
    verdict gives no answer: blockers still standing after the last round go
    as blockers, quotes verbatim, each its own cause, and so do the blockers
    its last round demoted for a quote the diff does not hold (unread), an
    approval's only items; any other verdict, a last round with no standing
    blocker that is no approval, or a blocker not read back whole, sends
    nothing."""
    verdict = result["final_verdict"]
    blockers, repros = final_blockers(result) if verdict == MAX_ROUNDS_VERDICT else ([], [])
    if verdict not in APPROVALS and not blockers:
        return None, f"the debate gave no answer to send: {verdict}"
    sources = evidence_sources(diff)
    read = [fields(b, sources) for b in blockers]
    if None in read:
        return None, (f"{read.count(None)} of the debate's {len(read)} blockers could not "
                      "be read back as claim, file and quote")
    items = [{"finding": i, "severity": "blocker", **b, "cause_file": b["file"],
              "cause": b["quote"], **({"repro": r} if r else {})}
             for i, (b, r) in enumerate(list(zip(read, repros))
                                        + [(u, None) for u in unread(result)])]
    return items, note(diff_paths(diff), result)


def base_index(board: Board, project: str, task: dict, profile: profiles.Profile,
               folder: Path) -> Optional[Path]:
    """The index of the read's base commit built without a model, from a
    detached worktree of the project's repository at the base that is
    removed after, kept under folder per commit; None for a profile that
    uses no index. Raises ProjectError, OSError or ValueError when it
    cannot be built."""
    if not profile.index:
        return None
    base = task["diff"]["base"]
    out = folder / "indexes" / f"{base}.json"
    if out.is_file():
        return out
    from llmorch import indexer
    proj = load_project(project, board.projects_file)
    with tempfile.TemporaryDirectory() as tmp:
        tree = Path(tmp) / "base"
        proj.git("worktree", "add", "--detach", str(tree), base)
        try:
            index = indexer.build_index(str(tree), use_llm=False, profile=profile)
        finally:
            proj.git("worktree", "remove", "--force", str(tree))
    if index.get("source_commit") != base:
        raise ValueError(f"the index of {base[:12]} names commit {index.get('source_commit')}")
    out.parent.mkdir(parents=True, exist_ok=True)
    part = out.with_suffix(f".{secrets.token_hex(4)}.tmp")
    indexer.save_index(index, part)
    os.replace(part, out)
    return out


def _release(board: Board, task_id: str, why: str) -> str:
    try:
        board.release(task_id, why)
        return why
    except TaskError as exc:
        return f"{why}; the claim was not released: {exc}"


def journal_path(records_dir: Path, task_id: str) -> Path:
    return Path(records_dir) / "journals" / (re.sub(r"[^A-Za-z0-9_.-]", "_", task_id) + ".jsonl")


def prune_journals(board: Board, records_dir: Path) -> None:
    """Deletes the debate journals of reads that are no longer open or claimed."""
    where = Path(records_dir) / "journals"
    for path in sorted(where.glob("*.jsonl")) if where.is_dir() else []:
        try:
            state = board.peek(path.stem)["state"]
        except TaskError:
            state = None
        if state not in (OPEN, CLAIMED):
            step_journal.Journal(path).remove()


def read_one(board: Board, row: dict, profile: profiles.Profile, records_dir: Path,
             index: Optional[Path], run: Callable = debate.run_debate_facts_on_request) -> dict:
    """Claims the read and answers it from a debate (the pack's computed
    facts only with LLMORCH_PACK_FACTS=1); on a failure, an
    exception or a verdict with no answer it sends nothing and releases the
    claim. An answer the board sends back for a retry is not sent again,
    but for its unread blockers (_resend): the board finishes the read on it,
    its rejected items unverified, when the claim's lease ends."""
    task_id, worker = row["task_id"], worker_id(row["task_id"])
    out = {"task_id": task_id, "worker": worker}
    try:
        task = _task(board, task_id)
        diff, proposal = diff_of(board, task), proposal_of(task)
        board.claim(task_id, worker)
    except (TaskError, OSError, KeyError, ValueError) as exc:
        return {**out, "outcome": "skipped", "why": str(exc)}
    try:
        with routes.sending_for(task["project"]):
            result = run(proposal, diff, "", index_path=str(index) if index else None,
                         records_dir=records_dir, profile=profile,
                         journal_path=str(journal_path(records_dir, task_id)),
                         interface={"name": "tribunal-worker", "task_id": task_id, "worker": worker})
        out.update(debate_id=result["debate_id"], verdict=result["final_verdict"])
        items, text = answer(result, diff)
        if items is None:
            return {**out, "outcome": "released", "why": _release(board, task_id, text)}
        view = board.submit_result(task_id, worker, items, text, model=_model())
        view = _resend(board, task_id, worker, items, text, view, diff)
    except Exception as exc:  # noqa: BLE001
        why = f"{type(exc).__name__}: {exc}"
        return {**out, "outcome": "released", "why": _release(board, task_id, why)}
    if view.get("state") not in (OPEN, CLAIMED):
        step_journal.Journal(journal_path(records_dir, task_id)).remove()
    if view.get("status") == "retry":
        return {**out, "outcome": "retry", "rejected": view["rejected"]}
    found = view.get("result") or {}
    return {**out, "outcome": view["state"],
            **{k: len(found.get(k) or []) for k in ("blockers", "concerns", "unverified")}}


def _model() -> str:
    return f"{MODELS['code_reviewer']}+{MODELS['auto_engineer']}"


def _resend(board: Board, task_id: str, worker: str, items: List[dict], text: str, view: dict,
            diff: str) -> dict:
    """The board's view once the unread blockers (unread, a quote the diff
    does not hold) it sent back for a retry are sent once more, which
    finishes the read with them unverified; the view itself when it sent
    back none of them."""
    if view.get("status") != "retry":
        return view
    sources = evidence_sources(diff)
    back = {r["finding"] for r in view["rejected"]}
    again = [i for i in items if i["finding"] in back and quote_location(i, sources) is None]
    return board.submit_result(task_id, worker, again, text, model=_model()) if again else view


def folder(board: Board) -> Path:
    """Where the tribunal's debate records and base indexes go."""
    return board.dir.parent / "tribunal"


def eligibility(board: Board, project: str, task: dict, profile: profiles.Profile,
                records_dir: Path) -> Tuple[bool, Optional[Path], str]:
    """(passes, base index, why): whether the read's base can be indexed and
    its diff, with that index's pack, passes the debate's input check."""
    try:
        index = base_index(board, project, task, profile, records_dir)
        check = debate.check_input(proposal_of(task), diff_of(board, task), "",
                                   index_path=str(index) if index else None, profile=profile,
                                   facts=pack_facts.ON_REQUEST)
    except (ProjectError, OSError, KeyError, ValueError) as exc:
        return False, None, f"{type(exc).__name__}: {exc}"
    if check["verdict"] is not None:
        return False, None, check["reason"]
    return True, index, (f"the round-1 request is estimated at up to {check['estimated_tokens']} "
                         f"tokens, within the limit of {check['token_limit']}")


def shadow(board: Board, project: str, number: int, task_id: str) -> dict:
    """Posts a copy of a pull request's read, held for tribunal workers and
    posted as SHADOW_CALLER, when its diff passes the input check
    (ADR-0056); the copy's task id, or None, and why, either way."""
    return copy(board, project, number, task_id, PREFIX + "*")


def copy(board: Board, project: str, number: int, task_id: str, pattern: str) -> dict:
    """Posts a copy of a pull request's read held for the worker pattern, as
    SHADOW_CALLER, and returns its task id and why (ADR-0056). A tribunal
    pattern's copy goes unchecked, eligible None: run_once checks it, so the
    caller's pass builds no index (ADR-0106)."""
    task = _task(board, task_id)
    tribunal = pattern.startswith(PREFIX)
    out = board.submit(LARGE_DIFF_READ, project, task["commit"], task["payload"],
                       caller=SHADOW_CALLER.format(n=number), workers=[pattern])
    return {"task_id": out["task_id"], "eligible": None if tribunal else True,
            "why": DEFERRED if tribunal else "posted as the read is"}


def _withdrawn(board: Board, row: dict, why: str) -> dict:
    """The left entry of a read that fails eligibility; a shadow copy is
    withdrawn with the reason, as pr-watch no longer checks it (ADR-0106)."""
    if not SHADOW_POSTER.fullmatch(row.get("poster") or ""):
        return {"task_id": row["task_id"], "why": why}
    try:
        board.withdraw(row["task_id"], f"not eligible for the tribunal: {why}")
    except TaskError as exc:
        return {"task_id": row["task_id"], "why": f"{why}; not withdrawn: {exc}"}
    return {"task_id": row["task_id"], "why": why, "withdrawn": True}


def run_once(board: Board, project: str, records_dir: Optional[Path] = None,
             run: Callable = debate.run_debate_facts_on_request) -> dict:
    """Answers the first held read whose base can be indexed and whose diff,
    with that index's pack, passes the debate's input check; a read that
    fails either is left unclaimed, a shadow copy withdrawn, and listed with
    the reason."""
    try:
        profile = profile_of(board, project)
    except (ProjectError, profiles.ProfileError) as exc:
        return {"project": project, "error": str(exc), "left": [], "read": None}
    if not profile.local_review:
        return {"project": project, "error": f"profile {profile.name} is hosted-only: it has no text for a local read",
                "left": [], "read": None}
    records_dir = Path(records_dir or folder(board))
    prune_journals(board, records_dir)
    left = []
    for row in held(board, project):
        try:
            task = _task(board, row["task_id"])
        except (OSError, ValueError) as exc:
            left.append({"task_id": row["task_id"], "why": f"{type(exc).__name__}: {exc}"})
            continue
        passes, index, why = eligibility(board, project, task, profile, records_dir)
        if not passes:
            left.append(_withdrawn(board, row, why))
            continue
        return {"project": project, "left": left,
                "read": read_one(board, row, profile, records_dir, index, run)}
    return {"project": project, "left": left, "read": None}
