"""The projects file `plugin setup` writes into a repository's own .llmorch folder; reads the file system only."""

from pathlib import Path
from typing import Optional

LOCAL_DIR = ".llmorch"


def repo_local(where: Path) -> Optional[Path]:
    """.llmorch/projects.json in the nearest folder at or above `where` that has one. projects.projects_path reads it last:
    LLMORCH_PROJECTS_FILE, then the checkout's projects.json, then the main checkout's, and this file only when none of
    those exists, so a branch or a job's worktree holding one never picks the project config where a checkout has its own,
    and an installed package, which has no checkout file, needs no projects file of its own."""
    for folder in (where, *where.parents):
        found = folder / LOCAL_DIR / "projects.json"
        if found.is_file():
            return found
    return None
