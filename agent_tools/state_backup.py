"""agent_tools state-backup: the state outside git copied to the backup host over ssh, a dry run unless --apply (ADR-0194)."""

import os
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import List, Optional, Tuple

from agent_tools import host_place, hosts, state_archive, state_backup_record, state_retention, state_transcripts
from agent_tools.state_backup_config import Config, StateBackupError, load
from agent_tools.state_backup_host import Host, SshTransport
from tasks import job_install
from tasks.board import records_dir

SHOWN = 12
KEY_NOTES = (
    "transcript key: make the key pair on another machine, never on this PC or the backup host:",
    '  openssl req -x509 -newkey rsa:4096 -keyout state-backup.key -out state-backup.crt -days 36500 -subj "/CN=state-backup"',
    "copy only state-backup.crt here and set state_backup.transcripts.public_key to its path; keep state-backup.key",
    "offline (a password manager or a drive kept elsewhere): without it the transcripts cannot be read again.",
)


def human(size: float) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if size < 1024 or unit == "GB":
            return f"{size:.0f} {unit}" if unit == "B" else f"{size:.1f} {unit}"
        size /= 1024
    return ""


def _notes(title: str, notes) -> List[str]:
    out = [f"    {title} {n.arc}: {n.why}" for n in notes[:SHOWN]]
    return out + ([f"    ... {len(notes) - SHOWN} more {title}"] if len(notes) > SHOWN else [])


def _taken_lines(taken: state_archive.Taken) -> List[str]:
    return ([f"  state: {taken.files} files, {human(taken.size)} before compression, {len(taken.refused)} refused, "
             f"{len(taken.skipped)} skipped"] + _notes("refused", taken.refused) + _notes("skipped", taken.skipped))


def _drop_lines(drops, apply: bool) -> List[str]:
    verb = "dropped" if apply else "would drop"
    return [f"  {verb} {d.remote.kind}/{d.remote.name} ({human(d.remote.size)}): {d.why}" for d in drops]


def _used(host: Host) -> Tuple[list, int]:
    listing = host.listing()
    return listing, sum(r.size for r in listing)


def _send_state(cfg: Config, host: Host, entries, now: datetime, records: Path, lines: List[str]) -> bool:
    name = state_retention.state_name(cfg.project, now)
    made: List[state_archive.Taken] = []
    try:
        size = host.put("state", name, lambda out: made.append(state_archive.write_archive(out, entries, cfg.max_file_bytes,
                                                                                            cfg.project, now)))
        host.commit("state", name, size, archive=True)
    except StateBackupError as exc:
        lines.append(f"  state: failed: {exc}")
        return False
    taken = made[0]
    lines += [f"  state: {name} {human(size)} ({taken.files} files, {len(taken.refused)} refused, {len(taken.skipped)} skipped)"]
    lines += _notes("refused", taken.refused) + _notes("skipped", taken.skipped)
    state_backup_record.mark_good(records, cfg.project, name, size, 0, now)
    return True


def _send_transcripts(cfg: Config, host: Host, items, now: datetime, records: Path, encrypt, lines: List[str]) -> bool:
    manifest_file = state_backup_record.manifest_path(records, cfg.project)
    try:
        done = state_transcripts.copy(items, host, cfg.transcripts, manifest_file, state_backup_record.read(manifest_file),
                                      now, encrypt)
    except StateBackupError as exc:
        lines.append(f"  transcripts: nothing sent: {exc}")
        return False
    lines.append(f"  transcripts: {done.files} of {len(items)} files, {human(done.sent)} encrypted")
    lines += _notes("failed", done.failed)
    if not done.failed:
        state_backup_record.mark_transcripts_good(records, cfg.project, now)
    return not done.failed


def execute(cfg: Config, apply: bool, host: Host, records: Path, now: datetime,
            encrypt=state_transcripts.openssl_encrypt) -> Tuple[int, List[str]]:
    """(exit code, report lines): 0 when every set copied or the dry run read, 1 when one failed or the disk guard refused."""
    entries = state_archive.select(cfg.root, cfg.include, cfg.exclude, (hosts.hosts_path(),))
    manifest = state_backup_record.read(state_backup_record.manifest_path(records, cfg.project))
    listing, used = _used(host)
    where = f"{cfg.host}:{cfg.folder}"
    items, total = (state_transcripts.pending(cfg.transcripts, manifest, {r.name for r in listing if r.kind == "transcripts"}, where)
                    if cfg.transcripts else ([], 0))
    estimate = sum(e.size for e in entries) + sum(i.size for i in items)
    free = host.free_bytes()
    lines = [f"state-backup {cfg.project} -> {cfg.host}:{cfg.folder}: " + ("applying" if apply else "dry run (pass --apply to copy)"),
             f"  host: {human(free)} free, {human(used)} used of the {human(cfg.cap_bytes)} cap; this run reads at most "
             f"{human(estimate)} ({len(entries)} state files, {len(items)} of {total} transcripts to copy)"]
    short = free - estimate < cfg.min_free_bytes
    if not apply:
        lines += _taken_lines(state_archive.survey(entries, cfg.max_file_bytes))
        if cfg.transcripts and cfg.transcripts.public_key is None:
            lines += list(KEY_NOTES)
        if short:
            lines.append(f"  would refuse: copying up to {human(estimate)} would leave {human(max(free - estimate, 0))} free, "
                         f"under the {human(cfg.min_free_bytes)} minimum; --apply would copy nothing")
        return 0, lines + _drop_lines(state_retention.plan(listing, cfg.project, cfg.keep_daily, cfg.keep_weekly,
                                                           cfg.cap_bytes), False)
    if short:
        return 1, lines + [f"  refused: copying up to {human(estimate)} would leave {human(max(free - estimate, 0))} free, "
                           f"under the {human(cfg.min_free_bytes)} minimum; nothing was copied"]
    host.clear_parts()
    ok = _send_state(cfg, host, entries, now, records, lines)
    if cfg.transcripts:
        ok = _send_transcripts(cfg, host, items, now, records, encrypt, lines) and ok
    listing, used = _used(host)
    drops = state_retention.plan(listing, cfg.project, cfg.keep_daily, cfg.keep_weekly, cfg.cap_bytes)
    host.drop([d.remote for d in drops])
    gone = {d.remote.name for d in drops}
    if cfg.transcripts:
        state_transcripts.mark_dropped(state_backup_record.manifest_path(records, cfg.project),
                                       {d.remote.name for d in drops if d.remote.kind == "transcripts"}, where)
    used = sum(r.size for r in listing if r.name not in gone)
    lines += _drop_lines(drops, True) + [f"  host now uses {human(used)} of the {human(cfg.cap_bytes)} cap"]
    if ok:
        record = state_backup_record.read(state_backup_record.record_path(records, cfg.project))
        record["used_bytes"] = used
        state_backup_record.write(state_backup_record.record_path(records, cfg.project), record)
    return (0 if ok else 1), lines


def reach_host(cfg: Config, environ: Optional[dict] = None) -> Tuple[Config, List[str]]:
    """The config with the host its backup step reaches (ADR-0242 step 5), and the `host:` line: the first hosts.json
    host lanes.json's hosts.steps.backup takes, else state_backup.host; that host alone when the step is left out."""
    notes: List[str] = []
    got = host_place.reach("backup", cfg.lanes, os.environ if environ is None else environ, notes.append)
    if got is None or got.host is None:
        if not cfg.host:
            passed = f" ({'; '.join(got.tried) or 'none holds the role, os and tools it names'})" if got is not None else ""
            raise StateBackupError(f"{cfg.project}'s backup has no host{passed}: set state_backup.host to user@host, or "
                                   f"name the backup step in lanes.json's hosts.steps and give a hosts.json host the "
                                   f"backup role")
        return cfg, notes + ([got.line("backup", cfg.host)] if got is not None else [])
    return cfg._replace(host=got.address), notes + [got.line("backup", cfg.host)]


def main(args, transport=None, records: Optional[Path] = None, now: Optional[datetime] = None,
         encrypt=state_transcripts.openssl_encrypt) -> int:
    """Exit 0 when the run or dry run read, 1 when a set failed or the disk guard refused, 2 when the config cannot be used."""
    if getattr(args, "install", False):
        code = job_install.command("state-backup", args.project, args.apply, getattr(args, "os", None))
        print("\n".join(KEY_NOTES))
        return code
    try:
        cfg, placed = reach_host(load(args.project))
        code, lines = execute(cfg, args.apply, Host(transport or SshTransport(cfg.host), cfg.folder), records or records_dir(),
                              now or datetime.now(timezone.utc), encrypt)
    except StateBackupError as exc:
        print(f"cannot run the state backup: {exc}", file=sys.stderr)
        return 2
    print("\n".join(lines[:1] + placed + lines[1:]))
    return code
