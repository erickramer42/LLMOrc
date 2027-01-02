"""agent_tools state-restore: lists the backup host's archives, prints one's contents, restores one to a new empty folder."""

import gzip
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import List, Optional

from agent_tools import state_archive, state_transcripts
from agent_tools.state_backup import SHOWN, human, reach_host
from agent_tools.state_backup_config import StateBackupError, load
from agent_tools.state_backup_host import Host, SshTransport

TRANSCRIPT_NAME = re.compile(r"t-(.+)-[0-9a-f]{8}" + re.escape(state_transcripts.SUFFIX))
NOTES = (
    "a restore writes only to the new folder; by hand afterwards:",
    "  logins: gh auth login, the AI client's sign-in, ssh keys and the tokens in the user environment (none is in an archive)",
    "  scheduled tasks: each job's --install --apply (agent_tools state-backup --project P --install --apply and the rest)",
    "  Ollama variants: ollama create each model variant from its Modelfile and pull the base models",
    "  paths: projects.json and the config name absolute paths of the old PC; edit them for this one",
)


def _clock(stamp: float) -> str:
    return datetime.fromtimestamp(stamp, timezone.utc).strftime("%Y-%m-%d %H:%M UTC")


def listing_lines(listing, project: str) -> List[str]:
    state = sorted((r for r in listing if r.kind == "state"), key=lambda r: r.name, reverse=True)
    trans = sorted((r for r in listing if r.kind == "transcripts"), key=lambda r: r.mtime, reverse=True)
    out = [f"state archives ({len(state)}, newest first):"]
    out += [f"  {r.name}  {human(r.size)}  {_clock(r.mtime)}" for r in state]
    out.append(f"transcripts ({len(trans)} files, {human(sum(r.size for r in trans))}, encrypted):")
    out += [f"  {r.name}  {human(r.size)}  {_clock(r.mtime)}" for r in trans[:SHOWN]]
    return out + ([f"  ... {len(trans) - SHOWN} more"] if len(trans) > SHOWN else [])


def fetched(host: Host, kind: str, name: str, folder: Path) -> Path:
    path = folder / "fetched"
    with open(path, "wb") as sink:
        host.fetch(kind, name, sink)
    return path


def contents(path: Path) -> List[str]:
    try:
        with tarfile.open(path, "r:gz") as tar:
            return [f"{m.size:>12}  {m.name}" for m in tar if m.isreg()]
    except (tarfile.TarError, OSError, EOFError) as exc:
        raise StateBackupError(f"the archive does not read as a tar.gz: {exc}") from None


def extract(path: Path, dest: Path) -> int:
    """Each regular member written under dest with its time; a member that would land outside dest refuses the whole restore."""
    root = dest.resolve()
    count = 0
    try:
        with tarfile.open(path, "r:gz") as tar:
            for member in tar:
                target = (root / member.name).resolve()
                if not member.isreg() or Path(member.name).is_absolute() or not target.is_relative_to(root):
                    raise StateBackupError(f"the archive holds {member.name!r}, which is not a plain file inside the folder: "
                                           f"nothing more was written")
                target.parent.mkdir(parents=True, exist_ok=True)
                with open(target, "wb") as out:
                    shutil.copyfileobj(tar.extractfile(member), out)
                os.utime(target, (member.mtime, member.mtime))
                count += 1
    except (tarfile.TarError, OSError, EOFError) as exc:
        raise StateBackupError(f"the archive did not extract: {exc}") from None
    return count


def left_out(path: Path) -> List[str]:
    """The files the backup refused or skipped, from the archive's own manifest: each must be made again by hand."""
    try:
        with tarfile.open(path, "r:gz") as tar:
            found = json.loads(tar.extractfile(state_archive.MANIFEST).read().decode("utf-8"))
        notes = [(kind, n["arc"], n["why"]) for kind in ("refused", "skipped") for n in found.get(kind, [])]
    except (tarfile.TarError, OSError, EOFError, KeyError, ValueError, AttributeError, TypeError):
        return [f"the archive has no readable {state_archive.MANIFEST}: its list of refused and skipped files is unknown"]
    if not notes:
        return []
    return ["not in this archive (make again by hand; a refused file is a secret or credential kept out on purpose):"] + \
        [f"  {kind} {arc}: {why}" for kind, arc, why in notes]


def decrypt(path: Path, key: Path, dest: Path) -> None:
    """A transcript's CMS file decrypted with the private key and gunzipped to dest."""
    plain = path.with_name("plain.gz")
    argv = [state_transcripts.find_openssl() or "openssl", "cms", "-decrypt", "-binary", "-inform", "DER", "-in", str(path), "-inkey", str(key), "-out", str(plain)]
    try:
        done = subprocess.run(argv, capture_output=True, text=True, timeout=state_transcripts.OPENSSL_S, check=False)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise StateBackupError(f"openssl could not run: {exc}") from None
    if done.returncode != 0:
        raise StateBackupError(f"openssl cms -decrypt failed (is --key the private half of the public key?): {done.stderr.strip()[:200]}")
    with gzip.open(plain, "rb") as src, open(dest, "wb") as out:
        shutil.copyfileobj(src, out)


def check_destination(dest: Path) -> None:
    if dest.exists() and (not dest.is_dir() or any(dest.iterdir())):
        raise StateBackupError(f"{dest} exists and is not an empty folder: a restore writes only to a new folder, never over files")
    dest.mkdir(parents=True, exist_ok=True)


def restore(host: Host, listing, name: Optional[str], dest: Path, key: Optional[str], say) -> None:
    state = sorted((r.name for r in listing if r.kind == "state"))
    name = name or (state[-1] if state else "")
    kind = next((r.kind for r in listing if r.name == name), "")
    if not kind:
        raise StateBackupError(f"the backup host holds no {name or 'state archive'}: run state-restore with no options to list them")
    if kind == "transcripts" and not key:
        raise StateBackupError("a transcript is encrypted: pass --key with the private key file kept offline")
    check_destination(dest)
    with tempfile.TemporaryDirectory(prefix="state-restore-") as scratch:
        path = fetched(host, kind, name, Path(scratch))
        if kind == "state":
            say(f"restored {extract(path, dest)} files from {name} to {dest}")
            for line in left_out(path):
                say(line)
        else:
            found = TRANSCRIPT_NAME.fullmatch(name)
            target = dest / (found.group(1) if found else name + ".jsonl")
            decrypt(path, Path(key), target)
            say(f"restored {name} to {target}")
    for line in NOTES:
        say(line)


def main(args, transport=None, say=print) -> int:
    """Exit 0 when the list, show or restore ran, 2 when it cannot (a config, host, archive or folder problem)."""
    try:
        cfg, placed = reach_host(load(args.project))
        for line in placed:
            say(line)
        host = Host(transport or SshTransport(cfg.host), cfg.folder)
        listing = host.listing()
        if args.to:
            restore(host, listing, args.name or args.show, Path(args.to), args.key, say)
        elif args.show:
            show(host, listing, args.show, say)
        else:
            say("\n".join([f"state-restore {cfg.project} <- {cfg.host}:{cfg.folder}", *listing_lines(listing, cfg.project)]))
    except StateBackupError as exc:
        print(f"cannot restore: {exc}", file=sys.stderr)
        return 2
    return 0


def show(host: Host, listing, name: str, say) -> None:
    found = next((r for r in listing if r.name == name), None)
    if found is None:
        raise StateBackupError(f"the backup host holds no {name}: run state-restore with no options to list them")
    if found.kind == "transcripts":
        say(f"{name}: {human(found.size)}, an encrypted transcript: restore it with --to <new folder> --key <private key>")
        return
    with tempfile.TemporaryDirectory(prefix="state-restore-") as scratch:
        say("\n".join([f"{name} ({human(found.size)}):", *contents(fetched(host, "state", name, Path(scratch)))]))

