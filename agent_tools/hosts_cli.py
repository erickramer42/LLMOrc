"""`agent_tools hosts list|check`: the registry of machines read, never changed (ADR-0242 step 1)."""

import sys
from pathlib import Path

from agent_tools import hosts, hosts_check, hosts_implied
from tasks.projects import projects_path


def line(host: hosts.Host, folder: Path | None = None) -> str:
    """`linux1 ssh linux on build,test,mutation places 0/1`, with its hours and, for an implied host, the key it is read
    from; no address."""
    text = (f"{host.name} {host.transport} {host.os or '?'} {'on' if host.on else 'off'} {','.join(host.roles) or '-'} "
            f"places {hosts.places(host.name, folder)}/{host.max_jobs}")
    text += f" hours {host.hours}" if host.hours else ""
    return text + (f" (implied by {host.source})" if host.implied else "")


def read(projects_file: Path, hosts_file: Path, git=hosts_implied.run_git) -> tuple:
    """(the registry, the notes of keys not read); HostsError for a hosts.json that cannot be used."""
    filed = hosts.load(hosts_file)
    implied, notes = hosts_implied.read(projects_file, git)
    return hosts.registry(filed, implied), notes


def list_lines(projects_file: Path, hosts_file: Path, folder: Path | None = None, git=hosts_implied.run_git) -> tuple:
    """(exit, lines, notes) of `hosts list`: no network call."""
    try:
        found, notes = read(projects_file, hosts_file, git)
    except hosts.HostsError as exc:
        return 2, [], [str(exc)]
    lines = [line(h, folder) for h in found] or [f"no hosts: none in {hosts_file.name} and no key implies one"]
    return 0, lines, notes


def main(args) -> int:
    projects_file, hosts_file = projects_path(), hosts.hosts_path()
    if args.hosts_cmd == "list":
        code, lines, notes = list_lines(projects_file, hosts_file)
    else:
        try:
            found, notes = read(projects_file, hosts_file)
        except hosts.HostsError as exc:
            print(exc, file=sys.stderr)
            return 2
        code, lines = hosts_check.check(found, [args.name] if args.name else [], hosts_implied.project_names(projects_file))
    for text in notes:
        print(f"note: {text}", file=sys.stderr)
    for text in lines:
        print(text)
    return code
