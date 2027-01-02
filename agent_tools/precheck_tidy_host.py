"""precheck's clang-tidy on a hosts.json host, its lines judged here (ADR-0242 step 6); no model."""

import json
import posixpath
import shlex
import subprocess
import tempfile
from pathlib import Path
from typing import Callable, List, Optional, Tuple

from agent_tools import host_place, precheck, remote_slot
from tasks import run_queue_host

STEP = "tidy"
BINARY = "clang-tidy"
SEND_S = 600
# trap: the host prints its root, the first build folder with a database (empty for none), then that database
SEND = r"""set -u
src=$1 head=$2 ref=$3
shift 3
mkdir -p "$src" && cd "$src" || exit 97
[ -e .git ] || git init -q || exit 97
t=$(mktemp) || exit 97
cat > "$t" && git fetch -q --no-tags "$t" "$ref" && git -c advice.detachedHead=false checkout -q --force --detach "$head"
c=$?
rm -f "$t"
[ "$c" = 0 ] || exit 97
pwd -P
for d in "$@" build*; do
  if [ -f "$d/compile_commands.json" ]; then echo "$d"; cat "$d/compile_commands.json"; exit 0; fi
done
echo
"""
RUN = 'cd "$1" || exit 97; shift; exec "$@"'
Ssh = Callable[[list, object, Optional[float]], Tuple[int, str, str]]


class Lost(Exception):
    """ssh went quiet in mid-run (its 255): the placer marks the host down and tries the next one."""


class Refused(Exception):
    """The host cannot take the run; the message says why, and the next host or this machine takes it."""


def placement(lanes: Optional[Path], env: dict, project: str) -> Tuple[Optional[host_place.Placement], List[str]]:
    """(the tidy step's hosts, None when lanes.json's hosts.steps leaves it out; the lines said while reading them)."""
    said: List[str] = []
    return host_place.tree_targets(STEP, lanes, env, project, said.append), said


def run_ssh(argv: list, given=None, timeout: Optional[float] = None) -> Tuple[int, str, str]:
    """(exit, stdout, stderr) of an ssh call with stdin from `given` (/dev/null without one); 124 on a timeout, 127
    when there is no ssh."""
    try:
        done = subprocess.run(argv, stdin=given or subprocess.DEVNULL, capture_output=True, timeout=timeout, check=False)
    except FileNotFoundError:
        return 127, "", "no ssh on this machine"
    except subprocess.TimeoutExpired:
        return 124, "", f"no end within {timeout} s"
    return done.returncode, done.stdout.decode("utf-8", "replace"), done.stderr.decode("utf-8", "replace")


def _held(rule) -> str:
    return f"a run there holds {rule.host_lock}, the lock on its copy of the tree"


def send(rule, where: str, repo: str, head: str, ssh: Ssh) -> Tuple[str, str, str]:
    """(the copy's root on the host, the folder of its compile database, that database's text) once the head is sent
    there as a bundle and checked out, under the host's lock on the copy."""
    with tempfile.TemporaryDirectory() as tmp:
        bundle = Path(tmp) / "tidy.bundle"
        try:
            ref = run_queue_host.bundle(repo, head, bundle)
        except OSError as exc:
            raise Refused(str(exc)) from None
        line = " ".join(["sh", "-c", shlex.quote(SEND), "tidy", f'"{rule.src}"',
                         *map(shlex.quote, (head, ref, *precheck.TREES))])
        with bundle.open("rb") as given:
            code, out, err = ssh(remote_slot.ssh(rule, where, remote_slot.locked(rule, line), stdin=True), given, SEND_S)
    if code == remote_slot.LOST:
        raise Lost(f"{where} went quiet over ssh while the tree was sent")
    if code == remote_slot.BUSY and rule.host_lock:
        raise Refused(_held(rule))
    if code:
        raise Refused(f"the send of {head[:12]} exited {code}: {' '.join(err.split())[:160]}")
    root, _, rest = out.partition("\n")
    tree, _, text = rest.partition("\n")
    return root.strip(), tree.strip().rstrip("/"), text


def database(root: str, tree: str, text: str) -> dict:
    """Each source the host's compile database lists under the copy's root, by its repo-relative path, with the
    database's folder on the host."""
    try:
        entries = json.loads(text)
    except ValueError as exc:
        raise Refused(f"{tree}/{precheck.DATABASE} there is not JSON ({exc})") from None
    folder, out = f"{root}/{tree}", {}
    for entry in entries if isinstance(entries, list) else []:
        if not isinstance(entry, dict):
            continue
        name = str(entry.get("file", "")).replace("\\", "/")
        if not name.startswith("/"):
            name = posixpath.join(str(entry.get("directory") or folder).replace("\\", "/"), name)
        name = posixpath.normpath(name)
        if name.startswith(root + "/"):
            out[name[len(root) + 1:]] = folder
    return out


def runner(rule, where: str, root: str, run: precheck.Runner, ssh: Ssh) -> precheck.Runner:
    """precheck's runner with clang-tidy run on the host in the copy's root, under its lock; every other command here."""
    def call(argv: List[str], cwd: str, env: Optional[dict]) -> Tuple[int, str]:
        if argv[:1] != [BINARY]:
            return run(argv, cwd, env)
        line = " ".join(["sh", "-c", shlex.quote(RUN), "tidy", *map(shlex.quote, (root, *argv))])
        code, out, err = ssh(remote_slot.ssh(rule, where, remote_slot.locked(rule, line)), None, precheck.TIMEOUT)
        if code == remote_slot.LOST:
            raise Lost(f"{where} went quiet over ssh in mid-run")
        if code == remote_slot.BUSY and rule.host_lock:
            raise Refused(_held(rule))
        return code, out + err
    return call


def on_host(target, repo: str, base: str, head: str, files: List[str], dirs: Tuple[str, ...], covered: List[str],
            run: precheck.Runner, env: dict, ssh: Ssh) -> precheck.Result:
    """clang-tidy's result on one host: a probe within its connect bound, the send, CI's pin checked there, then the
    changed sources (and those reaching a changed header) run one by one; Refused or Lost when it cannot."""
    rule = target.rule
    where = (target.env.get(rule.host_env) or "").strip()
    why = remote_slot.probe(rule, where, lambda argv, out, timeout: ssh(argv, None, timeout)[0])
    if why:
        raise Refused(why)
    root, tree, text = send(rule, where, repo, head, ssh)
    if not tree:
        raise Refused(f"no {precheck.DATABASE} under {rule.src}/build*/ there: configure one in that copy with "
                      "-DCMAKE_EXPORT_COMPILE_COMMANDS=ON")
    found = database(root, tree, text)
    if not found:
        raise Refused(f"{tree}/{precheck.DATABASE} there lists no source under {root}")
    hosted = runner(rule, where, root, run, ssh)
    pin = precheck.tidy_pin(precheck._read(repo, precheck.TIDY_PIN))
    refused, warning = precheck.tidy_admit(BINARY, hosted, repo, pin, env, "fail", shown="the host's PATH")
    if refused is not None:
        raise Refused(refused.detail[0])
    targets, missing, notes = precheck.tidy_targets(repo, files, dirs, found)
    changed = precheck.changed_lines(run, repo, base, head) if warning else None
    return precheck._run_tidy(repo, BINARY, found, targets, missing, warning + notes + precheck.tidy_notes(repo, covered),
                              hosted, changed)


def serve(plc: host_place.Placement, repo: str, base: str, head: str, files: List[str], dirs: Tuple[str, ...],
          covered: List[str], run: precheck.Runner, env: dict, project: str, said: List[str],
          ssh: Optional[Ssh] = None) -> Optional[precheck.Result]:
    """clang-tidy's result on the first host of the placement that takes it, a `host: tidy on <name>` line first; None
    when none does, the hosts passed over added to `said`, so this machine takes it; a fail when two hosts lost it in
    mid-run."""

    def attempt(target) -> host_place.Outcome:
        try:
            return host_place.Outcome((target.name, on_host(target, repo, base, head, files, dirs, covered, run, env,
                                                            ssh or run_ssh)))
        except Lost as exc:
            return host_place.Outcome(why=str(exc), lost=True)
        except Refused as exc:
            return host_place.Outcome(why=str(exc))

    try:
        got = host_place.serve(plc, attempt, said.append, project, repo)
    except host_place.Red as exc:
        return precheck.Result("clang-tidy", "fail", said + [str(exc)])
    if got.why:
        return None
    name, result = got.value
    return result._replace(detail=said + [f"host: tidy on {name}"] + result.detail)
