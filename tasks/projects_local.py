"""The projects file `plugin setup` writes into a repository's own .llmorch folder; reads the file system only."""

from pathlib import Path
from typing import Optional

LOCAL_DIR = ".llmorch"


def repo_local(where: Path) -> Optional[Path]:
    """.llmorch/projects.json in the nearest folder at or above `where` that has one: the repository a command runs in
    names its own project before any checkout's projects.json, and an installed package, which has no checkout, needs no
    projects file of its own."""
    for folder in (where, *where.parents):
        found = folder / LOCAL_DIR / "projects.json"
        if found.is_file():
            return found
    return None
