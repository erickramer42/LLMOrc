"""A lane's session as lane open starts it, standard library only since the terminal runs it by path: its pid into the lane's record, then the client with the start text, exec'd on Linux and macOS so the pid is the client's, a child on Windows so the pid's tree is the session; 127 when the client cannot start."""

import json
import os
import subprocess
import sys
from pathlib import Path

USAGE = "usage: lane_session.py --record <file> -- <client words>"
WINDOWS = sys.platform.startswith("win")


def main(argv=None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if len(argv) < 4 or argv[0] != "--record" or argv[2] != "--":
        print(USAGE, file=sys.stderr)
        return 2
    record, client = Path(argv[1]), argv[3:]
    try:
        data = json.loads(record.read_text(encoding="utf-8"))
        text = Path(data["start_file"]).read_text(encoding="utf-8")
        data["pid"] = os.getpid()
        spare = record.with_name(record.name + ".tmp")
        spare.write_text(json.dumps(data, indent=1), encoding="utf-8")
        os.replace(spare, record)
    except (OSError, ValueError, KeyError, TypeError) as exc:
        print(f"lane session: cannot read or write {record}: {exc}", file=sys.stderr)
        return 2
    try:
        if WINDOWS:
            return subprocess.call([*client, text])
        os.execvp(client[0], [*client, text])
    except OSError as exc:
        print(f"lane session: cannot start {client[0]}: {exc}", file=sys.stderr)
        return 127


if __name__ == "__main__":
    sys.exit(main())
