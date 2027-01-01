"""Publishing a drift branch: skip when one is open, push it, open the pull request unarmed, tell the inbox what is left, drop the worktree."""

import json
import re
import subprocess
from typing import List, Optional, Tuple

from agent_tools import pr_create
from tasks import github_host, pr_notify, stop_writes
from tasks.board import Board
from tasks.projects import Project, ProjectError

PULL = re.compile(r"\S+/pull/(\d+)")
LIST_LIMIT = 100


def open_prs(proj: Project, prefix: str, run=None) -> List[int]:
    """The numbers of this project's open pull requests whose head branch starts with the prefix."""
    done = (run or subprocess.run)(["gh", "pr", "list", "--repo", proj.github, "--state", "open", "--limit", str(LIST_LIMIT),
                "--json", "number,headRefName"], capture_output=True, check=False, **github_host.gh_kwargs(proj.github_host))
    if done.returncode:
        raise ProjectError(f"gh pr list failed: {(done.stderr or b'').decode('utf-8', 'replace').strip()[:300] or done.returncode}")
    rows = json.loads((done.stdout or b"[]").decode("utf-8", "replace"))
    return sorted(r["number"] for r in rows if str(r["headRefName"]).startswith(prefix + "/"))


def left_line(number: int, counts: Tuple[int, int, int], url: str) -> str:
    prose, pins, docs = counts
    return f"drift PR #{number} {url}: left for a hand fix: {prose} prose, {pins} stale pins, {docs} doc-check; the PR body lists each"


def publish(proj: Project, branch: str, worktree: str, base: str, body: str, counts: Tuple[int, int, int],
            board: Optional[Board] = None, run=None) -> Tuple[int, List[str]]:
    """(pull request number, lines): pushes the branch, opens the pull request without a label or auto-merge, tells the
    project's inbox once what is left, and removes the worktree; raises ProjectError with the branch kept when a step fails."""
    if not proj.github:
        raise ProjectError(f"{proj.name} has no github repository: add \"github\": \"owner/name\" to its entry in projects.json")
    stop_writes.check("drift pull request push", proj.name)
    proj.git("push", "-q", "-u", "origin", branch, cwd=worktree)
    title = proj.git("log", "-1", "--format=%s", cwd=worktree).strip()
    seen: List[str] = []

    def capture(cmd, **kw):
        done = (run or subprocess.run)(cmd, **kw)
        seen.append((done.stdout or b"").decode("utf-8", "replace"))
        return done

    if pr_create.create(worktree, title, body, ["--repo", proj.github, "--head", branch, "--base", base], capture,
                         host=proj.github_host):
        raise ProjectError(f"the pull request was not opened; {branch} is pushed and {worktree} is kept: open it by hand")
    found = PULL.search("".join(seen))
    if not found:
        raise ProjectError(f"gh gave no pull request address; {branch} is pushed and {worktree} is kept")
    number = int(found.group(1))
    lines = [f"opened #{number} from {branch}"]
    if any(counts):
        lines.append(pr_notify.note(board or Board(), proj.name, f"drift:{number}", left_line(number, counts, found.group(0))) or "no inbox line")
    proj.git("worktree", "remove", "--force", worktree)
    return number, lines + [f"removed {worktree}"]


def skip_line(numbers: List[int]) -> str:
    return f"skipped: drift pull request #{numbers[0]} is still open" + (f" (and {len(numbers) - 1} more)" if len(numbers) > 1 else "")
