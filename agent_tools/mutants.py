"""A mutant loop run as one command: apply, build, test, restore, rebuild, one line per mutant; its fail-safe rules are in the agent tools ADR."""

import contextlib
import hashlib
import json
import os
import re
import shlex
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path

from agent_tools import build_log, ctest_log, lane_status, runlog
from agent_tools.logtext import clean_lines, shorten

_PLACEHOLDER = re.compile(r"\{(target|kill|file)\}")
BUILD_TIMEOUT = 3600
TEST_TIMEOUT = 900
KILLED, SURVIVED, STILLBORN, ERROR = "KILLED", "SURVIVED", "STILLBORN", "ERROR"


class PlanError(ValueError):
    pass


class RestoreError(RuntimeError):
    """The file could not be put back exactly: the worktree needs a person."""


@dataclass
class Mutant:
    index: int
    file: str
    line: int
    old: str
    new: str
    kill: str
    target: str = ""

    def label(self) -> str:
        return f"M{self.index} {self.file}:{self.line} {shorten(self.old, 40)!r} -> " \
               f"{shorten(self.new, 40)!r}"


@dataclass
class Plan:
    worktree: Path
    build: object
    test: object
    mutants: list
    lock: list | None = None
    shell: list | None = None
    state: Path | None = None


def _mutant(i: int, item: dict) -> Mutant:
    missing = [k for k in ("file", "line", "old", "new", "kill") if k not in item]
    if missing:
        raise PlanError(f"mutant {i}: missing {', '.join(missing)}")
    return Mutant(i, item["file"], int(item["line"]), item["old"], item["new"],
                  item["kill"], item.get("target", ""))


def git_bash(platform=None, env=None, run=subprocess.run) -> str:
    """Git Bash by full path on Windows, never the System32 bash (WSL) a PATH lookup finds first."""
    if (platform or sys.platform) != "win32":
        return "bash"
    env = os.environ if env is None else env
    roots = []
    try:
        done = run(["git", "--exec-path"], capture_output=True, text=True, timeout=30)
        if done.returncode == 0 and done.stdout.strip():
            roots += Path(done.stdout.strip()).parents
    except (OSError, subprocess.SubprocessError):
        pass
    for var in ("ProgramFiles", "ProgramFiles(x86)"):
        if env.get(var):
            roots.append(Path(env[var]) / "Git")
    if env.get("LOCALAPPDATA"):
        roots.append(Path(env["LOCALAPPDATA"]) / "Programs" / "Git")
    for root in roots:
        found = root / "bin" / "bash.exe"
        if found.is_file():
            return str(found)
    raise PlanError("Git Bash not found (the System32 bash is WSL, not used): install Git for "
                    "Windows, or name a shell in the plan's \"shell\", e.g. "
                    "[\"C:/Program Files/Git/bin/bash.exe\", \"-c\"]")


def with_git_bash(argv: list) -> list:
    """A project's argv whose first word is bare bash, run as Git Bash on Windows; any other argv as it is."""
    return [git_bash(), *argv[1:]] if argv and argv[0] == "bash" else argv


def load_plan(path, worktree) -> Plan:
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    for key in ("build", "test", "mutants"):
        if key not in data:
            raise PlanError(f"plan has no {key!r}")
    shell = data.get("shell")
    if not shell and any(isinstance(data[k], str) for k in ("build", "test")):
        shell = [git_bash(), "-c"]
    plan = Plan(Path(worktree).resolve(), data["build"], data["test"],
                [_mutant(i, m) for i, m in enumerate(data["mutants"], 1)],
                data.get("lock"), shell)
    plan.state = state_dir(plan.worktree)
    return plan


def state_dir(worktree: Path) -> Path:
    done = subprocess.run(["git", "--no-optional-locks", "-C", str(worktree), "rev-parse",
                           "--absolute-git-dir"], capture_output=True, text=True)
    if done.returncode != 0:
        raise PlanError(f"{worktree} is not a git worktree")
    return Path(done.stdout.strip()) / "agent_tools" / "mutants"


def _read(path: Path) -> str:
    with open(path, encoding="utf-8", newline="") as f:
        return f.read()


def check_mutant(plan: Plan, m: Mutant) -> str | None:
    """Why a mutant cannot run, or None."""
    path = plan.worktree / m.file
    if not path.is_file():
        return f"M{m.index}: no file {m.file}"
    text = _read(path)
    count = text.count(m.old)
    if count != 1:
        return f"M{m.index}: old text occurs {count} times in {m.file}, not once"
    first = text[:text.index(m.old)].count("\n") + 1
    if not first <= m.line <= first + m.old.count("\n"):
        return f"M{m.index}: old text is on line {first}, not {m.line}"
    if m.old == m.new:
        return f"M{m.index}: old and new are the same"
    return None


def _fill(template, m: Mutant, shell: list):
    """Only {target}, {kill} and {file} are replaced, so a shell's ${VAR} survives."""
    values = {"target": m.target, "kill": m.kill, "file": m.file}
    if isinstance(template, list):
        return [_PLACEHOLDER.sub(lambda x: values[x.group(1)], part) for part in template]
    quoted = {k: shlex.quote(v) for k, v in values.items()}
    return list(shell) + [_PLACEHOLDER.sub(lambda x: quoted[x.group(1)], template)]


def run_command(argv: list, cwd: Path, timeout: float) -> tuple[int | None, str]:
    """Exit status (None on timeout, after killing the whole process tree) and output."""
    flags = subprocess.CREATE_NEW_PROCESS_GROUP if os.name == "nt" else 0
    proc = subprocess.Popen(argv, cwd=cwd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                            text=True, encoding="utf-8", errors="replace",
                            creationflags=flags, start_new_session=os.name != "nt")
    try:
        out, _ = proc.communicate(timeout=timeout)
        return proc.returncode, out
    except subprocess.TimeoutExpired:
        runlog.kill_tree(proc)
        out, _ = proc.communicate()
        return None, out


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _backup(plan: Plan, m: Mutant, original: bytes, mutated: bytes) -> None:
    plan.state.mkdir(parents=True, exist_ok=True)
    (plan.state / "pending.bak").write_bytes(original)
    (plan.state / "pending.json").write_text(json.dumps(
        {"file": m.file, "sha256": _sha(original), "mutated_sha256": _sha(mutated),
         "mutant": m.index, "pid": os.getpid(), "started": lane_status.start_time(os.getpid())}), encoding="utf-8")


def _restore(plan: Plan, path: Path, original: bytes) -> None:
    path.write_bytes(original)
    os.utime(path)
    if _sha(path.read_bytes()) != _sha(original):
        raise RestoreError(f"{path} differs from its start after the restore; "
                           f"the backup is in {plan.state}")
    (plan.state / "pending.json").unlink()
    (plan.state / "pending.bak").unlink()


def _journal(pending: Path) -> dict:
    """The mutant journal; RestoreError naming the folder to clear when it cannot be read."""
    try:
        info = json.loads(pending.read_text(encoding="utf-8"))
        if not isinstance(info, dict) or not {"file", "sha256", "mutant"} <= set(info):
            raise ValueError("fields missing")
    except ValueError as exc:
        raise RestoreError(f"the mutant journal {pending} cannot be read ({exc}): check the worktree against git, "
                           f"put back the planted file from pending.bak, then delete {pending.parent}") from None
    return info


def _planter_runs(info: dict) -> bool:
    """Whether the process the journal names still runs as itself: alive (or one Windows refuses us, which holds the pid), and its
    start time the recorded one or unreadable."""
    pid = info.get("pid")
    if not isinstance(pid, int) or not (lane_status.alive(pid) or lane_status.denied(pid)):
        return False
    began, now = info.get("started"), lane_status.start_time(pid)
    return began is None or now is None or now == began


def restore_pending(worktree, force: bool = False) -> str:
    """Put back the file a killed run left mutated; the one line saying so, or an empty string
    when nothing was pending. Unless forced, a file that is neither the original nor the mutant
    (edited since) is refused, so no edit is overwritten."""
    root = Path(worktree).resolve()
    state = state_dir(root)
    pending = state / "pending.json"
    if not pending.is_file():
        return ""
    info = _journal(pending)
    original = (state / "pending.bak").read_bytes()
    if _sha(original) != info["sha256"]:
        raise RestoreError(f"the backup in {state} does not match its checksum")
    path = root / info["file"]
    current = _sha(path.read_bytes()) if path.is_file() else None
    if not force and current not in (info["sha256"], info.get("mutated_sha256")):
        raise RestoreError(f"{info['file']} was edited after a killed run planted M{info['mutant']} "
                           f"in it: its original is {state / 'pending.bak'}; "
                           "run `mutants --recover` to overwrite the file with it")
    if not force and _planter_runs(info):
        raise RestoreError(f"the run that planted M{info['mutant']} in {info['file']} (pid {info['pid']}) still runs: "
                           "let it finish; `mutants --recover` puts the file back now and spoils that run")
    _restore(Plan(root, None, None, [], state=state), path, original)
    return f"restored {info['file']} (mutant M{info['mutant']}) and touched it"


def recover(worktree) -> str:
    return restore_pending(worktree, force=True) or "nothing to recover"


def _first_error(output: str) -> str:
    digest = build_log.describe(build_log.parse(clean_lines(output)))
    lines = [x.strip() for x in digest if not x.startswith("FAILED")]
    return lines[0] if lines else "no error line recognized"


def _test_outcome(status: int | None, output: str) -> tuple[str, str]:
    run = ctest_log.parse(clean_lines(output))
    if status is None:
        return KILLED, "the test timed out"
    if "No tests were found" in output or (run.total == 0):
        return ERROR, "the test command ran no test"
    if status != 0:
        names = [r.name for r in run.failures()][:3]
        return KILLED, "failed: " + ", ".join(names) if names else f"exit status {status}"
    return SURVIVED, f"{run.total} tests passed" if run.total else "exit status 0"


def _pending(plan: Plan) -> str:
    line = restore_pending(plan.worktree)
    return f"a killed run left a mutant: {line}" if line else ""


def _mutated(m: Mutant, original: bytes) -> bytes:
    text = original.decode("utf-8")
    old, new = m.old, m.new
    if "\r\n" in text and "\n" in old and "\r\n" not in old:
        old, new = old.replace("\n", "\r\n"), new.replace("\n", "\r\n")
    return text.replace(old, new, 1).encode("utf-8")


def _build_and_test(plan: Plan, m: Mutant, logs: Path, tag: str, mutated: bool) -> dict:
    status, out = run_command(_fill(plan.build, m, plan.shell), plan.worktree, BUILD_TIMEOUT)
    (logs / f"{tag}.build.log").write_text(out, encoding="utf-8")
    if status != 0:
        return {"outcome": STILLBORN if mutated else ERROR,
                "why": "build timed out" if status is None else _first_error(out)}
    status, out = run_command(_fill(plan.test, m, plan.shell), plan.worktree, TEST_TIMEOUT)
    (logs / f"{tag}.test.log").write_text(out, encoding="utf-8")
    outcome, why = _test_outcome(status, out)
    return {"outcome": outcome, "why": why}


def _os_lock(handle, take: bool) -> None:
    if os.name == "nt":
        import msvcrt
        handle.seek(0)
        msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK if take else msvcrt.LK_UNLCK, 1)
    else:
        import fcntl
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB if take else fcntl.LOCK_UN)


@contextlib.contextmanager
def step_lock(plan: Plan):
    """The worktree's one-step lock, an operating-system lock the system frees when its holder ends. A second run whose
    step starts while another run's step holds it is refused, so it never reads the first run's mutant as its original
    file and puts that back."""
    plan.state.mkdir(parents=True, exist_ok=True)
    with open(plan.state / "step.lock", "a+b") as handle:
        try:
            _os_lock(handle, True)
        except OSError:
            raise RestoreError(f"another mutants run holds {plan.state / 'step.lock'}: it is running a step in {plan.worktree}; "
                               "wait for it to finish") from None
        try:
            yield
        finally:
            _os_lock(handle, False)


def run_step(plan: Plan, m: Mutant, logs: Path, mutate: bool = True) -> dict:
    """One mutant end to end; with mutate False, its kill test's baseline
    (build and test with no edit), which must survive."""
    with step_lock(plan):
        return _run_step(plan, m, logs, mutate)


def _run_step(plan: Plan, m: Mutant, logs: Path, mutate: bool) -> dict:
    note = _pending(plan)
    if note:
        print(note, file=sys.stderr)
    tag = f"M{m.index}" if mutate else f"B{m.index}"
    started = time.monotonic()
    if not mutate:
        result = _build_and_test(plan, m, logs, tag, False)
    else:
        path = plan.worktree / m.file
        original = path.read_bytes()
        mutated = _mutated(m, original)
        _backup(plan, m, original, mutated)
        try:
            path.write_bytes(mutated)
            result = _build_and_test(plan, m, logs, tag, True)
        finally:
            _restore(plan, path, original)
        status, out = run_command(_fill(plan.build, m, plan.shell), plan.worktree,
                                  BUILD_TIMEOUT)
        (logs / f"{tag}.rebuild.log").write_text(out, encoding="utf-8")
        result["rebuilt"] = status == 0
    result.update(mutant=m.index, secs=round(time.monotonic() - started))
    return result


def _dispatch(plan: Plan, plan_file: Path, m: Mutant, logs: Path, mutate: bool) -> dict:
    """Run one step here, or inside the plan's lock command as a child process."""
    tag = f"M{m.index}" if mutate else f"B{m.index}"
    if not plan.lock:
        return run_step(plan, m, logs, mutate)
    argv = list(plan.lock) + [sys.executable, str(Path(__file__).resolve().parent), "mutants",
                              str(plan_file), "--worktree", str(plan.worktree),
                              "--step", tag, "--logs", str(logs)]
    status, out = run_command(argv, plan.worktree, BUILD_TIMEOUT * 2 + TEST_TIMEOUT)
    result_file = logs / f"{tag}.result.json"
    if result_file.is_file():
        return json.loads(result_file.read_text(encoding="utf-8"))
    if status == 3 or (plan.state / "pending.json").exists():
        raise RestoreError(f"the locked step for {tag} did not restore: {shorten(out, 300)}")
    return {"mutant": m.index, "outcome": ERROR,
            "why": f"the locked step wrote no result: {shorten(out.strip(), 200)}"}


def step_command(plan: Plan, tag: str, logs: Path) -> int:
    """The child side of _dispatch: one step, its result written beside the logs."""
    mutate, index = tag[0] == "M", int(tag[1:])
    result = run_step(plan, plan.mutants[index - 1], logs, mutate)
    (logs / f"{tag}.result.json").write_text(json.dumps(result), encoding="utf-8")
    return 0


def describe(m: Mutant, result: dict) -> str:
    line = f"{m.label()}: {result['outcome']} ({result['why']}) {result.get('secs', 0)} s"
    if result.get("rebuilt") is False:
        line += "; REBUILD AFTER THE RESTORE FAILED"
    return line


def run_plan(plan: Plan, plan_file: Path, baseline: bool = True) -> tuple[list[str], int]:
    """Every mutant in order, after a baseline of each distinct kill test.
    Exit status: 0 none survived, 1 a survivor or an error, 2 refused."""
    note = [x for x in (_pending(plan),) if x]
    problems = [p for p in (check_mutant(plan, m) for m in plan.mutants) if p]
    if problems:
        return note + ["refused, nothing ran:"] + problems, 2
    logs = plan.state / time.strftime("run_%Y%m%d_%H%M%S")
    logs.mkdir(parents=True, exist_ok=True)
    out = list(note)
    if baseline:
        seen = set()
        for m in plan.mutants:
            if (m.kill, m.target) in seen:
                continue
            seen.add((m.kill, m.target))
            result = _dispatch(plan, plan_file, m, logs, False)
            if result["outcome"] != SURVIVED:
                return out + [f"baseline for {m.kill!r} does not pass unmutated: "
                              f"{result['outcome']} ({result['why']}); logs in {logs}"], 1
    counts = {KILLED: 0, SURVIVED: 0, STILLBORN: 0, ERROR: 0}
    for m in plan.mutants:
        result = _dispatch(plan, plan_file, m, logs, True)
        counts[result["outcome"]] += 1
        out.append(describe(m, result))
    out.insert(0, f"mutants: {len(plan.mutants)} run, " + ", ".join(
        f"{v} {k.lower()}" for k, v in counts.items()) + f"; logs in {logs}")
    return out, 1 if counts[SURVIVED] or counts[ERROR] else 0
