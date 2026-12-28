"""The local record of the newest good state archive and the transcript manifest, and the health read of both."""

import json
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

STALE_HOURS = 48


def folder(records: Path) -> Path:
    return records / "state_backup"


def record_path(records: Path, project: str) -> Path:
    return folder(records) / f"{project}.json"


def manifest_path(records: Path, project: str) -> Path:
    return folder(records) / f"{project}-transcripts.json"


def read(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def write(path: Path, data: dict) -> None:
    """The file replaced whole, so a reader never sees half of it."""
    path.parent.mkdir(parents=True, exist_ok=True)
    part = path.with_name(path.name + ".part")
    part.write_text(json.dumps(data, indent=1, sort_keys=True), encoding="utf-8")
    os.replace(part, path)


def utc_text(when: datetime) -> str:
    return when.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def mark_good(records: Path, project: str, archive: str, size: int, used: int, now: datetime) -> None:
    write(record_path(records, project), {"archive": archive, "bytes": size, "used_bytes": used, "good_utc": utc_text(now)})


def hours_since_good(records: Path, project: str, now: datetime) -> Optional[float]:
    text = read(record_path(records, project)).get("good_utc")
    try:
        then = datetime.strptime(str(text), "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    except ValueError:
        return None
    return (now - then).total_seconds() / 3600


def health_problem(entry: dict, project: str, records: Path, now: datetime) -> Optional[str]:
    """The warning text when the project has a state_backup block and its newest good archive is missing or over 48 hours old."""
    if not isinstance(entry.get("state_backup"), dict):
        return None
    hours = hours_since_good(records, project, now)
    if hours is None:
        return "no good state archive is recorded"
    if hours > STALE_HOURS:
        return f"the newest good state archive is {hours:.0f} hours old (over {STALE_HOURS})"
    return None
