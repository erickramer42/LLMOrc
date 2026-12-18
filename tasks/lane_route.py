"""Which lane's inbox file holds a branch, from the worktree that has the branch checked out and its lane mark (ADR-0134)."""

from pathlib import Path
from typing import Callable, Optional

from tasks import pipe_inbox
from tasks.board import Board
from tasks.projects import ProjectError, load_project, projects_path

LaneOf = Callable[[str], Optional[Path]]


def worktree_of(proj, branch: str) -> Optional[Path]:
    """The worktree with the branch checked out, or None."""
    for block in proj.git("worktree", "list", "--porcelain").split("\n\n"):
        fields = dict(line.split(" ", 1) for line in block.splitlines() if " " in line)
        if fields.get("branch") == f"refs/heads/{branch}" and "worktree" in fields:
            return Path(fields["worktree"])
    return None


def inbox_of(board: Board, project: str, home: Optional[Path] = None) -> LaneOf:
    """branch -> the inbox file of the lane whose worktree holds it (the file may be missing), or None when
    no worktree holds it, it has no lane mark or the project cannot be read."""
    def find(branch: str) -> Optional[Path]:
        try:
            proj = load_project(project, Path(board.projects_file or projects_path()))
            tree = worktree_of(proj, branch)
        except (ProjectError, OSError, ValueError):
            return None
        lane = pipe_inbox.lane_name(tree) if tree else ""
        return pipe_inbox.lane_inbox(project, lane, home or Path.home()) if lane else None
    return find
