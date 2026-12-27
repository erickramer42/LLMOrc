"""Runs the health digest and the pr-watch health check; on a failure shows its first problems as a desktop notice (notify-send, osascript) where one is available (the Windows toast is pr_watch_alert.ps1)."""

import argparse
import json
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

from plugin.hooks import notice_cmd  # noqa: E402

LIMIT = 3


def problems_of(out: str) -> list:
    try:
        return [str(p) for p in json.loads(out)["problems"]]
    except (ValueError, KeyError, TypeError):
        return ["the health check could not run: " + out.strip()]


def main(argv=None, run=subprocess.run, platform: str = sys.platform) -> int:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--project", default="havne")
    p.add_argument("--python", default=sys.executable)
    ns = p.parse_args(argv)
    run([ns.python, "-m", "agent_tools", "health-digest", "--to", ns.project], cwd=REPO, capture_output=True, text=True,
        check=False)
    done = run([ns.python, str(REPO / "scripts" / "run_tasks.py"), "pr-watch-health", "--project", ns.project],
               cwd=REPO, capture_output=True, text=True, check=False)
    if done.returncode == 0:
        return 0
    text = "\n".join(problems_of((done.stdout or "") + (done.stderr or ""))[:LIMIT])
    cmd = notice_cmd.argv(f"pr-watch {ns.project} needs attention", text, platform)
    if cmd:
        run(cmd, capture_output=True, text=True, check=False)
    else:
        print(text, file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())
