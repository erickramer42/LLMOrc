"""subprocess.run for the read-only gh and git calls, with a deadline that kills the whole process tree."""

import os
import signal
import subprocess

GIT_SECS = 30
GH_SECS = 60
DRAIN_SECS = 5


def _kill(proc: subprocess.Popen) -> None:
    if os.name == "nt":
        subprocess.run(["taskkill", "/T", "/F", "/PID", str(proc.pid)], capture_output=True, check=False)
        return
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass


def run(args, capture_output=True, check=False, timeout=None):
    """Like subprocess.run(args, capture_output=True, check=False, timeout=...), but with no stdin and, after the
    deadline, the child and everything it started killed before TimeoutExpired is raised."""
    flags = subprocess.CREATE_NEW_PROCESS_GROUP if os.name == "nt" else 0
    proc = subprocess.Popen(args, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                            creationflags=flags, start_new_session=os.name != "nt")
    try:
        out, err = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        _kill(proc)
        try:
            proc.communicate(timeout=DRAIN_SECS)
        except subprocess.TimeoutExpired:
            pass
        raise
    return subprocess.CompletedProcess(args, proc.returncode, out, err)


def gave_no_answer(what: str, secs: float, program: str) -> str:
    fix = ("check the network and `gh auth status`, then rerun" if program == "gh"
           else "wait for the disk to go idle or stop the git process holding the tree, then rerun")
    return f"{what} gave no answer in {secs:g} s and was stopped: {fix}"
