"""The review items an owner decided, kept per pull request beside the PR review records (ADR-0158)."""

import json
import os
from pathlib import Path

from tasks.board import records_dir


def _path(github: str, number: int, folder: Path | None) -> Path:
    return (folder or records_dir() / "pr_decided") / f"{github.replace('/', '__')}_pr{number}.json"


def load(github: str, number: int, folder: Path | None = None) -> dict[tuple[str, str], dict]:
    """The decided items of the pull request by file and quote: the decision's id, why and when."""
    path = _path(github, number, folder)
    if not path.is_file():
        return {}
    rows = json.loads(path.read_text(encoding="utf-8")).get("items") or []
    return {(r["file"], r["quote"]): r for r in rows}


def save(github: str, number: int, row: dict, folder: Path | None = None) -> None:
    """Adds one decided item (file, quote, id, why, utc, line, claim), whole, through a temp file."""
    path = _path(github, number, folder)
    rows = [r for r in load(github, number, folder).values() if (r["file"], r["quote"]) != (row["file"], row["quote"])]
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(f".{os.getpid()}.tmp")
    tmp.write_text(json.dumps({"items": rows + [row]}, indent=1), encoding="utf-8")
    os.replace(tmp, path)
