"""The build tree of a job's fresh worktree made ready before the client starts, by the project's own command run in the build slot (ADR-0143)."""

import contextlib
import hashlib
import json
import os
import re
import shutil
import subprocess
from pathlib import Path
from typing import Callable, ContextManager, Optional

from agent_tools import build_lock, test_lock, turn
from tasks import dispatch_docs, dispatch_state, replace_retry
from tasks.dispatch_config import Config
from tasks.dispatch_env import main_root, process_env, release_of
from tasks.dispatch_job import JobError

TAIL_CHARS = 600
PROOF = "prepare-proof.json"
NOT_RUN = (126, 127)
SHELLS = ("sh", "bash", "zsh", "dash", "ksh", "ash")
PLACES = ("{tree}/", "{main}/")
HELD = re.compile(r"([\d.]+) needed; biggest holder: (.*?)\): free memory")


def present(cfg: Config, tree: Path) -> bool:
    """Whether the tree already holds one of the paths dispatch.prepare names as its build tree, which is then reused."""
    return bool(cfg.prepare) and any((tree / part).exists() for part in cfg.prepare.skip_if)


def argv(cfg: Config, tree: Path, run: Callable = subprocess.run) -> list:
    """The prepare command with {tree} and {main} filled."""
    places = {"{tree}": tree.as_posix(), "{main}": main_root(cfg.repo, run).as_posix()}
    out = []
    for word in cfg.prepare.command:
        for key, value in places.items():
            word = word.replace(key, value)
        out.append(word)
    return out


def _slot(cfg: Config, proj, tree: Path, rec: dict) -> ContextManager:
    """The build slot the prepare runs in; a job of the current release (`release_of`) takes it as a release run, ahead of later work,
    as its client's verify turns do."""
    environ = {k: v for k, v in os.environ.items() if k != test_lock.RELEASE_ENV}
    if release := release_of(cfg, rec):
        environ[test_lock.RELEASE_ENV] = release
    lock = turn.project_build_lock(proj, str(tree), branch=rec["branch"], environ=environ) if proj else None
    return contextlib.nullcontext() if lock is None else lock.held(False, f"dispatch prepare {rec['item']}", build_lock.say_stderr)


class Stale(JobError):
    """The command's {tree}/ file is missing from a branch's tree that the trunk holds: the job's fault, never the block's."""


class Failed(JobError):
    """The command ran and failed, ran over its time or could not start, with the trunk's head at the failure (None when git cannot read it)."""

    def __init__(self, message: str, trunk: Optional[str] = None):
        super().__init__(message)
        self.trunk = trunk


class Memory(JobError):
    """The build slot's memory wait ran out before the command started: the machine's fault, never the job's or the block's. It carries the
    GB the build needs (None when unread) and the biggest holder the wait named."""

    def __init__(self, message: str, need: Optional[float] = None, holder: str = ""):
        super().__init__(message)
        self.need = need
        self.holder = holder


def trunk_head(cfg: Config, where: Path, run: Callable = subprocess.run) -> Optional[str]:
    """The sha of origin/<trunk> as the checkout at where knows it, None when git cannot read it."""
    out = run(["git", "-C", str(where), "rev-parse", "--verify", "--quiet", f"origin/{cfg.trunk}"],
              capture_output=True, text=True, encoding="utf-8", errors="replace", check=False)
    sha = (out.stdout or "").strip()
    return sha if out.returncode == 0 and sha else None


def failed_fields(exc: Exception) -> dict:
    """The record fields of a job blocked on its prepare: for a failed command the mark and the trunk's head it failed at; for a memory
    wait that ran out the mark, the GB needed and the holder; none for any other error."""
    if isinstance(exc, Failed):
        return {"prepare_failed": True, "prepare_trunk": exc.trunk}
    if isinstance(exc, Memory):
        return {"prepare_memory": True, "memory_need": exc.need, "memory_holder": exc.holder}
    return {}


def stale(cfg: Config, rec: dict, tree: Path, run: Callable = subprocess.run) -> Optional[str]:
    """For a job on an existing branch (a resumed round or a fix), the line saying that a {tree}/ file of the prepare command
    (its program, or a shell's script) is missing from the tree because the branch's base predates it, with the way out; None
    when every one is there, the job's tree came from the trunk's head, or the trunk lacks it too (`problem` finds that: the block's fault)."""
    if rec.get("retry") not in ("reuse", "resume") and rec["kind"] != "fix":
        return None
    command = list(cfg.prepare.command)
    gone = next((w for i in files(command) if (w := command[i]).startswith("{tree}/") and not (tree / w.split("/", 1)[1]).is_file()), None)
    if gone is None or problem(cfg, run):
        return None
    ref = f"origin/{cfg.trunk}"
    out = run(["git", "-C", str(tree), "merge-base", "HEAD", ref], capture_output=True, text=True, encoding="utf-8", errors="replace", check=False)
    base = (out.stdout or "").strip()[:9] if out.returncode == 0 and (out.stdout or "").strip() else "unknown"
    return (f"prepare-stale: {gone.split('/', 1)[1]} is not in the tree, branch {rec['branch']} is based on {base}, before {ref} had it; "
            f"fix: merge {ref} into the branch in {tree}, then resume, or drop and requeue")


def prepare(cfg: Config, proj, rec: dict, tree: Path, run: Callable = subprocess.run) -> Optional[str]:
    """Runs dispatch.prepare in the worktree, inside the project's build slot, unless the tree already holds a named build path;
    the line to say, or None when nothing is configured, the tree is reused or the job is a docs job or a report line (it builds nothing). A command that fails, times out or cannot start
    is a JobError carrying the end of its output, so no client starts on an unbuilt tree; a memory wait that runs out is Memory; a job's branch that lacks the command's own
    file is Stale, found before the command runs, so it never holds the fill. Under dispatch.run_in it never runs: the client
    builds in its clone, not this tree, and on a fix or resumed round the tree holds the job's commits, whose command
    would run as the owner on the host (ADR-0184)."""
    if cfg.prepare is None or getattr(cfg, "run_in", None) or present(cfg, tree) or dispatch_docs.active(cfg, rec) or rec.get("report"):
        return None
    said = stale(cfg, rec, tree, run)
    if said:
        raise Stale(said)
    try:
        return execute(cfg, proj, rec, tree, run)
    except Failed as exc:
        exc.trunk = trunk_head(cfg, tree, run)
        raise
    except build_lock.LowMemory as exc:
        held = HELD.search(str(exc))
        need, holder = (float(held.group(1)), held.group(2)) if held else (None, "")
        raise Memory(f"dispatch.prepare waited for memory in the build slot and gave up: {exc}", need, holder) from None


def execute(cfg: Config, proj, rec: dict, tree: Path, run: Callable) -> str:
    words = argv(cfg, tree, run)
    with _slot(cfg, proj, tree, rec) as slot:
        try:
            done = run(words, cwd=str(tree), capture_output=True, text=True, encoding="utf-8", errors="replace",
                       timeout=cfg.prepare.timeout_min * 60, env={**process_env(cfg), **getattr(slot, "env_extra", {})})
        except subprocess.TimeoutExpired:
            raise Failed(f"dispatch.prepare ({words[0]}) ran over {cfg.prepare.timeout_min} min in {tree}: raise timeout_min or fix the command") from None
        except (OSError, subprocess.SubprocessError) as exc:
            raise Failed(f"dispatch.prepare could not start {words[0]}: {exc}") from None
    if done.returncode != 0:
        tail = " ".join(((done.stdout or "") + (done.stderr or "")).split())[-TAIL_CHARS:]
        error = f"dispatch.prepare ({words[0]}) exited {done.returncode} in {tree}: {tail}"
        if done.returncode in NOT_RUN:
            _record(cfg, False, error, "run")
        raise Failed(error)
    if barred(cfg):
        _record(cfg, True, "", "run")
    return f"prepared the build tree in {tree}"


def fingerprint(cfg: Config) -> str:
    """A short hash of the dispatch.prepare block: a change to it clears a recorded failure."""
    return hashlib.sha256(json.dumps(list(cfg.prepare), sort_keys=True).encode("utf-8")).hexdigest()[:16]


def proof_path(cfg: Config) -> Path:
    return cfg.state_dir / PROOF


def _proof(cfg: Config) -> dict:
    try:
        proof = json.loads(proof_path(cfg).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return proof if isinstance(proof, dict) else {}


def _hold(cfg: Config, error: str, source: str) -> str:
    if source == "run":
        return (f"a job's dispatch.prepare could not run its command: {error}; change the dispatch.prepare block "
                f"to clear this, or delete {proof_path(cfg)} to retry the same block")
    return f"dispatch.prepare fails its check against origin/{cfg.trunk}: {error}; the next fill checks again"


def barred(cfg: Config) -> Optional[str]:
    """Why fills start nothing: the recorded check of this dispatch.prepare block failed, or a job's prepare exited 126 or 127 with it;
    None when it passed, is not yet checked or nothing is configured."""
    if cfg.prepare is None:
        return None
    proof = _proof(cfg)
    if proof.get("fingerprint") != fingerprint(cfg) or proof.get("ok"):
        return None
    return _hold(cfg, str(proof.get("error") or "no error was recorded"), str(proof.get("source") or "check"))


def _record(cfg: Config, ok: bool, error: str, source: str) -> None:
    target = proof_path(cfg)
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_suffix(f".{os.getpid()}.tmp")
    tmp.write_text(json.dumps({"fingerprint": fingerprint(cfg), "ok": ok, "error": error, "source": source, "at": dispatch_state.stamp()},
                              indent=1, sort_keys=True), encoding="utf-8")
    replace_retry.replace(tmp, target)


def _git(cfg: Config, run: Callable, *args: str):
    return run(["git", "-C", str(cfg.repo), *args], capture_output=True, text=True, encoding="utf-8", errors="replace")


def _tracked(cfg: Config, run: Callable, word: str, need_exec: bool) -> Optional[str]:
    """What is wrong with a word that names a file of the tree or the main checkout (`{tree}/x`, `{main}/x`) when the trunk's remote head does not hold it; None when it does."""
    path = word.split("/", 1)[1]
    ref = f"origin/{cfg.trunk}"
    if _git(cfg, run, "cat-file", "-e", f"{ref}:{path}").returncode != 0:
        return f"{word} is not a file at {ref}"
    if need_exec:
        listed = (_git(cfg, run, "ls-tree", ref, "--", path).stdout or "").split()
        if not listed or listed[0] != "100755":
            return f"{word} is not executable at {ref} (git mode {listed[0] if listed else 'unknown'}; run git update-index --chmod=+x)"
    return None


def _is_shell(program: str) -> bool:
    name = program.replace("\\", "/").rsplit("/", 1)[-1].lower()
    return name.removesuffix(".exe") in SHELLS


def files(command: list) -> dict:
    """The words of the command read as files of the trunk, by index, each with whether it needs the exec bit: the program does, and so does
    nothing else; a shell's script (its first word that is no option) is read by the shell, so it needs to exist and no more. Every other word
    (a -D flag, `{tree}/build` the tree's own output) is no file the trunk must hold."""
    files = {0: True}
    if _is_shell(command[0]):
        script = next((i for i, word in enumerate(command[1:], 1) if not word.startswith("-")), None)
        if script is not None:
            files[script] = False
    return files


def problem(cfg: Config, run: Callable = subprocess.run) -> Optional[str]:
    """What is wrong with the dispatch.prepare command, found in seconds without running it: its program is no file, or the program or
    a shell's script, when it names {tree}/ or {main}/, is no file at the trunk's remote head, or the program is there without the exec bit."""
    command = list(cfg.prepare.command)
    program = command[0]
    if not program.startswith(PLACES) and not (shutil.which(program) or Path(program).is_file()):
        return f"the program {program} is not an existing file (give its full path)"
    for index, need_exec in files(command).items():
        if command[index].startswith(PLACES):
            wrong = _tracked(cfg, run, command[index], need_exec)
            if wrong:
                return wrong
    return None


def check(cfg: Config, run: Callable = subprocess.run) -> Optional[str]:
    """The hold text when fills must start nothing for dispatch.prepare, else None: a job's prepare exited 126 or 127 with this block (held until
    the block changes or the proof file is deleted), or `problem` finds the command cannot work. The outcome is kept against the block's
    fingerprint, so `status` says it; the check runs at every fill, so a fix on the trunk clears it."""
    if cfg.prepare is None:
        return None
    proof = _proof(cfg)
    if proof.get("fingerprint") == fingerprint(cfg) and not proof.get("ok") and proof.get("source") == "run":
        return barred(cfg)
    found = problem(cfg, run)
    if found:
        if (proof.get("fingerprint"), proof.get("error")) != (fingerprint(cfg), found):
            _record(cfg, False, found, "check")
        return _hold(cfg, found, "check")
    if proof.get("fingerprint") != fingerprint(cfg) or not proof.get("ok"):
        _record(cfg, True, "", "check")
    return None
