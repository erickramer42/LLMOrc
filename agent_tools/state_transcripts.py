"""The transcript set: each new or changed session file compressed, encrypted to a public key and copied once."""

import functools
import gzip
import hashlib
import os
import re
import shutil
import subprocess
import tempfile
from datetime import datetime
from pathlib import Path
from typing import Callable, List, NamedTuple, Optional, Set, Tuple

from agent_tools import state_archive, state_backup_record
from agent_tools.state_backup_config import StateBackupError, Transcripts
from agent_tools.state_backup_host import Host

CHUNK = 1024 * 1024
SAVE_EVERY = 25
MAX_FAILURES = 5
OPENSSL_S = 600
SUFFIX = ".gz.cms"


class Item(NamedTuple):
    path: Path
    rel: str
    remote: str
    size: int
    mtime_ns: int


class Outcome(NamedTuple):
    files: int
    sent: int
    failed: Tuple[state_archive.Note, ...]


Encrypt = Callable[[Path, Path, Path], None]


def remote_name(rel: str) -> str:
    safe = re.sub(r"[^A-Za-z0-9._~-]", "_", rel.replace("/", "~"))[-150:].lstrip(".-")
    return f"t-{safe}-{hashlib.sha1(rel.encode('utf-8')).hexdigest()[:8]}{SUFFIX}"


def pending(cfg: Transcripts, manifest: dict, on_host: Optional[Set[str]] = None, where: str = "") -> Tuple[List[Item], int]:
    """(the files not yet copied or changed since, the count of files under the root): a copied file is skipped while its size and time hold
    and, given the names on the host, its remote name is there (a changed host or folder, or a file lost there, copies it again) or the cap
    dropped it at `where` (host:folder), which the manifest records so it is not sent every night."""
    entries = state_archive.select(cfg.root, cfg.include, cfg.exclude)
    items = []
    for entry in entries:
        try:
            stat = entry.path.stat()
        except OSError:
            continue
        done = manifest.get(entry.arc) or {}
        remote = remote_name(entry.arc)
        same = done.get("size") == stat.st_size and done.get("mtime_ns") == stat.st_mtime_ns
        if same and (on_host is None or remote in on_host or (where and done.get("dropped") == where)):
            continue
        items.append(Item(entry.path, entry.arc, remote, stat.st_size, stat.st_mtime_ns))
    return items, len(entries)


def mark_dropped(manifest_file: Path, names: Set[str], where: str) -> None:
    """Records in the manifest that the cap dropped these remote names, so a file unchanged since is not sent again."""
    manifest = state_backup_record.read(manifest_file)
    hit = False
    for done in manifest.values():
        if isinstance(done, dict) and done.get("remote") in names:
            done["dropped"] = where
            hit = True
    if hit:
        state_backup_record.write(manifest_file, manifest)


def find_openssl(windows: Optional[bool] = None) -> Optional[str]:
    """openssl on the PATH, else on Windows the one Git for Windows keeps beside git (its install puts only Git\\cmd on the PATH)."""
    found = shutil.which("openssl")
    if found or not (os.name == "nt" if windows is None else windows):
        return found
    git = shutil.which("git")
    if not git:
        return None
    root = Path(git).resolve().parent.parent
    for sub in ("usr/bin", "mingw64/bin"):
        candidate = root / sub / "openssl.exe"
        if candidate.is_file():
            return str(candidate)
    return None


def openssl_encrypt(src: Path, dest: Path, cert: Path) -> None:
    """src encrypted to the certificate's public key as one DER CMS file (AES-256 with a key wrapped for the certificate)."""
    argv = [find_openssl() or "openssl", "cms", "-encrypt", "-binary", "-aes256", "-outform", "DER", "-in", str(src), "-out", str(dest), str(cert)]
    try:
        done = subprocess.run(argv, capture_output=True, text=True, timeout=OPENSSL_S, check=False)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise StateBackupError(f"openssl could not run: {exc}") from None
    if done.returncode != 0:
        raise StateBackupError(f"openssl cms -encrypt failed: {done.stderr.strip()[:200]}")


def check_key(cfg: Transcripts) -> Path:
    if cfg.public_key is None:
        raise StateBackupError("state_backup.transcripts.public_key is not set: no transcript leaves this PC unencrypted "
                               "(--install says how to make the key pair)")
    if not cfg.public_key.is_file():
        raise StateBackupError(f"the public key {cfg.public_key} is not a file")
    return cfg.public_key


def stream(path: Path, out) -> None:
    with open(path, "rb") as handle:
        shutil.copyfileobj(handle, out, CHUNK)


def pack(item: Item, folder: Path, key: Path, encrypt: Encrypt) -> Path:
    """item's first size bytes gzipped, then encrypted; returns the encrypted file's path."""
    gz, sealed = folder / "part.gz", folder / "part.cms"
    left = item.size
    with open(item.path, "rb") as src, gzip.open(gz, "wb", compresslevel=6) as dst:
        while left > 0:
            block = src.read(min(CHUNK, left))
            if not block:
                break
            dst.write(block)
            left -= len(block)
    encrypt(gz, sealed, key)
    gz.unlink()
    return sealed


def copy(items: List[Item], host: Host, cfg: Transcripts, manifest_file: Path, manifest: dict, now: datetime,
         encrypt: Encrypt = openssl_encrypt) -> Outcome:
    """Copies each item and records it in the manifest on success; a failed file is listed and the next one tried."""
    key = check_key(cfg)
    if encrypt is openssl_encrypt and not find_openssl():
        raise StateBackupError("transcripts need openssl (on the PATH, or beside git in Git for Windows' usr\\bin or mingw64\\bin); "
                               "nothing was sent")
    sent, failed, count, streak = 0, [], 0, 0
    try:
        for item in items:
            with tempfile.TemporaryDirectory(prefix="state-backup-") as scratch:
                try:
                    sealed = pack(item, Path(scratch), key, encrypt)
                    size = host.put("transcripts", item.remote, functools.partial(stream, sealed))
                    host.commit("transcripts", item.remote, size, archive=False)
                except (StateBackupError, OSError) as exc:
                    failed.append(state_archive.Note(item.rel, str(exc)))
                    streak += 1
                    if streak >= MAX_FAILURES:
                        break
                    continue
            streak = 0
            manifest[item.rel] = {"size": item.size, "mtime_ns": item.mtime_ns, "remote": item.remote,
                                  "sent_utc": state_backup_record.utc_text(now)}
            sent += size
            count += 1
            if count % SAVE_EVERY == 0:
                state_backup_record.write(manifest_file, manifest)
    finally:
        state_backup_record.write(manifest_file, manifest)
    return Outcome(count, sent, tuple(failed))
