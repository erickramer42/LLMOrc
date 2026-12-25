"""A pull request that starts conflicting with main: Markdown-only conflicts merged and pushed, any other conflict told to the inbox, once per head, no model (ADR-0084)."""

import json
import os
import subprocess
import tempfile
from pathlib import Path, PurePosixPath
from typing import List, Optional, Tuple

from agent_tools import changelog, conflicts, fix_pr_plan, precheck
from agent_tools.fix_pr import Hunk
from tasks import fix_pr_resolve as resolve
from tasks import main_precheck, pr_ci, stop_writes
from tasks.board import Board
from tasks.projects import Project, ProjectError

FOLDER = "changelog.d/"
TRIES = 3
MAX_NAMED = 6
TRUNK = "main"
CFG = {"trunk": TRUNK, "generated": {}, "append_only": [], "format": {}}


def state_path(board: Board, project: str) -> Path:
    return pr_ci._file(board, project, "main_conflicts.json")


def is_markdown(path: str) -> bool:
    return PurePosixPath(path).suffix.lower() in conflicts.MARKDOWN or path.startswith(FOLDER)


def _bytes(root: Path, *args: str, data: Optional[bytes] = None, ok: Tuple[int, ...] = (0,)) -> bytes:
    done = subprocess.run(["git", "--no-optional-locks", "-C", str(root), *args], input=data,
                          capture_output=True, env={**os.environ, **main_precheck.IDENT},
                          check=False)
    if done.returncode not in ok:
        raise ProjectError(f"git {args[0]} failed: {done.stderr.decode('utf-8', 'replace').strip()[:200]}")
    return done.stdout


def _same_change(root: Path, item: conflicts.Conflict) -> Tuple[Optional[str], str]:
    raw = _bytes(root, "merge-file", "-p", "--diff3", "-q", f"--marker-size={resolve.MARKER_SIZE}",
                 "--object-id", item.stages[2], item.stages[1], item.stages[3], ok=range(0, 128))
    parts = resolve.segments(raw.decode("utf-8"))
    found = resolve.blocks(parts)
    for n, block in enumerate(found, 1):
        rule, _ = fix_pr_plan.hunk_rule(item.path, Hunk(*(resolve._bare(x) for x in
                                                          (block.head, block.base, block.onto))), CFG)
        if rule != "same-change":
            return None, f"hunk {n}/{len(found)} has two different edits"
    return resolve.join(parts, [b.head for b in found]), ""


def resolved(root: Path, item: conflicts.Conflict) -> Tuple[Optional[str], str]:
    """(the file's merged text, "") by changelog union, append-only union or same-change hunks;
    (None, why) when none applies."""
    if item.kinds != ["content"] or not all(s in item.stages for s in (1, 2, 3)):
        return None, f"a {'/'.join(item.kinds)} conflict, not content on both sides"
    try:
        base, head, onto = (_bytes(root, "cat-file", "blob", item.stages[s]).decode("utf-8")
                            for s in (1, 2, 3))
        if conflicts.is_changelog(item.path) or item.path.startswith(FOLDER):
            rule, why = fix_pr_plan.file_rule(item.path, item, (base, head, onto), CFG)
            if rule is None:
                return None, why
            return (changelog.merge(base, head, onto).text if rule == "changelog-union"
                    else resolve.append_only(base, head, onto)), ""
        return _same_change(root, item)
    except (UnicodeDecodeError, changelog.ChangelogError) as exc:
        return None, str(exc)


def _named(paths: List[str]) -> str:
    more = len(paths) - MAX_NAMED
    return ", ".join(paths[:MAX_NAMED]) + (f" and {more} more" if more > 0 else "")


def _fix(project: str, number: int) -> str:
    return f"python -m agent_tools fix-pr {number} --apply --project {project}"


def _merge(where: Path, main: str, pull: dict, texts: dict) -> str:
    _bytes(where, "checkout", "-q", "--detach", pull["head"])
    _bytes(where, "merge", "--no-ff", "--no-commit", main, ok=(0, 1))
    for path, text in texts.items():
        (where / path).write_bytes(text.encode("utf-8"))
        _bytes(where, "add", "--", path)
    left = _bytes(where, "diff", "--name-only", "-z", "--diff-filter=U").decode().split("\0")
    marked = [p for p in texts if resolve.MARKERS.search((where / p).read_text(encoding="utf-8"))]
    if any(left) or marked:
        raise ProjectError(f"conflicts left after the merge: {[p for p in left if p] or marked}")
    body = "\n".join(f"- {p}" for p in texts)
    _bytes(where, "commit", "-q", "-m", f"chore(merge): merge {TRUNK} into {pull['branch']}", "-m", body)
    return _bytes(where, "rev-parse", "HEAD").decode().strip()


def _remote_head(where: Path, url: str, branch: str) -> str:
    return _bytes(where, "ls-remote", url, f"refs/heads/{branch}").decode().split("\t", 1)[0].strip()


def _push(proj: Project, where: Path, pull: dict, commit: str) -> None:
    stop_writes.check("main-conflicts push", proj.name)
    url = proj.git("remote", "get-url", "origin").strip()
    if _remote_head(where, url, pull["branch"]) != pull["head"]:
        raise ProjectError(f"{pull['branch']} moved since {pull['head'][:8]}")
    _bytes(where, "push", "-q", url, f"{commit}:refs/heads/{pull['branch']}")
    if _remote_head(where, url, pull["branch"]) != commit:
        raise ProjectError(f"the push of {commit[:12]} did not land on {pull['branch']}")


def attempt(project: str, proj: Project, pull: dict, main: str, check: main_precheck.Checker
            ) -> Tuple[str, Optional[str]]:
    """(a log line, a message for the inbox or None) after resolving and pushing, or after
    deciding the conflict is for a person; raises ProjectError, ConflictsError or PrecheckError."""
    number = pull["number"]
    answer = conflicts.dry_run(str(proj.root), conflicts.Side(f"#{number}", pull["head"]),
                               conflicts.Side(TRUNK, main))
    paths = [c.path for c in answer.conflicts]
    if not paths:
        return f"conflicts #{number}: none at {main[:8]}", None
    head = f"#{number} {pull['head'][:8]} conflicts with {TRUNK} {main[:8]} in {_named(paths)}"
    code = [p for p in paths if not is_markdown(p)]
    if code:
        return f"conflicts #{number}: code in {_named(code)}", \
            f"{head}: code, not only Markdown. Fix: {_fix(project, number)}"
    if (pull.get("head_repo") or "").lower() != (proj.github or "").lower():
        return f"conflicts #{number}: branch in another repository", \
            f"{head}: the branch is in {pull.get('head_repo') or 'an unknown repository'}. Fix: by hand"
    texts, why = {}, ""
    for item in answer.conflicts:
        texts[item.path], why = resolved(proj.root, item)
        if texts[item.path] is None:
            return f"conflicts #{number}: {item.path}: {why}", \
                f"{head}: {item.path}: {why}. Fix: {_fix(project, number)}"
    with tempfile.TemporaryDirectory(prefix="main_conflicts_", ignore_cleanup_errors=True) as tmp:
        where = Path(tmp)
        main_precheck.scratch(proj, where)
        commit = _merge(where, main, pull, texts)
        failed = main_precheck.failures(check(str(where), main))
        if failed:
            return f"conflicts #{number}: resolved, precheck fails", \
                f"{head}: Markdown merged, not pushed: " + "; ".join(failed.values())
        _push(proj, where, pull, commit)
    return f"resolved #{number} {_named(paths)}: merged {TRUNK} {main[:8]}, pushed {commit[:12]}", None


def handle(board: Board, project: str, proj: Project, pull: dict, main: str, inbox: Optional[Path],
           check: Optional[main_precheck.Checker] = None) -> Tuple[List[str], bool]:
    """Acts on a pull request found conflicting with main, once per head: (log lines, settled).
    A pull request not settled (an unsent message, a failed try under TRIES) is tried again."""
    where, key = state_path(board, project), str(pull["number"])
    state = pr_ci.read_json(where)
    mine = state.setdefault("pulls", {})
    prior = mine.get(key) if (mine.get(key) or {}).get("head") == pull["head"] else {}
    if prior.get("done"):
        return [], True
    tries, lines, settled = int(prior.get("tries") or 0), [], True
    try:
        log, message = attempt(project, proj, pull, main, check or main_precheck.checker_for(proj))
        lines.append(log)
    except (ProjectError, conflicts.ConflictsError, precheck.PrecheckError, OSError) as exc:
        tries, settled = tries + 1, False
        lines.append(f"error: conflicts #{key}: {exc}")
        message = None if tries < TRIES else (
            f"#{key} {pull['head'][:8]} conflicts with {TRUNK} {main[:8]}: {exc}. Fix: {_fix(project, int(key))}")
    if message is not None:
        why = pr_ci.send_texts(inbox, [message]) if inbox else "no notify.inbox_file"
        lines.append(f"sent: {message}" if not why else f"conflicts #{key}: unsent, {why}")
        settled = not why
    mine[key] = {"head": pull["head"], "done": settled, "tries": tries}
    where.parent.mkdir(parents=True, exist_ok=True)
    pr_ci.write_file(where, json.dumps(state, indent=2, ensure_ascii=False))
    return lines, settled
