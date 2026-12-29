"""A stand-in for ssh in tests: runs the remote command in a local bash whose HOME is FAKE_SSH_HOME."""

import os
import shlex
import subprocess
import sys


def main(argv):
    command = argv[-1]
    if os.environ.get("FAKE_SSH_DOWN"):
        print("ssh: connect to host: no route", file=sys.stderr)
        return 255
    free = os.environ.get("FAKE_SSH_FREE_KB")
    if free and command.startswith("df "):
        print("Filesystem 1024-blocks Used Available Capacity Mounted\nfake 1 1 " + free + " 1% /")
        return 0
    home = os.environ["FAKE_SSH_HOME"]
    if home[1:3] == ":/":
        home = f"/{home[0].lower()}{home[2:]}"
    script = command.replace('"$' + 'HOME"', shlex.quote(home))
    return subprocess.run([os.environ.get("FAKE_SSH_BASH", "bash"), "-c", script], check=False).returncode


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
