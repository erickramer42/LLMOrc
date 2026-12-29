"""A hand check's record at a pull request head: the review body and open blockers pr-hand-check writes for approve_at_green (ADR-0063), the blockers pr-watch holds there for a hand check and each one's confirm or refute (ADR-0013)."""

import json
import re
from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple

from tasks import job_guard
from tasks.board import DONE, Board, TaskError, _now
from tasks.projects import Project, ProjectError

FULL_SHA = re.compile(r"[0-9a-f]{40}")
CONFIRMED, REFUTED = "confirmed", "refuted"
HAND, SETTLED = "hand", "settled"
WAITING = "waiting: hand check of "
HELD_KEYS = ("finding", "file", "quote", "claim")
NOTE = "split_note"
LOCATED = re.compile(r"(\S+:\d+)[:\s]*(.*)", re.S)


def _own(blocker: dict) -> dict:
    return {k: blocker[k] for k in HELD_KEYS}


def _file(records: Path, repo: str, number: int, head: str) -> Path:
    return records / "pr_reviews" / f"{repo.replace('/', '__')}_pr{number}_{head[:12]}.hand_check.json"


def path(board: Board, repo: str, number: int, head: str) -> Path:
    return _file(board.dir.parent, repo, number, head)


def recorded(records: Path, repo: str, number: int, head: str) -> bool:
    """Whether pr-hand-check recorded a hand check, with its body, at exactly head under the records folder; a file
    that cannot be read, or holds no body (the blockers pr-watch holds there are written before any check), is none."""
    try:
        out = json.loads(_file(records, repo, number, head).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    return isinstance(out, dict) and out.get("head") == head and bool(str(out.get("body") or "").strip())


def _write(board: Board, out: dict) -> dict:
    where = path(board, out["repo"], out["pr"], out["head"])
    where.parent.mkdir(parents=True, exist_ok=True)
    where.write_text(json.dumps(out, indent=2, ensure_ascii=False), encoding="utf-8")
    return out


def _full(head: str) -> None:
    if not FULL_SHA.fullmatch(head):
        raise TaskError("--head takes a full 40-character commit id")


def _unchecked(check: Optional[dict], named: List[int]) -> List[dict]:
    done = rows(check)
    return [b for b in (check or {}).get("held") or []
            if b["finding"] not in done and b["finding"] not in named]


def _command(number: int, head: str, finding: int) -> str:
    return (f"python -m tasks pr-hand-check-blocker --project <name> --pr {number} --head {head} "
            f"--finding {finding} --confirm|--refute --reason \"...\" --quote \"<code>\"")


def _refusal(check: dict, held: List[dict]) -> str:
    lines = [f"#{check['pr']} at {check['head'][:12]} has {len(held)} held blockers with no "
             f"confirm or refute row; record each, or name it with --unsettled N:"]
    for b in held:
        lines += [f"- finding {b['finding']}, {b['file']}: {b['quote']!r}",
                  f"  {_command(check['pr'], check['head'], b['finding'])}"]
    return "\n".join(lines)


def record(board: Board, repo: str, number: int, head: str, body: str,
           blockers: List[str], unsettled_named: Tuple[int, ...] = ()) -> dict:
    """Writes the hand check of the full commit id head, replacing one there
    and keeping the blockers pr-watch holds there with their rows; held
    blockers with no row and not named in unsettled_named refuse it, and so
    does a dispatcher job (job_guard)."""
    job_guard.refuse("a hand check")
    _full(head)
    if not body.strip():
        raise TaskError("the hand check's body is empty")
    if not all(b.strip() for b in blockers):
        raise TaskError("--blocker takes the blocker's text")
    prior = read(board, repo, number, head)
    if prior and (open_ := _unchecked(prior, list(unsettled_named))):
        raise TaskError(_refusal(prior, open_))
    out = {**(prior or {"repo": repo, "pr": number, "head": head}),
           "body": body.strip(), "blockers": [b.strip() for b in blockers],
           "recorded_utc": _now()}
    return _write(board, out)


def read(board: Board, repo: str, number: int, head: str) -> Optional[dict]:
    """The hand check recorded at exactly head, or None."""
    where = path(board, repo, number, head)
    if not where.is_file():
        return None
    out = json.loads(where.read_text(encoding="utf-8"))
    return out if isinstance(out, dict) and out.get("head") == head else None


def open_blockers(board: Board, repo: str, number: int, head: str) -> List[str]:
    """The blockers the hand check recorded at exactly head and left open."""
    return list((read(board, repo, number, head) or {}).get("blockers") or [])


def blocker_lines(blockers: List[str], width: int) -> List[str]:
    """Each blocker as `blocker file:line: text`, cut to width, so --only names it by its file:line."""
    out = []
    for text in blockers:
        said = " ".join(text.split())
        located = LOCATED.match(said)
        out.append(f"blocker {located.group(1)}: {located.group(2)[:width]}" if located
                   else f"blocker hand check: {said[:width]}")
    return out


def rows(check: Optional[dict]) -> Dict[int, dict]:
    """Each held blocker's confirm or refute, by finding."""
    return {r["finding"]: r for r in (check or {}).get("findings") or []}


def refutes(row: Optional[dict]) -> bool:
    """Whether a row refutes its blocker: refuted, by a person's hand check (source HAND) or by a
    settled comment (source SETTLED, with its settled entry); a row naming no source refutes
    nothing, as a row written past the commands has none."""
    if not row or row.get("verdict") != REFUTED:
        return False
    return row.get("source") == HAND or (row.get("source") == SETTLED and "settled" in row)


def unsettled(check: Optional[dict]) -> List[int]:
    """The held blockers no row refutes (refutes): confirmed or not checked yet."""
    done = rows(check)
    return sorted(b["finding"] for b in (check or {}).get("held") or [] if not refutes(done.get(b["finding"])))


def matched(check: Optional[dict], blockers: List[dict]) -> Dict[int, dict]:
    """The checks of the blockers held with the same file and quote."""
    held = {b["finding"]: (b["file"], b["quote"]) for b in (check or {}).get("held") or []}
    done = rows(check)
    return {b["finding"]: done[b["finding"]] for b in blockers if b["finding"] in done
            and held.get(b["finding"]) == (b["file"], b["quote"])}


def _hold(board: Board, repo: str, record: dict, check: Optional[dict],
          waiting: List[dict]) -> None:
    """Keeps each waiting blocker held at the record's head; one held under
    its number with another file or quote is replaced, and its check dropped."""
    out = check or {"repo": repo, "pr": record["pr"], "head": record["head"]}
    held = {b["finding"]: b for b in out.get("held") or []}
    new = {b["finding"]: {**_own(b), **({NOTE: b[NOTE]} if b.get(NOTE) else {})} for b in waiting
           if held.get(b["finding"]) is None or _own(held[b["finding"]]) != _own(b)}
    if new:
        out["held"] = sorted({**held, **new}.values(), key=lambda b: b["finding"])
        out["findings"] = [r for r in out.get("findings") or [] if r["finding"] not in new]
        out.setdefault("held_utc", _now())
        _write(board, out)


def settle(board: Board, repo: str, record: dict, blocker: dict, row: dict) -> None:
    """Records a blocker as refuted at the record's head by a settled comment
    code verified (pr_settled), holding it there and replacing an earlier
    settled row; a hand check's own row for it stays."""
    check = read(board, repo, record["pr"], record["head"]) or {
        "repo": repo, "pr": record["pr"], "head": record["head"]}
    mine = _own(blocker)
    held = {b["finding"]: b for b in check.get("held") or []}
    prior = rows(check).get(blocker["finding"])
    if blocker["finding"] in held and _own(held[blocker["finding"]]) == mine and prior \
            and "settled" not in prior:
        return
    held[blocker["finding"]] = mine
    check["held"] = sorted(held.values(), key=lambda b: b["finding"])
    check["findings"] = [r for r in check.get("findings") or []
                         if r["finding"] != blocker["finding"]] + [
        {"finding": blocker["finding"], "verdict": REFUTED, "recorded_utc": _now(), **row, "source": SETTLED}]
    check.setdefault("held_utc", _now())
    _write(board, check)


def gate(board: Board, repo: str, record: dict, view: dict, checks: dict, on: bool,
         release: Optional[Callable[[List[dict]], Tuple[dict, List[dict]]]] = None
         ) -> Tuple[dict, dict, List[dict]]:
    """The view with each blocker a hand check at the record's head refuted
    kept as a concern, checks with the head's hand checks as hand, and, when on,
    the blockers with no check, kept held at the head. A blocker with no
    check stays a blocker. release (ADR-0167) takes those blockers and returns the
    entry the record keeps under release and the checks of the ones it frees, which
    are not held and stay blockers."""
    if view["state"] != DONE:
        return view, checks, []
    check = read(board, repo, record["pr"], record["head"])
    result = view["result"]
    done = matched(check, result["blockers"])
    blockers = [b for b in result["blockers"] if not refutes(done.get(b["finding"]))]
    waiting = [b for b in blockers if b["finding"] not in done] if on else []
    if release and waiting:
        record["release"], released = release(waiting)
        checks = {**checks, "released": released}
        waiting = [b for b in waiting if b["finding"] not in {c["finding"] for c in released}]
    notes = {(n["finding"], n["file"], n["quote"]): n["why"]
             for n in checks.get("split_notes") or []}
    waiting = [{**b, NOTE: notes[key]} if (key := (b["finding"], b["file"], b["quote"])) in notes
               else b for b in waiting]
    if waiting:
        _hold(board, repo, record, check, waiting)
    hand = [{"finding": b["finding"], "file": b["file"], "quote": b["quote"],
             **{k: done[b["finding"]][k] for k in ("verdict", "reason")},
             "by_file": done[b["finding"]]["file"], "by_quote": done[b["finding"]]["quote"],
             **{k: done[b["finding"]][k] for k in ("settled", "source") if k in done[b["finding"]]}}
            for b in result["blockers"] if b["finding"] in done]
    if not hand:
        return view, checks, waiting
    settled = [b for b in result["blockers"] if b not in blockers and done[b["finding"]].get("source") == SETTLED]
    demoted = [{**b, "severity": "concern"} for b in result["blockers"] if b not in blockers + settled]
    concerns = sorted(list(result["concerns"]) + demoted, key=lambda i: i["finding"])
    return ({**view, "result": {**result, "blockers": blockers, "concerns": concerns,
                                **({"settled_only": settled} if settled else {})}},
            {**checks, "hand": hand}, waiting)


def waiting_line(waiting: List[dict], head: str) -> str:
    return (f"{WAITING}{len(waiting)} blockers at {head[:12]} "
            f"(findings {', '.join(str(b['finding']) for b in waiting)})")


def check_blocker(board: Board, proj: Project, number: int, head: str, finding: int,
                  verdict: str, reason: str, quote: str, file: Optional[str] = None) -> dict:
    """Records a blocker pr-watch holds at the full commit id head as
    confirmed or refuted by hand, with a one-line reason and a quote found
    verbatim in the file at head, the blocker's own file by default; a row
    for the finding there is replaced; returns the row and the findings still without one. A
    dispatcher job is refused (job_guard)."""
    job_guard.refuse("a hand check of a blocker")
    _full(head)
    if verdict not in (CONFIRMED, REFUTED):
        raise TaskError(f"the verdict is {CONFIRMED} or {REFUTED}")
    reason = reason.strip()
    if not reason or "\n" in reason:
        raise TaskError("--reason takes one line")
    check = read(board, proj.github, number, head)
    held = {b["finding"]: b for b in (check or {}).get("held") or []}
    if finding not in held:
        raise TaskError(f"finding {finding} is not a blocker pr-watch holds for a hand check of "
                        f"#{number} at {head[:12]}: pr-hand-check-waiting lists them")
    file = file or held[finding]["file"]
    try:
        text = proj.show(head, file)
    except ProjectError as exc:
        raise TaskError(f"{file} at {head[:12]} could not be read: {exc}") from None
    if not quote.strip() or quote not in text:
        raise TaskError(f"the quote is not verbatim in {file} at {head[:12]}")
    row = {"finding": finding, "verdict": verdict, "reason": reason, "file": file,
           "quote": quote, "recorded_utc": _now(), "source": HAND}
    check["findings"] = [r for r in check.get("findings") or [] if r["finding"] != finding]
    check["findings"].append(row)
    _write(board, check)
    return {"row": row, "unsettled": [_own(b) for b in _unchecked(check, [])]}


def waiting(board: Board, repo: str, actions: Optional[dict]) -> List[dict]:
    """Each blocker pr-watch holds for a hand check at the head of an open
    pull request in the action list, with no check yet."""
    out = []
    for item in (actions or {}).get("items", []):
        if item["what"] != "pull" or not item["state"].startswith(WAITING):
            continue
        check = read(board, repo, item["pr"], item["head"])
        done = rows(check)
        out += [{"pr": item["pr"], "head": item["head"], **b}
                for b in (check or {}).get("held") or [] if b["finding"] not in done]
    return out


def _fenced(text: str) -> str:
    fence = "`" * max(3, max((len(r) for r in re.findall(r"`+", text)), default=0) + 1)
    return "\n".join("  " + line for line in [fence, *text.splitlines(), fence])


def line(check: dict) -> str:
    said = ("holds: confirmed by hand" if check["verdict"] == CONFIRMED
            else "stands until a hand check: settled by comment only" if "settled" in check
            else "kept as a concern: refuted by hand")
    out = f"{said} from `{check['by_file']}`: {check['reason']}"
    return f"{out}\n\n{_fenced(check['by_quote'])}" if check["by_quote"].strip() else out
