"""A step journal: each finished step of a paid multi-step job kept under a hash of its inputs, so a restarted job replays the steps that match and reruns the rest (ADR-0110); pure, no model."""

import hashlib
import json
import os
from pathlib import Path
from typing import Any, Callable, Dict, Optional, Tuple


def digest(*parts: Any) -> str:
    """Hex SHA-256 of the parts as canonical JSON; raises TypeError for a part that is not JSON."""
    return hashlib.sha256(json.dumps(parts, sort_keys=True, ensure_ascii=True,
                                     separators=(",", ":")).encode("utf-8")).hexdigest()


def file_sha256(path: str) -> Optional[str]:
    """Hex SHA-256 of a file's bytes, None when it cannot be read."""
    try:
        return hashlib.sha256(Path(path).read_bytes()).hexdigest()
    except OSError:
        return None


class Journal:
    """Append-only JSON lines at path, each holding a step's name, input hash and value under its own checksum; a line that does not parse or whose checksum fails is not read, so its step reruns."""

    def __init__(self, path):
        self.path = Path(path)
        self.entries: Dict[Tuple[str, str], Any] = {}
        self.skipped = 0
        self._load()

    def _load(self) -> None:
        try:
            text = self.path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return
        except (OSError, UnicodeDecodeError):
            self.skipped += 1
            return
        for line in text.splitlines():
            if not line.strip():
                continue
            try:
                row = json.loads(line)
                name, key, value = row["name"], row["key"], row["value"]
                ok = (isinstance(name, str) and isinstance(key, str) and value is not None
                      and row["sum"] == digest(name, key, value))
            except (ValueError, KeyError, TypeError):
                ok = False
            if ok:
                self.entries[(name, key)] = value
            else:
                self.skipped += 1

    def get(self, name: str, key: str, valid: Optional[Callable[[Any], bool]] = None) -> Optional[Any]:
        """The value kept for the step when its input hash matches and valid, if given, accepts it; else None."""
        value = self.entries.get((name, key))
        if value is None:
            return None
        try:
            return value if valid is None or valid(value) else None
        except Exception:  # noqa: BLE001
            return None

    def remove(self) -> None:
        """Deletes the journal file and forgets its steps; a missing file is fine."""
        self.entries.clear()
        try:
            self.path.unlink()
        except OSError:
            return

    def put(self, name: str, key: str, value: Any) -> bool:
        """Keep a finished step, flushed to disk; False and nothing kept when the value is None, not JSON or cannot be written."""
        if value is None:
            return False
        try:
            line = json.dumps({"name": name, "key": key, "value": value,
                               "sum": digest(name, key, value)}, ensure_ascii=True)
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with open(self.path, "a", encoding="utf-8", newline="\n") as f:
                f.write("\n" + line + "\n")
                f.flush()
                os.fsync(f.fileno())
        except (TypeError, ValueError, OSError):
            return False
        self.entries[(name, key)] = json.loads(line)["value"]
        return True
