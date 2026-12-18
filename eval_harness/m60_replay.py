"""M-60's replay of stored Havne heads: plan and dry run, post and read as shadow reads that post nothing, and the score; no read runs without --go."""

import argparse
import json
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, List, Optional, Tuple

from eval_harness import m60_sample
from tasks import kinds, pool_budget, pr_escapes, pr_review, worker_pool
from tasks.board import CLAIMED, OPEN, Board, TaskError
from tasks.projects import ProjectError, load_project

REGISTRATION = "79d9b7f"
LIGHT, LUMO = "light", "lumo"
READERS = (LIGHT, LUMO)
PATTERNS = {LIGHT: "m60-light-*", LUMO: "stdio*"}
CALLER = "m60-replay-{pr}"
ROUTE = pool_budget.REPLAY_ROUTE
PROJECT = "havne"


def manifest_path(board: Board, reader: str) -> Path:
    return board.dir.parent / "m60_replay" / f"{reader}.json"


def load_manifest(board: Board, reader: str) -> Optional[dict]:
    path = manifest_path(board, reader)
    return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else None


def save_manifest(board: Board, reader: str, manifest: dict) -> None:
    path = manifest_path(board, reader)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(manifest, indent=1) + "\n", encoding="utf-8")
    tmp.replace(path)


def original(board: Board, row: dict) -> Optional[dict]:
    """The stored task of the head's original read, or None when its file is gone."""
    try:
        return json.loads((board.dir / f"{row['task_id']}.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def plan(board: Board, project: str, classes: List[str],
         cutoff: str = m60_sample.CUTOFF) -> Tuple[dict, List[dict]]:
    """The registered sample's rows and a report of its heads, replay reads and estimated cost for the light model;
    posts nothing."""
    proj = load_project(project, board.projects_file)
    spec = pool_budget.pool_spec(board, project)
    rows = [r for r in m60_sample.select(m60_sample.heads(board, project, proj.github, cutoff))
            if r["class"] in classes]
    ledger = pool_budget.entries(pool_budget.ledger_path(board, project))
    est = m60_sample.estimate(rows, ledger, spec.strong, spec.light)
    gone = [r["head"][:12] for r in rows if original(board, r) is None]
    split = [r["head"][:12] for r in rows if (original(board, r) or {}).get("split")]
    per_class = {}
    for cls in classes:
        mine = [e for e in est if e["class"] == cls]
        per_class[cls] = {"heads": len(mine), "controls": sum(e["control"] for e in mine),
                          "valid_blockers": sum(len(r["valid"]) for r in rows if r["class"] == cls),
                          "estimated_usd": round(sum(e["usd"] for e in mine), 2),
                          "from_class_mean": sum(e["from"] == "class mean" for e in mine)}
    by_head = {e["head"]: e for e in est}
    report = {"registration": REGISTRATION, "cutoff": cutoff, "light_model": spec.light, "classes": per_class,
              "heads": [{"class": r["class"], "pr": r["pr"], "head": r["head"][:12], "read": r["read"],
                         "control": r["control"], "valid_blockers": len(r["valid"]),
                         "est_usd": by_head[r["head"]]["usd"]} for r in rows],
              "originals_missing": gone, "originals_split": split,
              "estimated_usd": round(sum(e["usd"] for e in est), 2)}
    return report, rows


def post(board: Board, project: str, reader: str, row: dict) -> dict:
    """A shadow read of the head with the original read's payload at its commit, held for the reader's workers and
    posted by m60-replay-N, so no GitHub review, record or pull request count sees it; the task id and any worktree made."""
    proj = load_project(project, board.projects_file)
    orig = original(board, row)
    if orig is None:
        raise TaskError(f"the original read {row['task_id']} is not on the board")
    made = pr_review._checkout(proj, row["pr"], orig["commit"])
    try:
        out = board.submit(kinds.LARGE_DIFF_READ, project, orig["commit"], orig["payload"],
                           caller=CALLER.format(pr=row["pr"]), workers=[PATTERNS[reader]])
    except TaskError:
        if made:
            proj.remove_worktree(made, orig["commit"])
        raise
    return {"replay_task": out["task_id"], **({"worktree": str(made)} if made else {})}


def read_light(board: Board, project: str, row: dict, run: Callable = subprocess.run,
               timeout: float = worker_pool.CALL_TIMEOUT_S) -> dict:
    """Answers one posted replay on the pool's light model under a worker of its own, and adds its calls to the pool
    ledger as route m60, which the day cap and the sample cap do not count."""
    spec = pool_budget.pool_spec(board, project)._replace(prefix="m60-light-")
    task = {"task_id": row["replay_task"], "poster": CALLER.format(pr=row["pr"]), "commit": row["head"]}
    got = worker_pool.read_one(board, project, spec, task, spec.light, run, timeout)
    if got.get("calls") or got.get("fault"):
        pool_budget.append(pool_budget.ledger_path(board, project), [pool_budget.entry(
            {**got, "pr": row["pr"], "route": ROUTE}, datetime.now(timezone.utc))])
    return got


def spent(board: Board, project: str, manifest: dict) -> float:
    ledger = pool_budget.entries(pool_budget.ledger_path(board, project))
    return sum(m60_sample.costs(ledger, [r.get("replay_task") for r in manifest["rows"]]).values())


def busy(board: Board, row: dict) -> bool:
    """Whether another open or claimed task is at the row's commit, so its worktree stays."""
    return any(t["commit"][:12] == row["head"][:12] and t["task_id"] != row.get("replay_task")
               for state in (OPEN, CLAIMED) for t in board.list(state, 10 ** 6))


def release(board: Board, project: str, row: dict, extra: Optional[Path] = None) -> Optional[str]:
    """Removes the worktree the replay's posting made, and one made to read it again, once no other task is at the
    commit; None when it is gone or kept for a task, else why it stayed."""
    paths = [Path(p) for p in (row.get("worktree"), extra) if p]
    if not paths:
        return None
    if busy(board, row):
        row.setdefault("worktree", str(paths[0]))
        return None
    proj = load_project(project, board.projects_file)
    try:
        for path in dict.fromkeys(paths):
            proj.remove_worktree(path, row["head"])
    except ProjectError as exc:
        return f"kept {paths[0]}: {exc}"
    row.pop("worktree", None)
    return None


def read_and_release(board: Board, project: str, row: dict, run: Callable) -> dict:
    """The light read of one posted replay, in a worktree remade if the posting's is gone, removed after the read
    whether it finished or failed; a failed read stays open for a rerun."""
    proj = load_project(project, board.projects_file)
    made = pr_review._checkout(proj, row["pr"], row["head"])
    try:
        return read_light(board, project, row, run)
    finally:
        row["why_kept"] = release(board, project, row, made)


def run_reads(board: Board, project: str, reader: str, rows: List[dict], max_usd: float,
              run: Callable = subprocess.run) -> dict:
    """Posts each head's shadow read once, kept in the reader's manifest, and for the light model answers each
    open one until max_usd is spent; the Lumo worker answers its own. Resumes a manifest, never re-posts a head.
    A worktree made for a replay is removed once its task is over."""
    manifest = load_manifest(board, reader) or {"registration": REGISTRATION, "reader": reader, "rows": []}
    have = {r["head"] for r in manifest["rows"]}
    manifest["rows"] += [dict(r) for r in rows if r["head"] not in have]
    mine = {r["head"] for r in rows}
    notes: List[str] = []
    for row in manifest["rows"]:
        if row["head"] in mine and not row.get("replay_task"):
            try:
                row.update(post(board, project, reader, row))
            except (TaskError, ProjectError) as exc:
                notes.append(f"#{row['pr']} {row['head'][:12]}: not posted: {exc}")
            save_manifest(board, reader, manifest)
    if reader == LIGHT:
        for row in manifest["rows"]:
            if (row["head"] not in mine or not row.get("replay_task")
                    or m60_sample.outcome(board, row["replay_task"])["state"] != "open"):
                continue
            if spent(board, project, manifest) >= max_usd:
                notes.append(f"stopped at ${max_usd:g}: the rest wait for a later run")
                break
            got = read_and_release(board, project, row, run)
            save_manifest(board, reader, manifest)
            if got["outcome"] != "done":
                notes.append(f"#{row['pr']} {row['head'][:12]}: {got['outcome']}: {got.get('why', '')}")
    for row in manifest["rows"]:
        if row.get("worktree") and m60_sample.outcome(board, row.get("replay_task"))["state"] not in (OPEN, CLAIMED):
            row["why_kept"] = release(board, project, row)
    save_manifest(board, reader, manifest)
    notes += [f"#{r['pr']} {r['head'][:12]}: {r['why_kept']}" for r in manifest["rows"] if r.get("why_kept")]
    return {"reader": reader, "posted": sum(bool(r.get("replay_task")) for r in manifest["rows"]),
            "of": len(manifest["rows"]), "spent_usd": round(spent(board, project, manifest), 4), "notes": notes}


def scored(board: Board, project: str, reader: str, ref: str, fetch: bool) -> dict:
    manifest = load_manifest(board, reader)
    if manifest is None:
        raise TaskError(f"no replay manifest for the {reader} reader: nothing was posted")
    proj = load_project(project, board.projects_file)
    rows = manifest["rows"]
    stale = None
    if fetch:
        stale = pr_escapes.refresh(proj, ref)
    escapes = m60_sample.escape_paths(proj, ref, {r["pr"] for r in rows})
    ids = [r.get("replay_task") for r in rows]
    outcomes = {i: m60_sample.outcome(board, i) for i in ids if i}
    ledger = pool_budget.entries(pool_budget.ledger_path(board, project))
    return {"registration": REGISTRATION, "reader": reader, "ref": ref, "not_fetched": stale,
            "classes": m60_sample.score(rows, outcomes, m60_sample.costs(ledger, ids), escapes)}


def main(argv=None, board: Optional[Board] = None, run: Callable = subprocess.run) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--project", default=PROJECT)
    sub = ap.add_subparsers(dest="cmd", required=True)
    go = sub.add_parser("run", help="post the shadow reads and, for the light model, answer them")
    go.add_argument("--reader", choices=READERS, default=LIGHT)
    go.add_argument("--class", dest="classes", action="append", choices=m60_sample.CLASSES)
    go.add_argument("--dry-run", action="store_true", help="list the heads, reads and estimated cost; post nothing")
    go.add_argument("--go", action="store_true", help="post and read for real")
    go.add_argument("--max-usd", type=float, help="the pool's dollars this run may spend on reads")
    sc = sub.add_parser("score", help="score a reader's replays: recovery, escape-linked misses, cost, the ship rule")
    sc.add_argument("--reader", choices=READERS, default=LIGHT)
    sc.add_argument("--ref", default="origin/main")
    sc.add_argument("--fetch", action="store_true", help="fetch the ref from origin first")
    args = ap.parse_args(argv)
    board = board or Board()
    try:
        if args.cmd == "score":
            out = scored(board, args.project, args.reader, args.ref, args.fetch)
        else:
            classes = args.classes or list(m60_sample.CLASSES)
            out, rows = plan(board, args.project, classes)
            if args.go and not args.dry_run:
                if args.reader == LIGHT and not args.max_usd:
                    raise TaskError("--go with the light model needs --max-usd")
                out = run_reads(board, args.project, args.reader, rows, args.max_usd or 0.0, run)
            elif not args.dry_run:
                raise TaskError("pass --dry-run to plan, or --go to post and read")
    except (TaskError, ProjectError, OSError, ValueError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2
    print(json.dumps(out, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
