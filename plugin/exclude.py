"""Keeps an install out of the repository's history without touching a tracked file: lines in .git/info/exclude."""

import subprocess
from pathlib import Path
from typing import Iterable, List, Tuple

TIMEOUT_S = 60


class ExcludeError(ValueError):
    """The repository's exclude file cannot be found."""


def top_levels(root: Path, paths: Iterable[Path]) -> List[str]:
    """The exclude line for each path's top folder or file under the root, anchored, in first-seen order."""
    lines = []
    for path in paths:
        parts = path.relative_to(root).parts
        line = f"/{parts[0]}" + ("/" if len(parts) > 1 else "")
        if line not in lines:
            lines.append(line)
    return lines


def exclude_file(root: Path) -> Path:
    out = subprocess.run(["git", "-C", str(root), "rev-parse", "--path-format=absolute", "--git-path", "info/exclude"],
                         capture_output=True, text=True, encoding="utf-8", timeout=TIMEOUT_S)
    if out.returncode != 0 or not out.stdout.strip():
        raise ExcludeError(f"cannot find the exclude file of {root}: {out.stderr.strip()}")
    return Path(out.stdout.strip())


def add(path: Path, lines: List[str]) -> Tuple[List[str], List[str]]:
    """(added, present): appends each missing line, after a newline when the file lacks a final one."""
    text = path.read_text(encoding="utf-8") if path.exists() else ""
    have = {ln.strip() for ln in text.splitlines()}
    added = [ln for ln in lines if ln not in have]
    if added:
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "a", encoding="utf-8", newline="\n") as f:
            f.write(("" if not text or text.endswith("\n") else "\n") + "\n".join(added) + "\n")
    return added, [ln for ln in lines if ln in have]
