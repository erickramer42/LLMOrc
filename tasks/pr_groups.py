"""A pull request read cut by moves that is still over the file cap, read in groups of files at the head and combined into one answer (ADR-0013); git through the project and the board's records, no network."""

from typing import Callable, Dict, List, Optional, Tuple

from tasks import board_context, board_moves, board_split, kinds, pr_moves
from tasks.board import CLAIMED, DONE, FAILED, OPEN, WITHDRAWN, Board
from tasks.pr_rules import SIDE_B
from tasks.projects import Project, ProjectError

FIRST = 3
MAX_GROUPS = 12


def shift(index: int) -> int:
    """The finding-number offset of the read's index-th group (0 is the read itself)."""
    return 0 if index == 0 else (FIRST + index - 1) * SIDE_B


def source_index(finding: int) -> Optional[int]:
    """The group index a finding of the read's view came from, None for the sides and full read."""
    at = finding // SIDE_B
    return at - FIRST + 1 if at >= FIRST else None


def ids(record: dict) -> List[str]:
    """Every group's task, the read's own first."""
    return [record["task_id"], *(record.get("group_tasks") or [])] if record.get("group_tasks") \
        else []


def _chunks(paths: List[str], size: int) -> List[List[str]]:
    by_top: Dict[str, List[str]] = {}
    for path in paths:
        by_top.setdefault(path.split("/")[0] if "/" in path else "", []).append(path)
    out: List[List[str]] = []
    cur: List[str] = []
    for top in sorted(by_top):
        mine = by_top[top]
        if cur and len(cur) + len(mine) > size:
            out.append(cur)
            cur = []
        while len(mine) > size:
            out.append(mine[:size])
            mine = mine[size:]
        cur += mine
    return out + ([cur] if cur else [])


def _sections(text: str) -> Dict[str, tuple]:
    return {f.path: (f.header, f.hunks) for f in board_context.file_diffs(text)}


def plan(proj: Project, base: str, head: str) -> Optional[dict]:
    """The read of base..head in groups when the moves cut leaves it within the line cap and
    over the file cap: {record, groups: [{whole, deleted, moves}]}, each group at most
    MAX_DIFF_FILES files, files of one top folder together, and each group's cut diff equal to
    its files' part of the whole cut; None when moves are off, the cut fits (pr_moves.plan reads
    it), it is over the line cap, or any group's diff differs from the cut's."""
    got = pr_moves.cut(proj, base, head)
    if not got:
        return None
    payload, text = got
    try:
        shown = board_moves.reduce(text, payload, lambda p: proj.show(head, p))
        rows = board_split.file_lines(shown)
        lines = sum(n for _, n, _ in rows)
        if (not shown.strip() or not lines or lines > kinds.MAX_DIFF_LINES
                or len(rows) <= kinds.MAX_DIFF_FILES):
            return None
        chunks = _chunks([p for p, _, _ in rows], kinds.MAX_DIFF_FILES)
        if len(chunks) > MAX_GROUPS:
            return None
        gone = {p for p, _, deleted in rows if deleted}
        old = {f.path: pr_moves.old_path(f) for f in board_context.file_diffs(text)}
        cut = _sections(shown)
        groups = []
        for members in chunks:
            whole = [p for p in members if p not in gone]
            deleted = [p for p in members if p in gone] + [
                old[p] for p in whole if old.get(p) not in (None, p)]
            moves = {"context": payload["context"], "unmatched": payload["unmatched"],
                     "files": {p: payload["files"][p] for p in members},
                     "blocks": [b for b in payload["blocks"] if b["to"] in members]}
            if not whole:
                return None
            part = _sections(board_moves.reduce(
                proj.diff(base, head, whole + deleted)[0], moves, lambda p: proj.show(head, p)))
            if part != {p: cut[p] for p in members}:
                return None
            groups.append({"whole": whole, "deleted": list(dict.fromkeys(deleted)),
                           "moves": moves})
    except (ProjectError, KeyError):
        return None
    record = {"unmatched": payload["unmatched"], "context": payload["context"],
              "read_lines": lines, "read_files": len(rows), "blocks": payload["blocks"],
              "groups": len(groups)}
    return {"record": record, "groups": groups}


def carried(earlier: List[dict], groups: List[dict]) -> List[List[int]]:
    """Each group's share of the read's earlier findings, as indices into earlier: those whose
    file the group reads whole or deleted, and on every group those no group's files hold."""
    files = [set(g["whole"]) | set(g["deleted"]) for g in groups]
    loose = [k for k, f in enumerate(earlier) if not any(f["file"] in mine for mine in files)]
    return [sorted([k for k, f in enumerate(earlier) if f["file"] in mine] + loose)
            for mine in files]


def payloads(base_payload: dict, groups: List[dict],
             shares: Optional[List[List[int]]] = None) -> List[dict]:
    """Each group's task payload: the read's own, the group's files whole and its cut, the
    first files of the other groups it does not read as elsewhere, and its share (carried) of
    the read's earlier findings."""
    earlier = base_payload.get("earlier") or []
    shares = shares if shares is not None else carried(earlier, groups)
    out = []
    for k, g in enumerate(groups):
        rest = [p for j, o in enumerate(groups) if j != k for p in o["whole"]]
        out.append({**base_payload, "whole": g["whole"], "moves": g["moves"],
                    "earlier": [earlier[i] for i in shares[k]],
                    **({"deleted": g["deleted"]} if g["deleted"] else {}),
                    **({"elsewhere": rest[:kinds.MAX_DIFF_FILES]} if rest else {})})
    return out


def earlier(record: dict, results: List[dict]) -> Optional[dict]:
    """The groups' verdicts on the read's earlier findings, each numbered by its index in the
    record's earlier_findings; None when it has none. A finding passes only when every group that
    carried it (group_earlier) answered fixed or refuted, as refuted when any said so, so a blocker
    drops only on every carrier's fixed; with no readable share map every finding stands."""
    findings = record.get("earlier_findings") or []
    if not findings:
        return None
    out: Dict[str, List[dict]] = {v: [] for v in kinds.EARLIER_VERDICTS}
    shares = record.get("group_earlier")
    if not (isinstance(shares, list) and len(shares) == len(results)
            and all(isinstance(s, list) for s in shares)):
        return out
    answers: Dict[int, List[Optional[dict]]] = {}
    for share, result in zip(shares, results):
        got = {i["earlier"]: i for found in ((result or {}).get("earlier") or {}).values()
               for i in found}
        for j, k in enumerate(share):
            if isinstance(k, int) and not isinstance(k, bool) and 0 <= k < len(findings):
                answers.setdefault(k, []).append(got.get(j))
    for k in sorted(answers):
        said = answers[k]
        passed = [i for i in said if i and i["verdict"] in ("fixed", "refuted")]
        if len(passed) < len(said):
            item = next((i for i in said if i and i["verdict"] == "stands"), None)
        else:
            item = next((i for i in passed if i["verdict"] == "refuted"), passed[0])
        if item:
            out[item["verdict"]].append({**item, "earlier": k, "finding": kinds.MAX_FINDINGS + k})
    return out


def state(board: Board, record: dict) -> str:
    """The read's state from its groups': failed when one failed, withdrawn when one was
    withdrawn, done when all are, else claimed once any was claimed or answered, else open."""
    return _settle([board.peek(t)["state"] for t in ids(record)])


def _settle(states: List[str]) -> str:
    for bad in (FAILED, WITHDRAWN):
        if bad in states:
            return bad
    if all(s == DONE for s in states):
        return DONE
    return CLAIMED if any(s in (CLAIMED, DONE) for s in states) else OPEN


def view(record: dict, get: Callable[[str], dict], union: Callable[[List[Tuple[str, dict, str]]],
                                                                   dict]) -> dict:
    """One view of the read's groups: the first group's task fields, the state of all, a row
    per group, the first failure's reason, and the groups' union once all are done, with their
    verdicts on the read's earlier findings (earlier)."""
    views = [get(t) for t in ids(record)]
    rows = [{"group": k + 1, "task_id": v["task_id"], "state": v["state"],
             "worker": v.get("worker"),
             "why": v.get("failure") or (v.get("withdrawn") or {}).get("reason") or ""}
            for k, v in enumerate(views)]
    settled = _settle([r["state"] for r in rows])
    out = {**{k: v for k, v in views[0].items() if k not in ("result", "failure", "worker")},
           "state": settled, "groups": rows}
    if settled in (FAILED, WITHDRAWN):
        return {**out, "failure": "; ".join(f"group {r['group']}: {r['why'] or r['state']}"
                                            for r in rows if r["state"] in (FAILED, WITHDRAWN))}
    if settled != DONE:
        return out
    result = union([(f"G{k}", v["result"], v["task_id"]) for k, v in enumerate(views)])
    verdicts = earlier(record, [v["result"] for v in views])
    return {**out, "worker": views[0].get("worker"),
            "result": {**result, **({"earlier": verdicts} if verdicts is not None else {})}}


def readers(view: dict, name: Callable[[Optional[str]], str]) -> str:
    who = " and ".join(dict.fromkeys(name(r["worker"]) for r in view["groups"]))
    return (f"read by {who} in {len(view['groups'])} groups of files "
            f"({', '.join(r['task_id'] for r in view['groups'])})")
