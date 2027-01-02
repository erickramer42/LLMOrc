"""Which state files a backup takes and the one streamed tar.gz of them, each read once, scanned and refused by name."""

import glob
import gzip
import io
import json
import os
import tarfile
from datetime import datetime
from pathlib import Path
from typing import IO, Callable, Iterator, List, NamedTuple, Optional, Sequence, Tuple

from agent_tools import state_scan
from agent_tools.state_backup_record import utc_text
from tasks.projects import _glob

MANIFEST = "STATE_BACKUP.json"
COMPRESS_LEVEL = 6


class Entry(NamedTuple):
    path: Path
    arc: str
    size: int


class Note(NamedTuple):
    arc: str
    why: str


class Read(NamedTuple):
    data: Optional[bytes]
    mtime: float
    note: Optional[Note]
    refused: bool


class Taken(NamedTuple):
    files: int
    size: int
    refused: Tuple[Note, ...]
    skipped: Tuple[Note, ...]


def arcname(path: Path, root: Path) -> str:
    """The posix path inside root, or external/<drive>/<path> for a file elsewhere; `..` parts are resolved first, since relative_to is lexical."""
    path = Path(os.path.normpath(path))
    try:
        return path.relative_to(root).as_posix()
    except ValueError:
        parts = [p.replace(":", "").strip("\\/") for p in path.parts]
        return "external/" + "/".join(p for p in parts if p)


def dotdot(arc: str) -> bool:
    return ".." in arc.replace("\\", "/").split("/")


def _files_under(path: Path) -> Iterator[Path]:
    if path.is_file():
        yield path
        return
    for folder, _, names in os.walk(path):
        for name in sorted(names):
            yield Path(folder, name)


def select(root: Path, include: Sequence[str], exclude: Sequence[str], extra: Sequence[Path] = ()) -> List[Entry]:
    """Every file the include paths and globs name, and each `extra` file that exists (hosts.json, ADR-0242), less the exclude
    globs (matched on the archive name), sorted and once each."""
    blocked = [_glob(g) for g in exclude]
    found = {}
    named = [glob.glob(p, root_dir=str(root), recursive=True, include_hidden=True) for p in include]
    for matches in named + [[str(p)] for p in extra if Path(p).is_file()]:
        for match in matches:
            for path in _files_under(Path(root, match)):
                arc = arcname(path, root)
                if arc in found or any(b.fullmatch(arc) for b in blocked):
                    continue
                try:
                    found[arc] = Entry(path, arc, path.stat().st_size)
                except OSError:
                    continue
    return [found[a] for a in sorted(found)]


def read_clean(entry: Entry, limit: int) -> Read:
    """The file's bytes as of one read (never more than its size when it was opened; a log may end mid-line), or why it is left out."""
    why = "an archive name with a .. part (a restore would refuse it)" if dotdot(entry.arc) else state_scan.name_reason(entry.arc)
    if why:
        return Read(None, 0.0, Note(entry.arc, why), True)
    try:
        with open(entry.path, "rb") as handle:
            size = os.fstat(handle.fileno()).st_size
            if size > limit:
                return Read(None, 0.0, Note(entry.arc, f"over max_file_mb ({size} bytes)"), False)
            data = handle.read(size)
            mtime = os.fstat(handle.fileno()).st_mtime
    except OSError as exc:
        return Read(None, 0.0, Note(entry.arc, f"unreadable: {exc.strerror or exc}"), False)
    why = state_scan.content_reason(data)
    if why:
        return Read(None, 0.0, Note(entry.arc, why), True)
    return Read(data, mtime, None, False)


def survey(entries: Sequence[Entry], limit: int, take: Callable[[Entry, Read], None] = lambda e, r: None) -> Taken:
    """Reads every entry once, hands each clean one to take, and counts what was taken, refused and skipped."""
    files = size = 0
    refused: List[Note] = []
    skipped: List[Note] = []
    for entry in entries:
        got = read_clean(entry, limit)
        if got.data is None:
            (refused if got.refused else skipped).append(got.note)
            continue
        take(entry, got)
        files += 1
        size += len(got.data)
    return Taken(files, size, tuple(refused), tuple(skipped))


def write_archive(out: IO[bytes], entries: Sequence[Entry], limit: int, project: str, now: datetime) -> Taken:
    """One tar.gz streamed to out, owner-only members, then a manifest member naming what was refused and skipped."""
    with gzip.GzipFile(filename="", fileobj=out, mode="wb", compresslevel=COMPRESS_LEVEL) as packed, \
            tarfile.open(fileobj=packed, mode="w|") as tar:

        def add(entry: Entry, got: Read) -> None:
            info = tarfile.TarInfo(entry.arc)
            info.size, info.mtime, info.mode = len(got.data), int(got.mtime), 0o600
            tar.addfile(info, io.BytesIO(got.data))

        taken = survey(entries, limit, add)
        text = json.dumps({"project": project, "made_utc": utc_text(now), "files": taken.files,
                           "refused": [n._asdict() for n in taken.refused],
                           "skipped": [n._asdict() for n in taken.skipped]}, indent=1).encode("utf-8")
        info = tarfile.TarInfo(MANIFEST)
        info.size, info.mtime, info.mode = len(text), int(now.timestamp()), 0o600
        tar.addfile(info, io.BytesIO(text))
    return taken
