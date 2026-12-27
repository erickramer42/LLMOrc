"""A process started outside the caller's process tree, through a middle process that exits at once."""

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Callable, List

WAIT_S = 60.0
SAID_CHARS = 200


def start(argv: List[str], log: Path, cwd: str, env: dict, flags: int, fallback: int,
          popen: Callable = subprocess.Popen) -> int:
    """The pid of argv, started by a middle process with flags (fallback when Windows refuses them) and its output appended to
    log; OSError when the middle process gives no pid. The middle process exits at once, so a walk of the caller's tree, as a
    session's end runs, does not reach argv; run by its path, it imports only the standard library."""
    middle = popen([sys.executable, "-I", str(Path(__file__).resolve()), str(log), cwd, str(flags), str(fallback), *argv],
                   cwd=cwd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                   creationflags=fallback, close_fds=True, env=env)
    try:
        out, err = middle.communicate(timeout=WAIT_S)
    except subprocess.TimeoutExpired:
        middle.kill()
        raise OSError(f"the start gave no pid in {WAIT_S:g} s") from None
    try:
        return int(json.loads(out.decode("utf-8", "replace").strip().splitlines()[-1])["pid"])
    except (ValueError, KeyError, TypeError, IndexError):
        said = " ".join((err or b"").decode("utf-8", "replace").split())[-SAID_CHARS:]
        raise OSError(f"the start gave no pid (exit {middle.returncode}){': ' + said if said else ''}") from None


def session_keywords(name: str = os.name) -> dict:
    """Popen keywords for a start outside the caller's session: a new session off Windows, so a signal to the caller's
    process group, as a terminal's hangup is, does not reach it; nothing on Windows, where the creation flags do it."""
    return {} if name == "nt" else {"start_new_session": True}


def main(args: List[str]) -> int:
    log, cwd, flags, fallback, argv = args[0], args[1], int(args[2]), int(args[3]), args[4:]
    with open(log, "ab") as out:
        def run(creation: int):
            return subprocess.Popen(argv, cwd=cwd, stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.STDOUT,
                                    creationflags=creation, close_fds=True, **session_keywords())
        try:
            proc = run(flags)
        except PermissionError:
            proc = run(fallback)
    print(json.dumps({"pid": proc.pid}), flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
