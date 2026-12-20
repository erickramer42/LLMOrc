"""The unowned work a round lists: green origin branches with no pull request, idle dirty worktrees, ended dispatch jobs with no pull request and unresumed prune archives, read only (ADR-0081)."""

import re
from pathlib import Path

from agent_tools import ci, lane_status, owner, prune, prune_archive
from agent_tools.logtext import shorten
from tasks import dispatch_config, dispatch_state

LINE_CHARS = 110
ENDED = ("blocked", "unfinished", "stopped", "failed", "unverified", "lost")
DAY_SUFFIX = re.compile(r"-\d{8}$")
RUNS = "actions/runs?event=push&per_page=100"


def green_heads(runs: list[dict]) -> set[str]:
    """The commits at which every workflow that ran for them succeeded, a workflow's newest run counting."""
    by_sha: dict[str, list[dict]] = {}
    for run in runs:
        by_sha.setdefault(run.get("head_sha") or "", []).append(run)
    return {sha for sha, rows in by_sha.items() if sha and all(
        f.newest.get("status") == "completed" and f.newest.get("conclusion") == "success" for f in ci.flows(rows))}


def branch_lines(heads: dict[str, str], pulls: list[dict], landed: set[str], kept: set[str], green: set[str]) -> list[str]:
    """One line for each origin branch at a green head with no pull request in any state that the trunk does not already hold."""
    has_pull = {p["headRefName"] for p in pulls}
    return [f"branch {name} green at {sha[:8]}, no pull request: open one" for name, sha in sorted(heads.items())
            if name not in kept and name not in has_pull and name not in landed and sha in green]


def worktree_lines(trees: list[owner.Tree], dirty: dict[str, str], held: set[str], idle: dict[str, float | None],
                   hours: float, live: set[str]) -> list[str]:
    """One line for each worktree with uncommitted paths that no lane file, Sessions row or running job holds and that has been quiet for hours."""
    out = []
    for tree in trees[1:]:
        quiet = idle.get(tree.path)
        if tree.prunable or tree.path in held or tree.path in live or tree.path not in dirty or quiet is None or quiet < hours:
            continue
        out.append(f"worktree {Path(tree.path).name} {dirty[tree.path]}, idle {quiet:.0f} h: commit it or run prune --auto")
    return out


def job_lines(records: list[dict]) -> list[str]:
    """One line for the newest record of each dispatch item that ended with no pull request."""
    newest: dict[str, dict] = {}
    for rec in records:
        if rec["item"] not in newest or rec["round"] > newest[rec["item"]]["round"]:
            newest[rec["item"]] = rec
    out = []
    for rec in newest.values():
        if rec["state"] in ENDED and not rec.get("pr"):
            note = " (" + rec["note"] + ")" if rec.get("note") else ""
            todo = f"finish it in {rec.get('worktree') or 'its worktree'}" if rec["state"] == "unfinished" else "read its log and run dispatch fix or drop it"
            out.append(f"job {rec['item']} {rec['state']}{note}, no pull request: {todo}")
    return out


def archive_lines(refs: dict[str, str], alive: set[str], saved: set[str]) -> list[str]:
    """One line for each refs/archive ref with a saved tar of a dirty tree whose branch name no branch, worktree or pull request uses now."""
    out = []
    for ref in sorted(refs):
        label = ref.removeprefix(prune_archive.REF_PREFIX)
        base = DAY_SUFFIX.sub("", label)
        if prune_archive._safe(base) in saved and base not in alive:
            out.append(f"archive {label} at {refs[ref][:8]}, not resumed: git switch -c {label} {ref}, or delete the ref")
    return out


def _saved(folder: Path | None) -> set[str]:
    if folder is None or not folder.is_dir():
        return set()
    return {re.sub(r"-\d{8}-\d{6}\.tar\.gz$", "", p.name) for p in folder.glob("*.tar.gz")}


def _heads(root, rows: str) -> dict[str, str]:
    out = {}
    for row in rows.splitlines():
        sha, _, ref = row.partition("\t")
        if ref.startswith("refs/heads/"):
            out[ref.removeprefix("refs/heads/")] = sha
    return out


def read(proj, records: Path, run, ci_gh, pulls: list[dict], now: float) -> list[str]:
    """Every orphan line of the four sources; a source that cannot be read raises."""
    root = proj.root
    trunk = lane_status.trunk_name(root, run)
    heads = _heads(root, prune._git(root, ["ls-remote", "--heads", prune.REMOTE], run))
    merged = set(prune._git(root, ["branch", "-r", "--merged", trunk, "--format=%(refname:short)"], run).split())
    landed = {m.removeprefix(f"{prune.REMOTE}/") for m in merged}
    kept = set(prune.ALWAYS_KEPT) | {p["baseRefName"] for p in pulls} | {trunk.removeprefix(f"{prune.REMOTE}/")}
    runs = (ci_gh.json(RUNS) or {}).get("workflow_runs") or []
    lines = branch_lines(heads, pulls, landed, kept, green_heads(runs))
    trees = owner.parse_trees(prune._git(root, ["worktree", "list", "--porcelain"], run))
    folder, _, hours = prune_archive.settings(proj)
    folder = folder or records / "prune" / "archive" / proj.name
    rows = prune._rows(proj)
    marks = lane_status.lane_marks(trees)
    number_branch = {p["number"]: p["headRefName"] for p in pulls}
    held = {t.path for got in lane_status.holdings(rows, trees, marks, number_branch.get).values() for t, _, _ in got} | set(marks)
    dirty = {t.path: d for t in trees[1:] if not t.prunable and (d := prune._dirty(t.path, run))}
    idle = {path: prune_archive.idle_hours(run, path, now) for path in dirty}
    try:
        cfg = dispatch_config.load(proj.name)
        recs = dispatch_state.read_all(cfg.state_dir)
    except (dispatch_config.DispatchError, OSError):
        recs = []
    live = {rec["worktree"] for rec in recs if rec.get("worktree") and dispatch_state.live(rec)}
    lines += worktree_lines(trees, dirty, held, idle, hours, live)
    lines += job_lines(recs)
    refs = {r.partition("\t")[2]: r.partition("\t")[0] for r in prune._git(
        root, ["for-each-ref", "--format=%(objectname)%09%(refname)", "refs/archive"], run).splitlines() if r}
    names = {t.branch for t in trees if t.branch} | set(heads) | {p["headRefName"] for p in pulls}
    lines += archive_lines(refs, names, _saved(folder))
    return [shorten(x, LINE_CHARS + 30) for x in lines]
