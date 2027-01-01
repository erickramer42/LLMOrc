"""Runs one allowlisted command at a commit in a throwaway worktree, with no shell, no network where the OS allows, no GPU and a timeout (ADR-0105); a result, never a raise."""

import contextlib
import functools
import os
import re
import shlex
import shutil
import signal
import subprocess
import tempfile
import time
import uuid
from pathlib import Path, PurePosixPath
from typing import Callable, ContextManager, Dict, Iterator, List, Optional, Tuple

from agent_tools import build_lock, turn
from llmorch import gpu_guard, gpu_run
from tasks import repro_ctest
from tasks.projects import Project, ProjectError, ReproRule

FAILS, PASSES, ERROR, TIMEOUT, REFUSED = "fails", "passes", "error", "timeout", "refused"
STATUSES = (FAILS, PASSES, ERROR, TIMEOUT, REFUSED)
WORKTREE = "board-repro-{head}-{token}"
LOG_TAIL_CHARS = 4_000
READ_BACK_CHARS = 4_000
KILL_WAIT_S = 10
SHELL_SYNTAX = re.compile(r"[&|<>^;`$\r\n\x00]")
SECRET_NAME = re.compile(r"TOKEN|SECRET|PASSW|CREDENTIAL|AUTH|API_?KEY|PRIVATE_?KEY|^LLMORCH", re.IGNORECASE)
LOOPBACK = "localhost,127.0.0.1,::1"
NO_NETWORK = {"HTTP_PROXY": "http://127.0.0.1:9", "HTTPS_PROXY": "http://127.0.0.1:9",
              "ALL_PROXY": "http://127.0.0.1:9", "http_proxy": "http://127.0.0.1:9",
              "https_proxy": "http://127.0.0.1:9", "all_proxy": "http://127.0.0.1:9",
              "NO_PROXY": LOOPBACK, "no_proxy": LOOPBACK, "PIP_NO_INDEX": "1", "NPM_CONFIG_OFFLINE": "true",
              "CARGO_NET_OFFLINE": "true", "HF_HUB_OFFLINE": "1", "GIT_TERMINAL_PROMPT": "0"}
CPU_ONLY = {"CUDA_VISIBLE_DEVICES": "-1", "HIP_VISIBLE_DEVICES": "-1",
            "NVIDIA_VISIBLE_DEVICES": "void", "OLLAMA_HOST": "http://127.0.0.1:9"}
DROPPED = ("PYTHONPATH", "PYTHONHOME")
NET_GUARD = Path(__file__).resolve().parent / "net_guard"
NET_GUARD_ALLOW = "NET_GUARD_ALLOW"


def refusal(rule: ReproRule, command: str, cwd: str = "") -> Tuple[Optional[List[str]], Optional[str]]:
    """(the command's tokens, None) when the rule allows it, else (None, why)."""
    if not isinstance(command, str) or SHELL_SYNTAX.search(command):
        return None, "the command has shell syntax or is not one line"
    try:
        argv = shlex.split(command)
    except ValueError as exc:
        return None, f"the command does not parse: {exc}"
    if not argv or not rule.allows(argv):
        return None, "the command is not on the project's repro allowlist"
    path = PurePosixPath(cwd or ".")
    if (not isinstance(cwd, str) or "\\" in cwd or ":" in cwd or path.is_absolute()
            or ".." in path.parts):
        return None, "cwd must be a folder inside the repository"
    return argv, None


@functools.lru_cache(maxsize=1)
def _unshare() -> Optional[str]:
    """The unshare program when this host can run a command with no network namespace."""
    found = shutil.which("unshare") if os.name == "posix" else None
    if not found:
        return None
    try:
        ok = subprocess.run([found, "-rn", "true"], capture_output=True, timeout=10).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return None
    return found if ok else None


def environment(allow: str = "") -> dict:
    """The command's environment: the host's, without secrets, this program's own
    settings or the host's Python path, with the network and the GPU turned off, and
    the socket guard on the Python path, letting Python reach loopback and allow's hosts."""
    env = {k: v for k, v in os.environ.items() if not SECRET_NAME.search(k) and k not in DROPPED}
    return {**env, **NO_NETWORK, **CPU_ONLY, "PYTHONDONTWRITEBYTECODE": "1",
            "PYTHONPATH": str(NET_GUARD), NET_GUARD_ALLOW: allow}


def _machine_build(proj: Project, build: bool) -> ContextManager:
    """The machine-wide build slot of the project's lanes.json around a build, a no-op without one."""
    lock = turn.project_build_lock(proj, str(proj.root), branch="") if build else None
    return contextlib.nullcontext() if lock is None else lock.held(False, "repro build", build_lock.say_stderr)


def _guarded() -> ContextManager:
    return gpu_run.live_run(patient=False, quiet_exit=False)


def kill(proc: subprocess.Popen) -> None:
    if os.name == "nt":
        subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)], capture_output=True)
    else:
        with contextlib.suppress(OSError):
            os.killpg(proc.pid, signal.SIGKILL)
    with contextlib.suppress(subprocess.SubprocessError):
        proc.wait(KILL_WAIT_S)


def _tail(log) -> str:
    log.seek(0, os.SEEK_END)
    size = log.tell()
    log.seek(max(0, size - LOG_TAIL_CHARS * 4))
    return log.read().decode("utf-8", "replace")[-LOG_TAIL_CHARS:]


def host_argv(rule: ReproRule, proj: Project, argv: List[str]) -> List[str]:
    """The argv this host runs for an allowed command: the rule's added arguments for a command that
    starts with their prefix, then the rule's path for the program in place of its name."""
    added = [a.replace("{root}", proj.root.resolve().as_posix()) for prefix, add in rule.args
             if argv[:len(prefix)] == list(prefix) for a in add]
    return [dict(rule.programs).get(argv[0], argv[0]), *argv[1:], *added]


def _execute(argv: List[str], tree: Path, cwd: str, timeout_s: int) -> dict:
    """The command's status, exit and log tail, run in tree/cwd."""
    where = (tree / cwd).resolve()
    if tree.resolve() not in (where, *where.parents) or not where.is_dir():
        return {"status": ERROR, "exit": None, "log_tail": "", "reason": f"no folder {cwd!r} in the tree"}
    env = environment()
    prefix = [_unshare(), "-rn", "--"] if _unshare() else []
    if "/" in argv[0] and not os.path.isabs(argv[0]):
        argv = [str((where / argv[0]).resolve()), *argv[1:]]
    elif "/" not in argv[0] and (found := shutil.which(argv[0], path=env.get("PATH"))):
        argv = [found, *argv[1:]]
    flags = {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW} \
        if os.name == "nt" else {"start_new_session": True}
    with tempfile.TemporaryFile() as log:
        try:
            proc = subprocess.Popen([*prefix, *argv], cwd=str(where), env=env, stdin=subprocess.DEVNULL,
                                    stdout=log, stderr=subprocess.STDOUT, **flags)
        except (OSError, ValueError) as exc:
            return {"status": ERROR, "exit": None, "log_tail": "", "reason": f"cannot start: {exc}"}
        try:
            code = proc.wait(timeout_s)
        except subprocess.TimeoutExpired:
            kill(proc)
            return {"status": TIMEOUT, "exit": None, "log_tail": _tail(log),
                    "reason": f"over {timeout_s} seconds"}
        return {"status": PASSES if code == 0 else FAILS, "exit": code, "log_tail": _tail(log)}


def _throwaway(proj: Project, sha: str) -> Path:
    return proj.add_worktree(sha, WORKTREE.format(head=sha[:12], token=uuid.uuid4().hex[:8]))


def _discard(proj: Project, tree: Path) -> None:
    with contextlib.suppress(ProjectError):
        proj.git("worktree", "remove", "--force", str(tree))


@contextlib.contextmanager
def worktree(proj: Project, head: str) -> Iterator[Tuple[str, Path]]:
    """(the head's full sha, a worktree made at it), removed on exit with whatever was written in it."""
    sha = proj.resolve(head)
    tree = _throwaway(proj, sha)
    try:
        yield sha, tree
    finally:
        _discard(proj, tree)


def place(tree: Path, files: Dict[str, str], fresh: bool = False) -> None:
    """Writes each file at its path inside the tree; a path outside it is a ProjectError. With fresh, so is a path the tree
    already has, or whose folder resolves outside the tree, so a written file never replaces the head's own code."""
    for rel, text in files.items():
        path = PurePosixPath(rel)
        if not rel or "\\" in rel or ":" in rel or path.is_absolute() or ".." in path.parts:
            raise ProjectError(f"no file {rel!r} inside the tree")
        target = tree.joinpath(*path.parts)
        if fresh and os.path.lexists(target):
            raise ProjectError(f"{rel} is in the tree at the head: only a new file is written")
        if fresh and tree.resolve() not in (target.parent.resolve(), *target.parent.resolve().parents):
            raise ProjectError(f"{rel} resolves outside the tree")
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8", newline="\n")


def read_back(tree: Path, names: Tuple[str, ...]) -> Dict[str, Optional[str]]:
    """Each named file's text (cut at READ_BACK_CHARS), or None when it is not a regular file inside the tree."""
    out: Dict[str, Optional[str]] = {}
    root = tree.resolve()
    for rel in names:
        path = (tree / rel).resolve()
        ok = root in path.parents and path.is_file()
        out[rel] = path.read_text(encoding="utf-8", errors="replace")[:READ_BACK_CHARS] if ok else None
    return out


def run(proj: Project, rule: ReproRule, head: str, command: str, cwd: str = "", *,
        timeout_s: Optional[int] = None, guarded: Optional[Callable[[], ContextManager]] = None,
        clock: Callable[[], float] = time.monotonic, files: Optional[Dict[str, str]] = None,
        read: Tuple[str, ...] = (), fresh: bool = False) -> dict:
    """{status, exit, log_tail, wall_s, network, build, head, read?, reason?, retry?}: the
    command run at head in a worktree made for it and removed after. refused:
    not allowed by the rule, or a build command with the GPU not quiet (retry
    true); error: the runner could not run it; timeout: killed at timeout_s; fails:
    it exited nonzero; passes: it exited 0. files are written into the worktree
    first, each at its path, with fresh only as new files (place); read names files (paths
    inside the tree) whose text is taken from the tree after the command, as read[name], None
    for one that is not there. Never raises."""
    started = clock()
    out = {"status": ERROR, "exit": None, "log_tail": "", "head": head, "build": False,
           "network": "netns" if _unshare() else "env"}
    try:
        argv, why = refusal(rule, command, cwd)
        if argv is None:
            out.update(status=REFUSED, reason=why)
        else:
            out["build"] = rule.builds(argv)
            out.update(_in_tree(proj, head, host_argv(rule, proj, argv), cwd, timeout_s or rule.timeout_s,
                                guarded or _guarded, out["build"], files or {}, read, fresh))
    except Exception as exc:  # noqa: BLE001
        out.update(status=ERROR, reason=f"{type(exc).__name__}: {exc}"[:300])
    return {**out, "wall_s": round(clock() - started, 3)}


def _in_tree(proj: Project, head: str, argv: List[str], cwd: str, timeout_s: int,
             guarded: Callable[[], ContextManager], build: bool, files: Dict[str, str],
             read: Tuple[str, ...] = (), fresh: bool = False) -> dict:
    try:
        with _machine_build(proj, build), guarded() if build else contextlib.nullcontext(), \
                worktree(proj, head) as (sha, tree):
            place(tree, files, fresh)
            out = {"head": sha, **_execute(argv, tree, cwd, timeout_s)}
            return {**out, "read": read_back(tree, read)} if read else out
    except gpu_guard.NotQuiet as exc:
        return {"status": REFUSED, "reason": f"GPU not quiet: {exc}", "retry": True}
    except ProjectError as exc:
        return {"status": ERROR, "reason": str(exc)[:300]}


def _case_status(step: dict, case: str) -> dict:
    """A ctest step read by the named case's own result, whatever the exit code: a sibling's failure leaves
    it passing; a timeout is a timeout; a case missing from the output, not run or unknown is an error."""
    result, word = repro_ctest.case_result(step["log_tail"], case)
    status = {repro_ctest.PASSED: PASSES, repro_ctest.FAILED: FAILS, repro_ctest.TIMEOUT: TIMEOUT}.get(result, ERROR)
    if status == step["status"]:
        return step
    reason = f"{case}: {word}" if word else f"{case} is not in ctest's output"
    return {**step, "status": status, "reason": f"{reason}, exit {step['exit']}"[:300]}


def run_steps(proj: Project, rule: ReproRule, head: str, commands: List[str], cwd: str = "", *,
              case: Optional[str] = None, timeout_s: Optional[int] = None,
              guarded: Optional[Callable[[], ContextManager]] = None,
              clock: Callable[[], float] = time.monotonic, files: Optional[Dict[str, str]] = None) -> dict:
    """{status, steps, wall_s, network, head, reason?}: the commands one after the other in one worktree
    made for them (so a build is there for the test), stopping at the first that does not pass; status is
    that step's, else passes. Every command is checked against the rule before the worktree is made, and a
    refusal of any is a refusal of all. With case, a step that runs ctest reads its status from that case's
    result alone. Never raises."""
    started = clock()
    out = {"status": ERROR, "steps": [], "head": head, "network": "netns" if _unshare() else "env"}
    try:
        parsed = [refusal(rule, c, cwd) for c in commands]
        bad = [why for argv, why in parsed if argv is None]
        if bad or not commands:
            out.update(status=REFUSED, reason=bad[0] if bad else "no command")
        else:
            argvs = [argv for argv, _ in parsed]
            build = any(rule.builds(a) for a in argvs)
            with _machine_build(proj, build), (guarded or _guarded)() if build else contextlib.nullcontext(), \
                    worktree(proj, head) as (sha, tree):
                out["head"] = sha
                place(tree, files or {})
                for command, argv in zip(commands, argvs):
                    t = clock()
                    step = _execute(host_argv(rule, proj, argv), tree, cwd, timeout_s or rule.timeout_s)
                    if case and "ctest" in argv and step["status"] in (PASSES, FAILS):
                        step = _case_status(step, case)
                    out["steps"].append({"command": command, **step, "wall_s": round(clock() - t, 3)})
                    out["status"] = step["status"]
                    if step["status"] != PASSES:
                        break
    except gpu_guard.NotQuiet as exc:
        out.update(status=REFUSED, reason=f"GPU not quiet: {exc}", retry=True)
    except Exception as exc:  # noqa: BLE001
        out.update(status=ERROR, reason=f"{type(exc).__name__}: {exc}"[:300])
    return {**out, "wall_s": round(clock() - started, 3)}
