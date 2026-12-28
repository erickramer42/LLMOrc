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
    record = read(record_path(records, project))
    record.update({"archive": archive, "bytes": size, "used_bytes": used, "good_utc": utc_text(now)})
    write(record_path(records, project), record)


def mark_transcripts_good(records: Path, project: str, now: datetime) -> None:
    """The last run in which the transcript set had no failure (nothing to copy counts)."""
    record = read(record_path(records, project))
    record["transcripts_good_utc"] = utc_text(now)
    write(record_path(records, project), record)


def hours_since_good(records: Path, project: str, now: datetime, key: str = "good_utc") -> Optional[float]:
    text = read(record_path(records, project)).get(key)
    try:
        then = datetime.strptime(str(text), "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    except ValueError:
        return None
    return (now - then).total_seconds() / 3600


def health_problem(entry: dict, project: str, records: Path, now: datetime) -> Optional[str]:
    """The warning text when the project has a state_backup block and its newest good archive is missing or over 48 hours old, or (with a
    transcripts block) no run in the last 48 hours had the transcript set free of failures."""
    block = entry.get("state_backup")
    if not isinstance(block, dict):
        return None
    found = []
    hours = hours_since_good(records, project, now)
    if hours is None:
        found.append("no good state archive is recorded")
    elif hours > STALE_HOURS:
        found.append(f"the newest good state archive is {hours:.0f} hours old (over {STALE_HOURS})")
    if isinstance(block.get("transcripts"), dict):
        hours = hours_since_good(records, project, now, "transcripts_good_utc")
        if hours is None:
            found.append("no run with the transcripts copied without a failure is recorded")
        elif hours > STALE_HOURS:
            found.append(f"no run has copied the transcripts without a failure for {hours:.0f} hours (over {STALE_HOURS})")
    return "; ".join(found) or None
