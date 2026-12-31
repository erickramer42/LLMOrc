"""The tab's own process around lane_session on Windows, standard library only: outside the tree a stop kills, so the tab ends with 0 and the terminal closes it; a coordinator's tab first waits for the fresh session's pid, so the restart opens in the same window."""

import json
import subprocess
import sys
import time
from pathlib import Path

USAGE = "usage: lane_tab.py <lane_session.py> --record <file> [--coord] -- <client words>"
KILLED = 1
START_S = 20
NEXT_S = 240
POLL_S = 1


def wait_next(record: Path, old: int, sleep=time.sleep, now=time.monotonic) -> None:
    """Returns once the record names another pid than old or is gone, or after NEXT_S."""
    end = now() + NEXT_S
    while now() < end:
        try:
            pid = json.loads(record.read_text(encoding="utf-8")).get("pid")
        except FileNotFoundError:
            return
        except (OSError, ValueError):
            pid = None
        if isinstance(pid, int) and pid != old:
            return
        sleep(POLL_S)


def main(argv=None, popen=subprocess.Popen, sleep=time.sleep, now=time.monotonic) -> int:
    """The session's exit code; 0 for one stopped from outside, which taskkill ends with KILLED. A KILLED within START_S
    is a client that failed to start: its code stays, so the terminal keeps the tab and its error."""
    argv = sys.argv[1:] if argv is None else argv
    if len(argv) < 5 or argv[1] != "--record":
        print(USAGE, file=sys.stderr)
        return 2
    began = now()
    child = popen([sys.executable, *argv])
    code = child.wait()
    if code != KILLED or now() - began < START_S:
        return code
    if argv[3] == "--coord":
        wait_next(Path(argv[2]), child.pid, sleep, now)
    return 0


if __name__ == "__main__":
    sys.exit(main())
