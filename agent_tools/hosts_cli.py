"""`agent_tools hosts list|check|drain|resume`: the registry read (ADR-0242 step 1), a host drained or resumed here (step 3)."""

import sys
import time
from pathlib import Path

from agent_tools import hosts, hosts_check, hosts_implied, hosts_state
from tasks.projects import projects_path


def line(host: hosts.Host, folder: Path | None = None, now: float | None = None, live=hosts_state.alive) -> str:
    """`linux1 ssh linux on build,test,mutation places 1/1 (havne parity 6d4ac2d) drained`, with its hours and, for an
    implied host, the key it is read from; no address."""
    now = time.time() if now is None else now
    held = hosts_state.runs(folder, now, live, host.name)
    text = (f"{host.name} {host.transport} {host.os or '?'} {'on' if host.on else 'off'} {','.join(host.roles) or '-'} "
            f"places {len(held)}/{host.max_jobs}")
    text += f" ({', '.join(r.what or 'a run' for r in held)})" if held else ""
    text += " drained" if hosts_state.drained(host.name, folder) else ""
    since = hosts_state.down_since(host.name, folder, now)
    text += f" {hosts_state.down_text(since)}" if since is not None else ""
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


def mark(cmd: str, name: str, projects_file: Path, hosts_file: Path, folder: Path | None = None,
         git=hosts_implied.run_git, live=hosts_state.alive) -> tuple:
    """(exit, lines, notes) of `hosts drain|resume <name>`: the drain mark written or removed on this machine, for a
    hosts.json host alone (the placer takes an old key's implied host with no place and no mark)."""
    try:
        found, notes = read(projects_file, hosts_file, git)
    except hosts.HostsError as exc:
        return 2, [], [str(exc)]
    host = next((h for h in found if h.name == name), None)
    if host is None:
        return 2, [], notes + [f"no host {name}: `hosts list` names the hosts"]
    if host.implied:
        return 2, [], notes + [f"{name} is implied by {host.source}, so the placer takes it with no drain mark: name it "
                               f"in {hosts_file.name} to {cmd} it"]
    if cmd == "resume":
        done = hosts_state.resume(name, folder)
        return 0, [f"{name} resumed: new steps go there again" if done else f"{name} is not drained"], notes
    done = hosts_state.drain(name, folder)
    held = hosts_state.runs(folder, None, live, name)
    ends = f"; {len(held)} run{'s' if len(held) != 1 else ''} there end{'s' if len(held) == 1 else ''} as before" if held else ""
    return 0, [(f"{name} drained: no new step goes there until `hosts resume {name}`" if done
                else f"{name} is drained already") + ends], notes


def main(args) -> int:
    projects_file, hosts_file = projects_path(), hosts.hosts_path()
    if args.hosts_cmd == "list":
        code, lines, notes = list_lines(projects_file, hosts_file)
    elif args.hosts_cmd in ("drain", "resume"):
        code, lines, notes = mark(args.hosts_cmd, args.name, projects_file, hosts_file)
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
