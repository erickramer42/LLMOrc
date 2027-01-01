"""A plain git project's own test command (projects.json `test`) run at one commit, in a fresh no-network container or behind a server hook, and its change record result bound to that commit, tree, command and image (plain-git design item 3)."""

import hashlib
import json
import secrets
import shlex
import subprocess
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, List, Optional, Tuple

from tasks import change_record, dispatch_iso, hook_probe, profile_pin, repro_runner
from tasks.projects import Project, ProjectError, TestRule, load_project, projects_path

PASSES, FAILS, ERROR = "passes", "fails", "error"
GREEN, RED, PENDING = "green", "red", "pending"
DOCKER, HOST = "docker", "host"
CLONE_S = 600
INSPECT_S = 60
LOG_TAIL = 4_000
POLL_S = 15.0
CI_REF = "refs/llmorc-ci/"
CLONE_FAILED = 97
TIMED_OUT = 124
# trap: the command's output goes to a log file and the marks carry a nonce read from stdin, so no line it prints passes for one
# trap: the command runs under timeout(1) at $2, never written here; 124 is over it, and no timeout program is 127, a fail
SCRIPT = r"""set -u
IFS= read -r n || exit 97
d=$(mktemp -d) || exit 97
cat > "$d/ci.bundle" || exit 97
ref=$1
t=$2
shift 2
{ git init -q "$d/w" && cd "$d/w" && git fetch -q "$d/ci.bundle" "$ref" && git -c advice.detachedHead=false checkout -q --detach FETCH_HEAD; } >/dev/null 2>&1 || { echo "$n clone-failed"; exit 97; }
echo "$n before $(git rev-parse HEAD) $(git rev-parse 'HEAD^{tree}')"
timeout -k 10 "$t" "$@" >"$d/log" 2>&1 </dev/null
c=$?
echo "$n after $(git rev-parse HEAD) $(git rev-parse 'HEAD^{tree}')"
echo "$n exit $c"
tail -c 4000 "$d/log"
exit 0
"""


class LocalCiError(RuntimeError):
    """Local CI refused or could not start; nothing was written, and no result reads as green."""


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def command_sha(test: TestRule) -> str:
    """The hash a result carries of the command that ran: its argv and its timeout, so a changed command voids it."""
    text = json.dumps({"argv": list(test.argv), "timeout_s": test.timeout_s}, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def image_of(test: TestRule, run_in: Optional[dispatch_iso.RunIn]) -> str:
    """The image the command runs in: the test block's, else run_in's docker image; empty outside docker."""
    if run_in is None or run_in.mode != DOCKER:
        return ""
    return test.image or run_in.image or ""


def _test(proj: Project) -> TestRule:
    if proj.host.kind != "git":
        raise LocalCiError(f"project {proj.name} is a {proj.host.kind} project; its CI is its host's")
    if proj.test is None:
        raise LocalCiError(f"project {proj.name} names no test command (projects.json test block), so nothing runs and no "
                           "result is green")
    return proj.test


def check_mode(proj: Project, run_in: Optional[dispatch_iso.RunIn], records: Optional[Path]) -> str:
    """docker or host, the way the command runs; LocalCiError for a distro (no network is not proven there) and for no run_in
    without a server hook that a passing probe record of the remote shows (hook_probe)."""
    if run_in is not None:
        if run_in.mode != DOCKER:
            raise LocalCiError(f"project {proj.name} runs jobs in a {run_in.mode}, where no network is not proven, so it "
                               "runs no local CI")
        return DOCKER
    if proj.host.server_guard != "hook":
        raise LocalCiError(f"project {proj.name} has no dispatch.run_in and server_guard {proj.host.server_guard!r}; local "
                           "CI runs on the host only behind a server hook")
    try:
        hook_probe.require(records, proj.host.remote, proj.name)
    except hook_probe.ProbeError as exc:
        raise LocalCiError(f"project {proj.name} has no dispatch.run_in and {exc}") from None
    return HOST


def _git(root: Path, run: Callable, *args: str, timeout: int = change_record.GIT_S) -> subprocess.CompletedProcess:
    return run(["git", "-C", str(root), *args], capture_output=True, check=False, timeout=timeout)


def _text(value) -> str:
    return value.decode("utf-8", "replace") if isinstance(value, bytes) else value or ""


def docker_argv(run_in: dispatch_iso.RunIn, image: str, name: str, ref: str, timeout_s: int,
                argv: Tuple[str, ...]) -> List[str]:
    """`docker run` of the fresh clone and the command: no network, no mount, no variable passed, the image's non-root user
    with no capabilities, the bundle on stdin, the command under timeout(1) at timeout_s."""
    return [*dispatch_iso._host(run_in), "docker", "run", "--rm", "-i", "--name", name, "--network", "none",
            "--user", f"{run_in.uid}:{run_in.uid}", "--cap-drop", "ALL", "--security-opt", "no-new-privileges",
            "--entrypoint", "sh", image, "-c", SCRIPT, "llmorc-ci", ref, str(int(timeout_s)), *argv]


def _bundle(root: Path, head: str, run: Callable) -> Tuple[str, bytes]:
    """A bundle of the host repository at head under a ref made for it and removed after."""
    ref = CI_REF + uuid.uuid4().hex
    made = _git(root, run, "update-ref", ref, head)
    if made.returncode != 0:
        raise LocalCiError(f"the project root {root} cannot name {head} for the bundle: {_text(made.stderr).strip()[:200]}")
    try:
        out = _git(root, run, "bundle", "create", "-", ref, timeout=CLONE_S)
    finally:
        _git(root, run, "update-ref", "-d", ref)
    data = out.stdout if isinstance(out.stdout, bytes) else _text(out.stdout).encode("utf-8")
    if out.returncode != 0 or not data:
        raise LocalCiError(f"the project root {root} could not bundle {head}: {_text(out.stderr).strip()[:200]}")
    return ref, data


def _image_id(run_in: dispatch_iso.RunIn, image: str, env: dict, run: Callable) -> str:
    try:
        out = run([*dispatch_iso._host(run_in), "docker", "image", "inspect", "--format", "{{.Id}}", image],
                  capture_output=True, text=True, check=False, env=env, timeout=INSPECT_S)
    except (OSError, subprocess.TimeoutExpired):
        return ""
    return (out.stdout or "").strip() if out.returncode == 0 else ""


def read_marks(stdout: str, nonce: str) -> Tuple[dict, str]:
    """The nonce's lines (before, after, exit) and the log tail after them."""
    marks, rest = {}, []
    for line in stdout.splitlines():
        words = line.split()
        if len(words) >= 2 and words[0] == nonce and words[1] not in marks and "exit" not in marks:
            marks[words[1]] = words[2:]
        else:
            rest.append(line)
    return marks, "\n".join(rest)[-LOG_TAIL:]


def bound(head: str, tree: str, before: List[str], after: List[str]) -> str:
    """Why the run is not bound to head and tree, or empty when HEAD and its tree were both, before and after the command."""
    for when, got in (("before", before), ("after", after)):
        if len(got) != 2:
            return f"the clone's HEAD could not be read {when} the command"
        if got[0] != head:
            return f"the clone's HEAD was {got[0]} {when} the command, not {head}"
        if got[1] != tree:
            return f"the clone's tree was {got[1]} {when} the command, not {tree}"
    return ""


def _docker(cfg, root: Path, test: TestRule, head: str, tree: str, run: Callable) -> dict:
    run_in = cfg.run_in
    image = image_of(test, run_in)
    env = dispatch_iso.environ(run_in, {})
    ref, data = _bundle(root, head, run)
    nonce = secrets.token_hex(16)
    name = f"llmorc-ci-{cfg.project}-{head[:12]}-{nonce[:6]}"
    argv = docker_argv(run_in, image, name, ref, test.timeout_s, test.argv)
    out = {"image": image, "image_id": _image_id(run_in, image, env, run)}
    try:
        done = run(argv, input=nonce.encode("ascii") + b"\n" + data, capture_output=True, check=False, env=env,
                   timeout=test.timeout_s + CLONE_S)
    except subprocess.TimeoutExpired:
        try:
            run([*dispatch_iso._host(run_in), "docker", "kill", name], capture_output=True, check=False, env=env,
                timeout=dispatch_iso.STOP_S)
        except (OSError, subprocess.TimeoutExpired):
            pass
        return {**out, "status": ERROR, "exit": None, "log_tail": "",
                "reason": f"the container ran over {test.timeout_s + CLONE_S} seconds (the command's {test.timeout_s} and "
                          f"the clone's {CLONE_S}); killed"}
    except OSError as exc:
        return {**out, "status": ERROR, "exit": None, "log_tail": "", "reason": f"docker cannot start: {exc}"}
    marks, tail = read_marks(_text(done.stdout), nonce)
    if "clone-failed" in marks or done.returncode != 0:
        why = "the fresh clone could not take the bundle" if "clone-failed" in marks else f"the container exited {done.returncode}"
        return {**out, "status": ERROR, "exit": None, "log_tail": (tail or _text(done.stderr))[-LOG_TAIL:], "reason": why}
    got = _judged(head, tree, marks.get("before", []), marks.get("after", []), marks.get("exit"), tail)
    if got.get("exit") == TIMED_OUT:
        got = {**got, "status": ERROR, "reason": f"over {test.timeout_s} seconds"}
    return {**out, **got}


def _judged(head: str, tree: str, before: List[str], after: List[str], code: Optional[List[str]], tail: str) -> dict:
    why = bound(head, tree, before, after)
    if why:
        return {"status": ERROR, "exit": None, "log_tail": tail, "reason": why}
    if not code or len(code) != 1 or not code[0].isdigit():
        return {"status": ERROR, "exit": None, "log_tail": tail, "reason": "the command's exit could not be read"}
    exit_code = int(code[0])
    return {"status": PASSES if exit_code == 0 else FAILS, "exit": exit_code, "log_tail": tail}


def _rev(tree: Path, run: Callable) -> List[str]:
    out = _git(tree, run, "rev-parse", "HEAD", "HEAD^{tree}")
    lines = _text(out.stdout).split() if out.returncode == 0 else []
    return lines if len(lines) == 2 else []


def _host_run(proj: Project, test: TestRule, head: str, tree: str, run: Callable, execute: Callable) -> dict:
    """The command through repro_runner: a throwaway worktree at head, no secret variables, the network guard, the timeout."""
    try:
        with repro_runner.worktree(proj, head) as (_, where):
            before = _rev(where, run)
            got = execute(list(test.argv), where, "", test.timeout_s)
            after = _rev(where, run)
    except ProjectError as exc:
        return {"image": "", "status": ERROR, "exit": None, "log_tail": "", "reason": str(exc)[:300]}
    out = {"image": "", "network": "netns" if repro_runner._unshare() else "env"}
    tail = str(got.get("log_tail") or "")[-LOG_TAIL:]
    if got.get("status") not in (repro_runner.PASSES, repro_runner.FAILS):
        return {**out, "status": ERROR, "exit": None, "log_tail": tail,
                "reason": str(got.get("reason") or got.get("status"))[:300]}
    return {**out, **_judged(head, tree, before, after, [str(got.get("exit"))], tail)}


def _records_at(records: Path, project: str, head: str) -> List[dict]:
    found = []
    for number in change_record.numbers(records, project):
        rec = change_record.read(records, project, number)
        if rec["head"] == head and rec["state"] in change_record.LIVE:
            found.append(rec)
    return found


def run(cfg, head: str, *, run: Callable = subprocess.run, execute: Callable = repro_runner._execute,
        clock: Callable[[], float] = time.monotonic) -> dict:
    """Runs the project's own test command at head and keeps the result in each live change record at that head, bound to
    {head, tree, command_sha, image}; the result. LocalCiError, with nothing written, when the project names no test command,
    is not a plain git project, runs jobs in a distro, has no run_in and no server hook, or has no change record at head."""
    change_record.full_sha(head, "local CI's head")
    if cfg.records is None:
        raise LocalCiError("no records folder is set for the change records")
    try:
        proj = load_project(cfg.project, cfg.projects_file)
    except (ProjectError, OSError, ValueError) as exc:
        raise LocalCiError(f"project {cfg.project} cannot be read: {exc}") from None
    test = _test(proj)
    mode = check_mode(proj, cfg.run_in, cfg.records)
    try:
        recs = _records_at(cfg.records, proj.name, head)
    except change_record.RecordError as exc:
        raise LocalCiError(str(exc)) from None
    if not recs:
        raise LocalCiError(f"no open change record of {proj.name} is at {head}, so no result is kept")
    tree = change_record.tree_of(proj.root, head, run)
    if not tree:
        raise LocalCiError(f"the project root {proj.root} does not hold {head}: fetch it")
    started = clock()
    if mode == DOCKER:
        got = _docker(cfg, proj.root, test, head, tree, run)
    else:
        got = _host_run(proj, test, head, tree, run, execute)
    result = {**got, "head": head, "tree": tree, "command_sha": command_sha(test), "runner": mode,
              "image": image_of(test, cfg.run_in), "wall_s": round(clock() - started, 3), "at": _now()}
    for rec in recs:
        _keep(cfg.records, proj.name, rec["number"], head, for_record(rec, result))
    return result


def for_record(rec: dict, result: dict) -> dict:
    """The result as the record keeps it: an error when the record names another tree for the head than the one that ran."""
    if rec["tree"] != result["tree"]:
        return {**result, "status": ERROR, "exit": None,
                "reason": f"the record's tree is {rec['tree']}, and {result['head']} has tree {result['tree']}"}
    return result


def _keep(records: Path, project: str, number: int, head: str, result: dict) -> None:
    """The result kept as the record's, unless the record moved off head during the run, when it is kept only in its events."""
    def change(rec: dict) -> None:
        if rec["state"] not in change_record.LIVE:
            raise change_record.RecordError(f"change {number} is {rec['state']}; it takes no result")
        if rec["head"] != head:
            change_record._event(rec, "result-stale", change_record.DISPATCH, result=result)
            return
        rec["result"] = dict(result)
        change_record._event(rec, "result", change_record.DISPATCH, result=rec["result"])
    try:
        change_record.update(records, project, number, change)
    except change_record.RecordError as exc:
        raise LocalCiError(str(exc)) from None


def verdict(records: Path, proj: Project, run_in: Optional[dispatch_iso.RunIn], branch: str, sha: str) -> Tuple[str, str]:
    """(green, red or pending, line) of the branch's change record at sha: green only for a passing result at exactly the
    record's head and tree, that equals sha, under today's command and image; a project with no test command is red and never
    green, and a result for any other commit, tree, command or image is pending until it is run again."""
    label = f"{branch}@{sha[:12]}"
    try:
        test = _test(proj)
    except LocalCiError as exc:
        return RED, f"local CI {label}: refused: {exc}"
    try:
        live = [change_record.read(records, proj.name, n) for n in change_record.numbers(records, proj.name)]
    except change_record.RecordError as exc:
        return PENDING, f"local CI {label}: {exc}"
    recs = [r for r in live if r["branch"] == branch and r["state"] in change_record.LIVE]
    if len(recs) != 1:
        return PENDING, f"local CI {label}: {len(recs)} open change records name {branch}, not one"
    rec = recs[0]
    result = rec.get("result")
    why = _stale(rec, result, sha, test, run_in)
    if why:
        return PENDING, f"local CI {label}: {why}"
    if result["status"] == PASSES:
        return GREEN, f"local CI {label}: passes ({shlex.join(test.argv)}, exit 0, {result.get('runner')})"
    return RED, (f"local CI {label}: {result.get('status')} (exit {result.get('exit')}): "
                 f"{result.get('reason') or ' '.join(str(result.get('log_tail') or '').split())[-300:]}")


def _stale(rec: dict, result, sha: str, test: TestRule, run_in: Optional[dispatch_iso.RunIn]) -> str:
    if rec["head"] != sha:
        return f"the change record is at {rec['head']}, not {sha}"
    if not isinstance(result, dict):
        return "no result yet"
    if result.get("head") != sha:
        return f"the result is at {result.get('head')}, not {sha}"
    if result.get("tree") != rec["tree"]:
        return f"the result ran tree {result.get('tree')}, not the record's {rec['tree']}"
    if result.get("command_sha") != command_sha(test):
        return "the result ran another test command than projects.json names now; run it again"
    if result.get("image") != image_of(test, run_in):
        return f"the result ran image {result.get('image')!r}, not {image_of(test, run_in)!r}; run it again"
    if result.get("status") not in change_record.RESULT_STATUSES:
        return f"the result's status {result.get('status')!r} is unknown"
    return ""


def git_project(projects_file: Optional[Path], name: str) -> Optional[Tuple[Project, Optional[dispatch_iso.RunIn]]]:
    """The project and its dispatch.run_in when it is a plain git project; None for any other or one that cannot be read, whose
    CI is then read from its host as before."""
    try:
        proj = load_project(name, projects_file)
    except (ProjectError, OSError, ValueError):
        return None
    if proj.host.kind != "git":
        return None
    path = Path(projects_file or projects_path())
    try:
        entry = json.loads(profile_pin.read_path(path).read_text(encoding="utf-8"))["projects"][name].get("dispatch") or {}
        return proj, dispatch_iso.parse(entry.get("run_in"))
    except (OSError, ValueError, KeyError, AttributeError) as exc:
        raise LocalCiError(f"project {name}: its dispatch.run_in cannot be read: {exc}") from None


def block(records: Path, proj: Project, run_in: Optional[dispatch_iso.RunIn], branch: str, sha: str, timeout_min: float,
          poll_s: float = POLL_S, sleep: Callable[[float], None] = time.sleep,
          clock: Callable[[], float] = time.monotonic) -> Tuple[int, str]:
    """ci-wait --block for a plain git project: (0, line) green, (1, line) red, (2, line) nothing green or red in time."""
    began = clock()
    while True:
        state, line = verdict(records, proj, run_in, branch, sha)
        if state != PENDING:
            return (0 if state == GREEN else 1), line
        if clock() - began >= timeout_min * 60:
            return 2, f"{line}; nothing finished in {timeout_min:g} min"
        sleep(poll_s)
