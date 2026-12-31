"""The ends of a job that are settled states, not a pull request: done with no change, a kept tree whose files the trunk changed since (ADR-0143), and the check of its claim that its tests passed."""

import re
import subprocess
from pathlib import Path
from typing import Callable, List, Optional, Tuple

from eval_harness import claim_checks
from tasks import client_adapter, dispatch_job
from tasks.dispatch_config import Config

NO_PULL = "no pull request for the branch"
NOTE_CHARS = 200
FILE_CAP = 60
IN_PROGRESS = ("MERGE_HEAD", "CHERRY_PICK_HEAD", "REVERT_HEAD", "rebase-merge", "rebase-apply")
NEEDS = re.compile(r"\bneeds\s+([a-z0-9][a-z0-9-]*)", re.I)


UNREADABLE = "unreadable"


def _lines(tree: Path, run: Callable, *args: str) -> Optional[List[str]]:
    """The non-blank lines git prints for the args in the tree, or None when git cannot answer."""
    out = run(["git", "-C", str(tree), *args], capture_output=True, text=True, encoding="utf-8", check=False)
    return [x for x in (out.stdout or "").splitlines() if x.strip()] if out.returncode == 0 else None


def no_change(cfg: Config, rec: dict, changes: dict, pushed: Optional[str], tree: Path, log: Path, run: Callable = subprocess.run) -> Optional[str]:
    """The note of a task that ended with a result and no change at all: no pull request, nothing pushed, no commit ahead of the
    trunk, a clean tree, no denied tool and a final message; None for every other end. The message is the note, never the verdict."""
    if rec["kind"] != "task" or rec.get("batch") or rec.get("report") or changes.get("state") != "blocked" or changes.get("note") != NO_PULL:
        return None
    if changes.get("denials") != 0:
        return None
    message = dispatch_job.final(log)
    if not message or pushed or dispatch_job.dirty(tree, run):
        return None
    if rec.get("safety") and (tree / dispatch_job.BODY_FILE).exists():
        return None  # trap: a safety task's body file means it meant to land, so unpushed is not no change
    ahead = run(["git", "-C", str(tree), "rev-list", "--count", f"origin/{cfg.trunk}..HEAD"], capture_output=True, text=True, check=False)
    if ahead.returncode != 0 or (ahead.stdout or "").strip() != "0":
        return None
    return f"no change: {message[0].strip()[:NOTE_CHARS]}"


def _body(tree: Optional[Path], calls: List[client_adapter.ToolCall]) -> str:
    """The job's pull request text: its body file in the tree, else the last one the stream wrote."""
    try:
        return (tree / dispatch_job.BODY_FILE).read_text(encoding="utf-8") if tree else ""
    except OSError:
        pass
    wrote = [c for c in calls if c.name == "Write" and str(c.input.get("file_path") or "").replace("\\", "/").endswith(
        "/" + dispatch_job.BODY_FILE)]
    return str(wrote[-1].input.get("content") or "") if wrote else ""


def _rounds(log: Path) -> List[Path]:
    """The stream logs of the job's earlier rounds beside its log (`<item>-<n>.stream.log`, n below its round), oldest
    first."""
    found = re.fullmatch(r"(.+)-(\d+)\.stream\.log", log.name)
    if not found:
        return []
    paths = (log.with_name(f"{found.group(1)}-{n}.stream.log") for n in range(int(found.group(2))))
    return [p for p in paths if p.is_file()]


def _calls(client: client_adapter.PrintMode, log: Path, events: List[dict]) -> Tuple[List[client_adapter.ToolCall], bool]:
    """(the tool calls of the job's rounds up to this one, oldest first, whether their start was cut): a round whose log
    has no init had its start trimmed (dispatch_job.keep_tail), so the rounds before it are left out."""
    if not any(client.is_start(e) for e in events):
        return client.tool_calls(events), True
    calls: List[client_adapter.ToolCall] = []
    cut = False
    for earlier in _rounds(log):
        held = client.events(earlier)
        if not any(client.is_start(e) for e in held):
            calls, cut = [], True
        calls += client.tool_calls(held)
    return calls + client.tool_calls(events), cut


def claim_of(log: Path, tree: Optional[Path], cfg: Optional[Config] = None) -> Optional[dict]:
    """The check of a job's claim that its tests passed, said in its final message or its pull request text, against
    the test runs of its stream logs, this round's and the earlier ones' (claim_checks.test_outcome, in the tree):
    {"outcome", "command", "claim"}; None when neither says it. A log that is missing or holds no closing result is
    unknown; a trimmed one is read as cut."""
    client = client_adapter.of(cfg)
    events = client.events(log)
    calls, cut = _calls(client, log, events)
    ends = [e for e in events if client.is_result(e)]
    said = client.text(ends[-1]) if ends and client.ended_clean(ends[-1]) else ""
    claims = claim_checks.test_claims(said) + claim_checks.test_claims(_body(tree, calls))
    if not claims:
        return None
    if not ends:
        outcome, command = claim_checks.UNKNOWN, ""
    else:
        outcome, command = claim_checks.test_outcome(calls, str(tree) if tree else None, cut)
    return {"outcome": outcome, "command": command[:NOTE_CHARS], "claim": claims[0][:NOTE_CHARS]}


def test_claim(cfg: Config, log: Path, tree: Optional[Path]) -> dict:
    """The record's `test_claim` (claim_of) under dispatch.test_claims, else nothing: a warning for the hand check
    that no gate, hold or fix round reads."""
    return {"test_claim": claim_of(log, tree, cfg)} if cfg.test_claims else {}


def no_pull_hint(cfg: Config, rec: dict, pushed: Optional[str], tree: Path, run: Callable = subprocess.run) -> str:
    """The note of a job blocked with no pull request: the branch's remote head or that it was never pushed, the job's last commit
    in its worktree, and the next command (open the pull request when it pushed, else `dispatch resume`)."""
    out = run(["git", "-C", str(tree), "log", "-1", "--format=%h %s"], capture_output=True, text=True, check=False)
    last = ((out.stdout or "").strip() if out.returncode == 0 else "")[:NOTE_CHARS] or "none readable"
    if pushed:
        where = f"the branch is on origin at {pushed[:7]}"
        nxt = f"open the pull request: gh pr create --draft --head {rec['branch']}"
    else:
        where = "the branch was never pushed"
        nxt = f"`dispatch resume {rec['item']} --project {cfg.project}`"
    return f"{NO_PULL}: {where}; the job's last commit in {tree} is {last}; next: {nxt}"


def trunk_changed(cfg: Config, rec: dict, run: Callable = subprocess.run) -> List[str]:
    """The short shas of trunk commits since the job's worktree branched that touch a file the job changed or left uncommitted; empty
    when the worktree is gone or no file overlaps. When git cannot fetch or read the trunk or the tree, the answer is [UNREADABLE],
    which counts as a changed trunk: an unreadable trunk is never taken as an unchanged one."""
    tree = rec.get("worktree")
    if not tree or not Path(tree).is_dir():
        return []
    try:
        dispatch_job.fetch(cfg, run=run)
    except dispatch_job.JobError:
        return [UNREADABLE]
    changed = _lines(Path(tree), run, "diff", "--name-only", f"origin/{cfg.trunk}...HEAD")
    status = _lines(Path(tree), run, "status", "--porcelain", "--untracked-files=all")
    if changed is None or status is None:
        return [UNREADABLE]
    files = {*changed, *(line[3:].strip().strip('"') for line in status)}
    if not files:
        return []
    found = _lines(Path(tree), run, "log", "--format=%h", f"HEAD..origin/{cfg.trunk}", "--", *sorted(files)[:FILE_CAP])
    return [UNREADABLE] if found is None else found


def needs(text: str, own: str, known: set, merged: set, together: set) -> Optional[str]:
    """The item a line says it `needs` that exists and has no merged pull request yet; the first one, else None."""
    return next((w for w in (m.lower() for m in NEEDS.findall(text)) if w != own and w in known and w not in merged and w not in together), None)


def in_progress(tree: str, run: Callable = subprocess.run) -> bool:
    """Whether the tree holds an operation not yet concluded (a merge, cherry-pick, revert or rebase), or its git directory cannot be read."""
    out = run(["git", "-C", tree, "rev-parse", "--absolute-git-dir"], capture_output=True, text=True, encoding="utf-8", check=False)
    gitdir = (out.stdout or "").strip() if out.returncode == 0 else ""
    if not gitdir:
        return True
    return any((Path(gitdir) / name).exists() for name in IN_PROGRESS)


def merge_trunk(cfg: Config, rec: dict, run: Callable = subprocess.run) -> bool:
    """Whether the trunk's head merged into the kept tree with no conflict; a tree that already holds an operation of its own is never
    merged nor aborted, and only a merge this call started is undone when git refuses or stops on it, so the tree stays as it was."""
    tree = str(rec.get("worktree"))
    if in_progress(tree, run):
        return False
    out = run(["git", "-C", tree, "merge", "--no-edit", "--no-verify", f"origin/{cfg.trunk}"],
              capture_output=True, text=True, encoding="utf-8", check=False)
    if out.returncode == 0:
        return True
    run(["git", "-C", tree, "merge", "--abort"], capture_output=True, text=True, encoding="utf-8", check=False)
    return False
