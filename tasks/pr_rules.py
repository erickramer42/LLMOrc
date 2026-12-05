"""How a pull request read's findings count toward its review, review rules r5 (ADR-0013): delta reads, earlier findings, frozen code, follow-up rows and what a posted review keeps; reads git through the project, no network."""

import json
import re
from pathlib import Path
from typing import Callable, Dict, List, Optional, Set, Tuple

from diff_reader import IDENT, code_like
from tasks import kinds
from tasks.board import DONE, Board, TaskError
from tasks.projects import Project, ProjectError, _glob

REVIEW_RULES = "r5"
SIDE_B = 2 * kinds.MAX_FINDINGS
SCOPED = 2 * SIDE_B
FROZEN = "frozen code"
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


def quote_lines(text: Optional[str], quote: str) -> Set[int]:
    """The lines of the file the quote spans, by its first and last
    non-blank lines with whitespace collapsed; empty when not found."""
    want = [" ".join(q.split()) for q in quote.splitlines() if q.strip()]
    if not text or not want:
        return set()
    have = [" ".join(line.split()) for line in text.splitlines()]
    for n in range(len(have)):
        if have[n] == want[0]:
            end, k = n, 1
            for m in range(n + 1, len(have)):
                if k == len(want):
                    break
                if have[m] == want[k]:
                    end, k = m, k + 1
                elif have[m]:
                    break
            if k == len(want):
                return set(range(n + 1, end + 2))
    return set()


def plan(proj: Project, records: List[dict], head: str, pr_lines: int = 0) -> dict:
    """A new head's read (ADR-0024): full for the pull request's first read,
    else a delta from the last reviewed read's head with the findings that
    stood after it; full when that head is not an ancestor, the commits
    since it hold a merge or change nothing, it kept no standing list, or
    the changed lines since the last reviewed full read pass FULL_LINES or
    half of the pull request's pr_lines."""
    reads = [r for r in records if r.get("task_id") and r["head"] != head]
    number = len(reads) + 1
    full = {"read": "full", "round": number}
    if number == 1:
        return full
    done = [r for r in reads if r.get("review") and "standing" in r]
    if not done:
        return full
    last = max(done, key=_latest)
    try:
        if (proj.git("merge-base", last["head"], head).strip() != last["head"]
                or proj.git("rev-list", "--merges", f"{last['head']}..{head}").strip()
                or not proj.diff(last["head"], head)[0].strip()
                or _grown(proj, reads, head, pr_lines)):
            return full
    except ProjectError:
        return full
    return {"read": "delta", "round": number, "delta_from": last["head"],
            "earlier_findings": [{k: f[k] for k in STANDING_KEYS} for f in last["standing"]]}


def _latest(record: dict) -> Tuple[str, int]:
    return record["review"]["posted_utc"], record.get("round", 0)


def _grown(proj: Project, reads: List[dict], head: str, pr_lines: int) -> bool:
    """Whether the change since the last reviewed full read passes the size
    line, or there is no reviewed full read."""
    fulls = [r for r in reads if r.get("review") and r.get("read", "full") == "full"]
    if not fulls:
        return True
    lines = proj.diff(max(fulls, key=_latest)["head"], head)[2]
    return lines > FULL_LINES or 2 * lines > pr_lines > 0


def is_new(finding: int) -> bool:
    """A finding the read made, not an earlier one it judged; either side's."""
    return finding % SIDE_B < kinds.MAX_FINDINGS


def sent(board: Board, view: dict, unverified: dict) -> Optional[dict]:
    """The item a worker sent for an unverified finding."""
    return unverified.get("item") or board.sent_item(view["task_id"], unverified["finding"])


def frozen(board: Board, proj: Project, records: List[dict], head: str,
           view_of: Optional[Callable[[dict], dict]] = None) -> dict:
    """frozen_from, the head of the pull request's first full read that was
    done and reviewed, with frozen_files, the files that read changed and
    marked read in full (by both first readers), and frozen_partial, those
    it changed and did not; empty at that head, when the read predates the
    marks, rests on one of two first readers, or git cannot diff it."""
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
            changed = proj.diff(r["base"], r["head"])[1]
        except ProjectError:
            return {}
        part = sorted(set(result.get("partial_any", result["partial"]))
                      | set(kinds.partial(result.get("note") or "", changed)))
        return {"frozen_from": r["head"], "frozen_files": [p for p in changed if p not in part],
                "frozen_partial": part}
    return {}


def _spans(proj: Project, head: str, item: dict) -> Set[int]:
    try:
        return quote_lines(proj.show(head, item["file"]), item["quote"])
    except ProjectError:
        return set()


def _follow_up(item: dict, proj: Project, labeled: bool, lines: Optional[Dict[str, Set[int]]],
               head: str, frozen: Optional[Tuple[str, Dict[str, Set[int]], Set[str]]] = None
               ) -> Optional[str]:
    """Why a passed new finding is a follow-up row, or None when it holds.
    lines: what a delta read under r2 changed; frozen: the first full read's
    head, what changed since it and the files it read in full."""
    if lines is not None and not _spans(proj, head, item) & lines.get(item["file"], set()):
        return "outside the change since the last read"
    if item["severity"] != "concern":
        return None
    if is_prose(item["quote"], item["file"]):
        return "it quotes comments or prose"
    if matches(item["file"], proj.follow_up_paths) and not (
            labeled and matches(item["file"], proj.test_paths)):
        return "its file is documentation, a changelog or a test"
    if frozen is not None and item["file"] in frozen[2]:
        spans = _spans(proj, head, item)
        if spans and not spans & frozen[1].get(item["file"], set()):
            return f"{FROZEN}: unchanged since the first full read at {frozen[0][:12]}"
    return None


def _changed(proj: Project, record: dict) -> Tuple[
        Optional[Dict[str, Set[int]]], Optional[Tuple[str, Dict[str, Set[int]], Set[str]]]]:
    """(a delta read's lines under r2, frozen code's base and lines); a
    record with frozen_from takes frozen code alone, and none when git cannot
    diff from it."""
    base = record.get("frozen_from")
    if base:
        try:
            return None, (base, touched(proj, base, record["head"]),
                          set(record.get("frozen_files") or []))
        except ProjectError:
            return None, None
    if record.get("read") == "delta":
        return touched(proj, record["delta_from"], record["head"]), None
    return None, None


def _earlier(record: dict, result: dict) -> Tuple[List[dict], List[dict]]:
    """(the earlier findings that stand, as items numbered past MAX_FINDINGS,
    those that dropped with the item that dropped them)."""
    verdicts = result.get("earlier") or {}
    passed = {i["earlier"]: i for v in ("fixed", "refuted") for i in verdicts.get(v, [])}
    stand, dropped = [], []
    for k, f in enumerate(record.get("earlier_findings") or []):
        item = passed.get(k)
        if item and (item["verdict"] == "fixed" or f["severity"] == "concern"):
            dropped.append({**f, "earlier": k, "by": item})
        else:
            stand.append({**f, "finding": kinds.MAX_FINDINGS + k, "earlier": k})
    return stand, dropped


def apply(board: Board, proj: Project, record: dict, view: dict, labeled: bool,
          confirmed) -> Tuple[dict, dict]:
    """The view whose result holds only what holds the review under r3, and
    the rows: follow-ups (new findings that do not hold, unverified ones
    not confirmed) and earlier findings dropped."""
    if view["state"] != DONE:
        return view, {"followups": [], "dropped": []}
    result = view["result"]
    lines, frozen = _changed(proj, record)
    held: Dict[str, List[dict]] = {"blockers": [], "concerns": []}
    followups = []
    for key in ("blockers", "concerns"):
        for item in result.get(key) or []:
            why = _follow_up(item, proj, labeled, lines, record["head"], frozen)
            (followups.append({**item, "why": why}) if why else held[key].append(item))
    for u in result.get("unverified") or []:
        item = sent(board, view, u)
        if is_new(u["finding"]) and u["finding"] not in confirmed and item:
            followups.append({**item, "why": f"unverified: {u['why']}"})
    stand, dropped = _earlier(record, result)
    held["blockers"] += [f for f in stand if f["severity"] == "blocker"]
    held["concerns"] += [f for f in stand if f["severity"] == "concern"]
    kept = [u for u in result.get("unverified") or [] if u["finding"] in confirmed]
    return ({**view, "result": {**result, **held, "unverified": kept}},
            {"followups": followups, "dropped": dropped})


def refutations(board: Board, view: dict, record: dict, refuted: Dict[int, str],
                confirmed) -> Tuple[dict, List[Tuple[dict, str]]]:
    """The view less the blockers refuted by hand, and each blocker or concern
    that holds it refuted by hand at the head with how: those given, and
    those the posted review kept by hand (a re-read's never). A blocker
    drops only this way or as fixed."""
    kept = {r["finding"]: r["how"] for r in (record.get("review") or {}).get("refuted") or []
            if "by" not in r}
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
    if any(b["finding"] in gone for b in result.get("blockers") or []):
        blockers = [b for b in result["blockers"] if b["finding"] not in gone]
        view = {**view, "result": {**result, "blockers": blockers}}
    return view, out


def body_lines(rows: dict, line_of) -> List[str]:
    """The review's follow-up rows and the earlier findings dropped."""
    out = []
    if rows["followups"]:
        out += ["", "Follow-ups (these do not hold this review):", ""]
        out += [f"- `{_where(f, line_of)}`: {f['claim']} ({f['why']})" for f in rows["followups"]]
    if rows["dropped"]:
        out += ["", "Earlier findings this push fixed or refuted:", ""]
        out += [f"- `{_where(f, line_of)}`: {f['claim']} {f['by']['verdict'].capitalize()}: "
                f"{f['by']['reason']}" for f in rows["dropped"]]
    return out


def _where(item: dict, line_of) -> str:
    line = line_of(item["file"], item["quote"])
    return f"{item['file']}:{line}" if line else item["file"]


def keep_refuted(record: dict, in_part: List[str], gone: List[Tuple[dict, str]],
                 reread: Optional[Tuple[str, List[Tuple[dict, dict]]]],
                 hand: Optional[dict] = None) -> None:
    """Keeps on the posted review the files read in part, the full read by
    hand, and each refuted concern with how, a re-read's with its task,
    quote and reason; marks the re-read posted."""
    if in_part:
        record["review"]["read_in_part"] = in_part
    if hand:
        record["review"]["read_by_hand"] = hand
    rows = [{"finding": i["finding"], "how": how} for i, how in gone]
    if reread:
        rows += [{"finding": c["finding"], "how": f"re-read {reread[0]}: {r['reason']}",
                  "by": reread[0], "file": r["file"], "quote": r["quote"]} for c, r in reread[1]]
        for row in record.get("rereads") or []:
            row["settled"] = "posted" if row["task_id"] == reread[0] else row.get("settled")
    if rows:
        record["review"]["refuted"] = rows


def hand_read(proj: Project, record: dict, view: dict,
              given: Optional[Tuple[List[str], str]]) -> Tuple[Optional[dict], List[str]]:
    """The full read by hand at this head with nothing found, given now or
    kept on the posted review, as its files and how, and the files the read
    had in part that it does not name; `all` names every file of the read's diff."""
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


def refuse_hand_read(labeled: bool, view: dict, approves: bool, event: str, why: str) -> None:
    """Refuses a full read by hand that lifts no hold: on a pull request
    without the safety or abi label, on a read with no file in part, and
    one after which the review is not an approval (a file read in part left
    unnamed, a concern, one of two first readers)."""
    result = view.get("result") or {}
    if not labeled:
        raise TaskError("a full read by hand lifts only a safety or abi hold, and this pull "
                        "request has neither label; nothing was posted")
    if "partial" in result and not result["partial"]:
        raise TaskError("the read had no file in part, so a full read by hand lifts nothing; "
                        "nothing was posted")
    if not approves:
        raise TaskError(f"the full read by hand leaves this review a {event}: {why} "
                        "Nothing was posted.")


def hand_lines(hand: Optional[dict]) -> List[str]:
    if not hand:
        return []
    return ["", "Read in full by hand at this head, with nothing found: "
                f"{', '.join(hand['files'])}. How: {hand['how']}"]


def followups_path(board: Board, repo: str) -> Path:
    return board.dir.parent / "pr_reviews" / f"{repo.replace('/', '__')}.followups.jsonl"


def keep(board: Board, record: dict, view: dict, rows: dict, gone: List[Tuple[dict, str]]) -> None:
    """Keeps the rules, the follow-ups, the blockers' checks and what stands
    on the posted review's record, and appends each follow-up for the hand
    labels (ADR-0002, Thirty-Third Measurement)."""
    record["review"]["review_rules"] = REVIEW_RULES
    if rows.get("checks"):
        record["review"]["checks"] = rows["checks"]
    record["review"]["followups"] = [{k: f.get(k) for k in ("finding", "severity", "file",
                                                            "quote", "claim", "why")}
                                     for f in rows["followups"]]
    refuted = {i["finding"] for i, _ in gone}
    result = view.get("result") or {}
    record["standing"] = [{k: f[k] for k in STANDING_KEYS}
                          for f in (result.get("blockers") or []) + (result.get("concerns") or [])
                          if f["finding"] not in refuted]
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
