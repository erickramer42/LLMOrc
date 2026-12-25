"""A runtime snapshot's copies of its project's projects-file entry and profile folder, made at the pin, and the paths a job reads through them."""

import json
import os
import shutil
from pathlib import Path
from typing import List, Optional

REPO_ROOT = Path(__file__).resolve().parent.parent
MARKER = ".dispatch-runtime"
FOLDER = ".dispatch-profile"
LIVE_FILES = ("followups.json", "release.json", "fix_pr.json")
PROJECTS = "projects-file.json"
PROJECTS_SOURCE = "projects-file.source"


def _source(root: Path, project: str) -> Path:
    return root / FOLDER / f"{project}.from"


def copy_of(project: str, live: Optional[Path], root: Optional[Path] = None) -> Optional[Path]:
    """The snapshot's copy of the profile folder live, when this process runs from a snapshot that holds one made from live;
    else None."""
    root = root or REPO_ROOT
    if live is None or not (root / MARKER).is_file():
        return None
    try:
        made = _source(root, project).read_text(encoding="utf-8").strip()
    except OSError:
        return None
    copy = root / FOLDER / project
    return copy if os.path.normcase(made) == os.path.normcase(str(live)) and copy.is_dir() else None


def read_path(path: Path, root: Optional[Path] = None) -> Path:
    """Where this process reads path: the snapshot's copy of the projects file when path is the file it was copied from, its
    place in the snapshot's profile copy when path is in a profile folder the snapshot copied and is not one of LIVE_FILES,
    else path itself."""
    root = root or REPO_ROOT
    folder = root / FOLDER
    if not (root / MARKER).is_file() or not folder.is_dir():
        return path
    whole = str(Path(path).resolve())
    try:
        if _same(whole, (folder / PROJECTS_SOURCE).read_text(encoding="utf-8").strip()) and (folder / PROJECTS).is_file():
            return folder / PROJECTS
    except OSError:
        pass
    for made in sorted(folder.glob("*.from")):
        try:
            base = made.read_text(encoding="utf-8").strip().rstrip("\\/")
        except OSError:
            continue
        copy = copy_of(made.stem, Path(base), root)
        if copy is None or not os.path.normcase(whole).startswith(os.path.normcase(base) + os.sep):
            continue
        rel = Path(whole[len(base) + 1:])
        return path if rel.parts[0] in LIVE_FILES else copy / rel
    return path


def deny_versions(path: Path, root: Optional[Path] = None) -> List[Path]:
    """The files a deny file's rules are read from: the live file, and its snapshot copy when this process runs from a
    snapshot that holds one; a deny file is never read pinned alone, so a rule added to the live file applies at once."""
    pinned = read_path(path, root)
    return [path] if pinned == path else [path, pinned]


def live_deny_name(projects_file: Path, project: str, block: str, root: Optional[Path] = None) -> Optional[Path]:
    """The deny file the live projects file's entry names in block (coordination or dispatch), resolved against its folder,
    when this process reads a snapshot copy of that file; None outside a snapshot or when the live file names none.
    LiveFileError when, in a snapshot, the live file is missing, unreadable or not JSON."""
    projects_file = Path(projects_file)
    if read_path(projects_file, root) == projects_file:
        return None
    return _named(projects_file, projects_file, project, block, True)


def deny_names(projects_file: Path, project: str, block: str, root: Optional[Path] = None) -> List[Path]:
    """The deny files the projects file's entry names in block, from the live file and, in a snapshot, from its copy, each
    resolved against the live file's folder; in a snapshot LiveFileError when the live file is missing, unreadable or not
    JSON, and outside one a file that does not load names none, as its own loader names the fault."""
    projects_file = Path(projects_file)
    pinned = read_path(projects_file, root)
    found = (_named(projects_file, projects_file, project, block, pinned != projects_file),
             _named(projects_file, pinned, project, block, False))
    return [p for p in dict.fromkeys(found) if p is not None]


class LiveFileError(ValueError):
    """A live config file a snapshot reads beside its copy is missing, unreadable or not JSON, so its rules are unknown."""


def _named(projects_file: Path, read: Path, project: str, block: str, strict: bool) -> Optional[Path]:
    try:
        data = json.loads(read.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        if strict:
            raise LiveFileError(f"the live projects file {read} does not load ({exc}), so the deny files it names are "
                                "unknown: fix it") from None
        return None
    try:
        named = data["projects"][project].get(block, {}).get("deny_file")
        if named is not None and not isinstance(named, str):
            raise TypeError(f"{block}.deny_file is not a path")
    except Exception as exc:  # trap: a live entry of any wrong shape leaves its deny files unknown, so a snapshot refuses
        if strict:
            raise LiveFileError(f"the live projects file {read} has no usable {project!r} entry ({type(exc).__name__}: "
                                f"{exc}), so the deny files it names are unknown: fix it") from None
        return None
    return (projects_file.parent / Path(named).expanduser()).resolve() if isinstance(named, str) and named.strip() else None


def in_snapshot(root: Optional[Path] = None) -> bool:
    return ((root or REPO_ROOT) / MARKER).is_file()


def pin(tree: Path, project: str, projects_file: Path) -> None:
    """The project's entry of the live projects file and its profile folder copied into the snapshot tree, each once; OSError
    or ValueError when the file cannot be read or a copy fails."""
    projects_file = Path(projects_file).resolve()
    data = json.loads(projects_file.read_text(encoding="utf-8"))
    entry = data.get("projects", {}).get(project) if isinstance(data, dict) else None
    if not isinstance(entry, dict):
        raise ValueError(f"no project {project!r} in {projects_file}")
    _pin_entry(tree, project, projects_file, data)
    profile = entry.get("profile")
    make(tree, project, (projects_file.parent / profile).resolve() if isinstance(profile, str) and profile else None)


def _pin_entry(tree: Path, project: str, projects_file: Path, data: dict) -> None:
    """The project's entry put into the snapshot's copy of the projects file, which starts as the whole live file; skipped
    when its entry is there already or the copy is of another projects file."""
    folder, done = tree / FOLDER, tree / FOLDER / f"{project}.entry"
    source = folder / PROJECTS_SOURCE
    if done.is_file() or source.is_file() and not _same(source.read_text(encoding="utf-8").strip(), str(projects_file)):
        return
    copy = folder / PROJECTS
    held = json.loads(copy.read_text(encoding="utf-8")) if copy.is_file() else dict(data)
    held["projects"] = {**held.get("projects", {}), project: data["projects"][project]}
    folder.mkdir(parents=True, exist_ok=True)
    part = folder / (PROJECTS + ".part")
    part.write_text(json.dumps(held, indent=2), encoding="utf-8")
    os.replace(part, copy)
    source.write_text(str(projects_file) + "\n", encoding="utf-8")
    done.write_text(project + "\n", encoding="utf-8")


def _same(a: str, b: str) -> bool:
    return os.path.normcase(a) == os.path.normcase(b)


def make(tree: Path, project: str, live: Optional[Path]) -> None:
    """The profile folder live copied into the snapshot tree once, its files named in LIVE_FILES left out, so they stay live;
    OSError when the copy fails."""
    if live is None or not live.is_dir() or _source(tree, project).is_file():
        return
    copy = tree / FOLDER / project
    part = copy.with_name(project + ".part")
    shutil.rmtree(part, ignore_errors=True)
    shutil.rmtree(copy, ignore_errors=True)
    shutil.copytree(live, part, ignore=lambda folder, names: [n for n in names if Path(folder) == live and n in LIVE_FILES])
    part.rename(copy)
    _source(tree, project).write_text(str(live) + "\n", encoding="utf-8")
