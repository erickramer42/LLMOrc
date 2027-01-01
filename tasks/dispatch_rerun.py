"""A fix round's push gate: the failed tests CI named, run again before each push, the push refused while one fails (ADR-0143)."""

import shlex
import sys
from pathlib import Path
from typing import Callable, Iterable, Optional, Sequence, Tuple

from agent_tools import brief_pr, ci
from tasks.dispatch_push_guard import GATE

MARK = ": dispatch rerun gate"
SAY = "dispatch push gate"
CLONE_PYTHON = "python3"
WINDOWS_PROGRAMS = (".exe", ".bat", ".cmd", ".com", ".ps1")
WINDOWS_LAUNCHERS = ("py", "pwsh", "powershell", "cmd")


def here(platform: str = sys.platform) -> str:
    """This machine's OS in the words ci.job_os uses."""
    return "windows" if platform.startswith("win") else "macos" if platform == "darwin" else "linux"


def test_id(name: str) -> str:
    """A failed test's name as the rerun command takes it: its first word, a subtest's tail cut."""
    words = name.split()
    return words[0] if words else ""


def _echo(text: str) -> str:
    return f"echo {shlex.quote(f'{SAY}: {text}')} >&2"


def script(command: Sequence[str], jobs: Iterable[ci.Job], local: str, cwd: str = "") -> str:
    """The gate's shell text: a line for each job of another OS, then the command, from the folder cwd names under the
    worktree's root, on every test the jobs of this OS (or of no OS the log says) named, the push refused when it fails
    or cannot start (exit 126 or 127: a missing or not executable program); empty when no job named a test."""
    skipped, run, names = [], [], []
    for job in jobs:
        tests = [t for t in dict.fromkeys(test_id(x) for x in job.tests) if t]
        if not tests:
            continue
        if job.os and job.os != local:
            skipped.append(_echo(f"skipped the {len(tests)} failed tests of {job.name}: it ran on {job.os}, this machine "
                                 f"is {local}; fix them from the job's log"))
            continue
        run += [t for t in tests if t not in run]
        names.append(job.name)
    if not run and not skipped:
        return ""
    lines = ["#!/bin/sh", MARK, *skipped]
    if run:
        argv = " ".join(shlex.quote(x) for x in (*command, *run))
        said = " ".join(command)
        if cwd:
            lines += [f"cd -- {shlex.quote(cwd)} || {{ "
                      + _echo(f"refused: the rerun folder {cwd} is not in this worktree; fix dispatch.rerun's cwd") + "; exit 1; }"]
        lines += [_echo(f"running the {len(run)} tests CI failed on {', '.join(names)} again: {' '.join(run)}"),
                  f"{argv} 1>&2", "rc=$?",
                  'if [ "$rc" -eq 126 ] || [ "$rc" -eq 127 ]; then',
                  "    " + _echo(f"refused: the rerun command could not start ({said}: not found or not executable); "
                                   "fix dispatch.rerun's command or install its program"),
                  "    exit 1", "fi",
                  'if [ "$rc" -ne 0 ]; then',
                  "    " + _echo(f"refused: a test CI failed still fails here ({said}); fix it, commit, push again"),
                  "    exit 1", "fi"]
    return "\n".join([*lines, ""])


def for_clone(command: Sequence[str]) -> Tuple[str, ...]:
    """The rerun command as a run_in clone runs it: a leading bare `python`, as a command written for the host names it, is
    `python3`, the one Python the job distro's setup installs, and nothing else is mapped (ADR-0184)."""
    return tuple(CLONE_PYTHON if i == 0 and word == "python" else word for i, word in enumerate(command))


def clone_problem(command: Sequence[str]) -> str:
    """Why a run_in clone (Linux, with a POSIX shell, git and `python3`) cannot run the rerun command, empty when it can:
    for_clone maps only a bare leading `python`, so a first word that is a Windows path, a Windows program (.exe, .bat,
    .cmd, .com, .ps1) or a Windows launcher or shell (py, pwsh, powershell, cmd) is refused; it is read as written otherwise."""
    first = command[0] if command else ""
    if "\\" in first or ":" in first:
        return f"{first!r} is a Windows path"
    if first.lower().endswith(WINDOWS_PROGRAMS) or first.lower() in WINDOWS_LAUNCHERS:
        return f"{first!r} is a Windows program"
    return ""


def write(cfg, rec: dict, folder: Optional[Path], run: Optional[Callable] = None, local: Optional[str] = None,
          clone: bool = False) -> str:
    """The gate written into the job's push guard folder for a fix round of a project with dispatch.rerun, from the pull
    request's red jobs (for a run_in clone, `clone`, with the command for_clone gives); what it holds, or why there is
    none, as one line, empty when the project has no rerun command."""
    if not cfg.rerun or rec.get("kind") != "fix" or not rec.get("pr") or not isinstance(folder, Path):
        return ""
    try:
        rep = ci.report(ci.Gh(cfg.github, run, cfg.github_host), int(rec["pr"]))
    except brief_pr.FAILS as exc:
        return f"rerun gate: none, CI not read ({brief_pr._why(exc)})"
    jobs = [job for flow in rep.flows if flow.red_now for job in flow.jobs]
    text = script(for_clone(cfg.rerun) if clone else cfg.rerun, jobs, local or here(), getattr(cfg, "rerun_cwd", ""))
    if not text:
        return "rerun gate: none, no red job named a failed test"
    (folder / GATE).write_text(text, encoding="utf-8", newline="\n")
    return f"rerun gate: {sum(len(j.tests) for j in jobs)} failed tests from {len(jobs)} red jobs"
