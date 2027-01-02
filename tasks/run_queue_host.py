"""A run-queue run on the hosts.json host its resource names, sent there as a git bundle (ADR-0242 step 4); no model."""

import re
import shlex
import subprocess
import sys
import time
import uuid
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Callable, Optional

from agent_tools import host_place, hosts, hosts_state, remote_slot

ROLE = "gpu"
SEND_FAILED = 97
TREE_BUSY = 98
LOST = remote_slot.LOST
REF = "refs/llmorch-send/"
MARK = "run-queue: sent "
STOP_NAME = "llmorch-run-stop"
POLL_S = 5.0
SHORT_S = 30
GIT_S = 600
LOG_HEAD = 65536
# trap: MARK is printed only once the command is about to start, so a log without it means nothing ran on the host
SEND = r"""set -u
src=$1 head=$2 ref=$3 cwd=$4 cmd=$5 resume=$6 item=$7
mkdir -p "$src" && cd "$src" || exit 97
[ -e .git ] || git init -q || exit 97
t=$(mktemp) || exit 97
cat > "$t" && git fetch -q --no-tags "$t" "$ref" && git -c advice.detachedHead=false checkout -q --force --detach "$head"
c=$?
rm -f "$t"
[ "$c" = 0 ] || exit 97
stop="$(git rev-parse --absolute-git-dir)/llmorch-run-stop" || exit 97
rm -f "$stop"
cd "./$cwd" || exit 97
export RUN_QUEUE_STOP_FILE="$stop" RUN_QUEUE_RESUME="$resume" RUN_QUEUE_ITEM="$item"
exec bash -lc 'cd "$1" || exit 97; echo "run-queue: sent $3 to $1"; eval "$2"' run-queue "$(pwd)" "$cmd" "$head" </dev/null
"""


def folder() -> Path:
    """The hosts' places, the ones step 2's placer takes."""
    return host_place.places_dir()


def named(filed: list, resource: str) -> Optional[hosts.Host]:
    """The hosts.json host the resource names; None keeps the resource a place of that name on this machine."""
    return next((h for h in filed if h.name == resource), None)


def _inside(cwd: str) -> bool:
    path = PurePosixPath(cwd.replace("\\", "/"))
    return not (path.is_absolute() or re.match(r"^[A-Za-z]:", cwd) or ".." in path.parts)


def wait_reason(host: hosts.Host, cwd: Optional[str], environ: dict, place_folder: Optional[Path] = None,
                now: Optional[float] = None) -> str:
    """Why the host takes no run now, with no network call (empty when it may): a host that cannot take the run at all,
    one that is off, drained or down, an ssh host's address variable unset, or every place taken."""
    place_folder, now = place_folder or folder(), time.time() if now is None else now
    if ROLE not in host.roles:
        why = "has no gpu role in hosts.json"
    elif host.transport not in ("local", "ssh"):
        why = f"is a {host.transport} host; a run goes on a local or ssh host"
    elif host.transport == "ssh" and host.os == "windows":
        why = "runs windows; a run goes on a linux or macos ssh host"
    elif host.transport == "ssh" and not host.src:
        why = "names no src, the copy of the tree a run goes into"
    elif host.transport == "ssh" and cwd and not _inside(cwd):
        why = f"takes a run.cwd inside the tree, not {cwd}"
    else:
        why = hosts_state.state(host, place_folder, now)
        if why == "down":
            why = hosts_state.down_text(hosts_state.down_since(host.name, place_folder, now) or now)
    if not why and host.transport == "ssh" and not (environ.get(host.address_env) or "").strip():
        why = f"{host.address_env} is not set"
    if not why:
        held = len(hosts_state.runs(place_folder, now, name=host.name))
        why = f"places {held}/{host.max_jobs} taken" if held >= host.max_jobs else ""
    return f"{host.name}: {why}" if why else ""


def snapshot(host: hosts.Host, project: str, head: str) -> dict:
    """What the run's start record keeps of the host, {project} filled; the address stays in its variable."""
    fill = lambda text: text.replace("{project}", project)  # noqa: E731
    return {"name": host.name, "transport": host.transport, "address_env": host.address_env, "src": fill(host.src),
            "lock": fill(host.lock), "connect_timeout_s": host.connect_timeout_s, "max_jobs": host.max_jobs,
            "label": " ".join(filter(None, (project, ROLE, head[:7])))}


def _host(placed: dict) -> hosts.Host:
    return hosts.Host(placed["name"], placed["transport"], address_env=placed.get("address_env", ""),
                      src=placed.get("src", ""), lock=placed.get("lock", ""),
                      connect_timeout_s=placed.get("connect_timeout_s", hosts.CONNECT_S), max_jobs=placed.get("max_jobs", 1))


def _rule(placed: dict):
    return host_place.as_rule(_host(placed), None, "", "")


def probe(host: hosts.Host, environ: dict, run=None) -> str:
    """Empty when an ssh host answers a `true` within its connect bound (a local host always does), else why not."""
    if host.transport != "ssh":
        return ""
    rule = host_place.as_rule(host, None, "", "")
    why = remote_slot.probe(rule, (environ.get(host.address_env) or "").strip(), run)
    return f"{host.name}: {why}" if why else ""


def take(placed: dict, top: str, environ: dict, say=print):
    """One of the host's places, taken at once or not at all (None), held until `drop`."""
    place_folder = folder()
    place_folder.mkdir(parents=True, exist_ok=True)
    place = host_place.place_lock(_host(placed), place_folder, top, environ)
    return place if place.take_now(False, placed.get("label", ""), say) else None


@dataclass
class Ran:
    """What a run on an ssh host gave: the command's exit, else None with why; `again` when nothing started there
    and the next pass starts it again."""
    code: Optional[int]
    note: str = ""
    again: bool = False


def _git(root: str, run: Callable, *args: str) -> subprocess.CompletedProcess:
    return run(["git", "-C", root, *args], capture_output=True, text=True, timeout=GIT_S, check=False)


def bundle(root: str, head: str, target: Path, run: Callable = subprocess.run) -> str:
    """The project root's history at head written to target under a ref made for it and removed after; the ref, or
    OSError with git's words."""
    ref = REF + uuid.uuid4().hex
    made = _git(root, run, "update-ref", ref, head)
    if made.returncode:
        raise OSError(f"the project root cannot name {head[:12]} for the bundle: {' '.join((made.stderr or '').split())[:200]}")
    try:
        out = _git(root, run, "bundle", "create", "-q", str(target), ref)
    finally:
        _git(root, run, "update-ref", "-d", ref)
    if out.returncode:
        raise OSError(f"the project root could not bundle {head[:12]}: {' '.join((out.stderr or '').split())[:200]}")
    return ref


def command(rule, head: str, ref: str, cwd: str, cmd: str, resume: bool, item: str) -> str:
    """The host's command line: SEND under the host's lock on its copy (exit TREE_BUSY while a run holds it), the copy
    in double quotes so the host's $HOME reads there."""
    line = " ".join(["sh", "-c", shlex.quote(SEND), "run-queue", f'"{rule.src}"',
                     *map(shlex.quote, (head, ref, cwd, cmd, "1" if resume else "0", item))])
    return f'flock -n -E {TREE_BUSY} "{rule.host_lock}" {line}' if rule.host_lock else line


def stop_command(rule) -> str:
    return f'touch "$(git -C "{rule.src}" rev-parse --absolute-git-dir)/{STOP_NAME}"'


def _started(log: str, head: str) -> bool:
    try:
        with open(log, "rb") as handle:
            return (MARK + head).encode("utf-8") in handle.read(LOG_HEAD)
    except OSError:
        return False


def _wait(proc, rule, where: str, stop_file: str, run, say) -> int:
    """The ssh call's exit; a stop asked here while it runs is passed on to the host once."""
    passed = False
    while True:
        try:
            return proc.wait(timeout=POLL_S)
        except subprocess.TimeoutExpired:
            if passed or not (stop_file and Path(stop_file).is_file()):
                continue
            passed = True
            code = run(remote_slot.ssh(rule, where, stop_command(rule)), None, SHORT_S)
            say(f"run-queue: stop passed on to {rule.name}" + (f" (ssh exit {code})" if code else ""))


def run_remote(rec: dict, record: Path, environ: dict, run: Callable = subprocess.run, popen: Callable = subprocess.Popen,
               ssh_run: Callable = remote_slot.run_ssh, say=print, clock: Callable[[], float] = time.time) -> Ran:
    """The record's command on its ssh host: the bundle of its head sent into the host's copy, the command run in the
    run's cwd there with the run queue's variables, its output appended to the log. A host lost in mid-run (ssh's
    255) is marked down and the run ends failed, since its resource names that host and no other."""
    placed, head = rec["host"], rec["head"]
    rule, where = _rule(placed), (environ.get(placed["address_env"]) or "").strip()
    if not where:
        return Ran(None, f"{placed['address_env']} is not set", again=True)
    target = record.with_suffix(".bundle")
    try:
        ref = bundle(rec["root"], head, target, run)
        line = command(rule, head, ref, rec.get("host_cwd") or "", rec["cmd"], rec.get("resume", False), rec.get("item", ""))
        say(f"run-queue: {rec.get('item')} on {placed['name']} at {head[:12]}")
        sys.stdout.flush()
        with target.open("rb") as given:
            proc = popen(remote_slot.ssh(rule, where, line, stdin=True), stdin=given)
            code = _wait(proc, rule, where, rec.get("stop_file", ""), ssh_run, say)
    finally:
        target.unlink(missing_ok=True)
    if _started(rec.get("log", ""), head):
        if code == LOST:
            hosts_state.mark_down(placed["name"], folder(), clock())
            return Ran(code, f"{placed['name']} went quiet over ssh in mid-run; it is marked down")
        return Ran(code)
    if code == TREE_BUSY and rule.host_lock:
        return Ran(None, f"a run on {placed['name']} holds {rule.host_lock}, the lock on its copy", again=True)
    if code == LOST:
        hosts_state.mark_down(placed["name"], folder(), clock())
        return Ran(None, f"{placed['name']} did not answer over ssh; it is marked down", again=True)
    return Ran(None, f"the send to {placed['name']} failed (exit {code}); the log says why")
