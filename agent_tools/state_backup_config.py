"""The state_backup block of a project's entry in projects.json."""

import json
from pathlib import Path
from typing import NamedTuple, Optional, Tuple

from agent_tools.backup_remote import HOST, PATH
from tasks import profile_pin
from tasks.projects import ProjectError, load_project, projects_path

KEYS = {"host", "folder", "root", "include", "exclude", "keep_daily", "keep_weekly", "cap_gb", "min_free_gb",
        "max_file_mb", "transcripts"}
TRANSCRIPT_KEYS = {"root", "include", "exclude", "public_key"}
MB = 1024 ** 2
GB = 1024 ** 3
DEFAULT_TRANSCRIPT_GLOBS = ("**/*.jsonl",)


class StateBackupError(Exception):
    """A config, host or archive step that cannot run; the message names the fix."""


class Transcripts(NamedTuple):
    root: Path
    include: Tuple[str, ...]
    exclude: Tuple[str, ...]
    public_key: Optional[Path]


class Config(NamedTuple):
    project: str
    host: str
    folder: str
    root: Path
    include: Tuple[str, ...]
    exclude: Tuple[str, ...]
    keep_daily: int
    keep_weekly: int
    cap_bytes: int
    min_free_bytes: int
    max_file_bytes: int
    transcripts: Optional[Transcripts]
    lanes: Optional[Path] = None


def _strings(block: dict, key: str, project: str, required: bool = False) -> Tuple[str, ...]:
    value = block.get(key, [])
    if not isinstance(value, list) or not all(isinstance(v, str) and v for v in value) or (required and not value):
        raise StateBackupError(f"{project}'s state_backup.{key} is a list of " + ("one or more " if required else "")
                               + "paths or globs")
    return tuple(value)


def _number(block: dict, key: str, project: str, default: float, minimum: float) -> float:
    value = block.get(key, default)
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value < minimum:
        raise StateBackupError(f"{project}'s state_backup.{key} is a number of {minimum:g} or more")
    return value


def _transcripts(block: object, project: str, base: Path) -> Optional[Transcripts]:
    if block is None:
        return None
    if not isinstance(block, dict) or set(block) - TRANSCRIPT_KEYS or not isinstance(block.get("root"), str):
        raise StateBackupError(f"{project}'s state_backup.transcripts takes root (a folder) and "
                               f"{', '.join(sorted(TRANSCRIPT_KEYS - {'root'}))}")
    key = block.get("public_key")
    if key is not None and not isinstance(key, str):
        raise StateBackupError(f"{project}'s state_backup.transcripts.public_key is the path of a PEM certificate")
    include = _strings(block, "include", project) or DEFAULT_TRANSCRIPT_GLOBS
    return Transcripts((base / block["root"]).resolve(), include, _strings(block, "exclude", project),
                       (base / key) if key else None)


def parse(entry: dict, project: str, root: Path) -> Config:
    """The project's validated block; raises StateBackupError naming what to fix."""
    block = entry.get("state_backup")
    if not isinstance(block, dict):
        raise StateBackupError(f"{project} has no state_backup block: add one with host, folder and include to its "
                               f"entry in projects.json")
    if set(block) - KEYS:
        raise StateBackupError(f"{project}'s state_backup block takes only {', '.join(sorted(KEYS))}")
    host, folder = block.get("host", ""), block.get("folder")
    if not isinstance(host, str) or (host and not HOST.fullmatch(host)):
        raise StateBackupError(f"{project}'s state_backup.host is a user@host name ssh can take (leave it out when "
                               f"lanes.json's hosts.steps.backup places the backup on a hosts.json host)")
    if not isinstance(folder, str) or not PATH.fullmatch(folder) or ".." in folder.split("/"):
        raise StateBackupError(f"{project}'s state_backup.folder is a relative path of plain names under the host's home")
    base = Path(block["root"]) if isinstance(block.get("root"), str) else root
    base = (base if base.is_absolute() else root / base).resolve()
    return Config(project, host, folder, base, _strings(block, "include", project, True), _strings(block, "exclude", project),
                  int(_number(block, "keep_daily", project, 14, 1)), int(_number(block, "keep_weekly", project, 8, 0)),
                  int(_number(block, "cap_gb", project, 40, 0.000001) * GB),
                  int(_number(block, "min_free_gb", project, 200, 0) * GB),
                  int(_number(block, "max_file_mb", project, 200, 1) * MB), _transcripts(block.get("transcripts"), project, base))


def check_unshared(cfg: Config, projects: dict) -> None:
    """Refuses a block whose host and folder another project's state_backup block already uses: they would share the cap and the transcript names."""
    for other, entry in projects.items():
        block = entry.get("state_backup") if isinstance(entry, dict) else None
        if other != cfg.project and isinstance(block, dict) and (block.get("host") or "", block.get("folder")) == (cfg.host, cfg.folder):
            raise StateBackupError(f"{cfg.project}'s state_backup uses {cfg.host}:{cfg.folder}, which {other}'s block also uses: "
                                   f"give each project its own folder (they would share the size cap and the transcript names)")


def load(name: str) -> Config:
    """The named project's state_backup config from projects.json."""
    try:
        proj = load_project(name)
        projects = json.loads(profile_pin.read_path(projects_path()).read_text(encoding="utf-8"))["projects"]
        entry = projects[name]
    except (ProjectError, OSError, ValueError, KeyError) as exc:
        raise StateBackupError(f"cannot read {name}'s entry in projects.json: {exc}") from None
    cfg = parse(entry, proj.name, proj.root)
    check_unshared(cfg, projects)
    lanes = proj.profile / "lanes.json" if proj.profile is not None else None
    return cfg._replace(lanes=lanes if lanes is not None and lanes.is_file() else None)
