"""The review items a coordinator hand-refuted at one head, kept per pull request beside the PR review records (ADR-0165)."""

import json
import os
from pathlib import Path

from tasks.board import records_dir


def _path(github: str, number: int, folder: Path | None) -> Path:
    return (folder or records_dir() / "pr_cleared") / f"{github.replace('/', '__')}_pr{number}.json"


def load(github: str, number: int, folder: Path | None = None) -> dict[tuple[str, str], dict]:
    """The cleared items of the pull request by file and quote: the head, reason, refuting quote and time."""
    path = _path(github, number, folder)
    if not path.is_file():
        return {}
    rows = json.loads(path.read_text(encoding="utf-8")).get("items") or []
    return {(r["file"], r["quote"]): r for r in rows}


def save(github: str, number: int, row: dict, folder: Path | None = None) -> None:
    """Adds one cleared item (file, quote, head, reason, by_file, by_quote, utc), whole, through a temp file."""
    path = _path(github, number, folder)
    rows = [r for r in load(github, number, folder).values() if (r["file"], r["quote"]) != (row["file"], row["quote"])]
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(f".{os.getpid()}.tmp")
    tmp.write_text(json.dumps({"items": rows + [row]}, indent=1, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, path)
