#!/usr/bin/env python3
"""A WSL distro for dispatcher jobs alone (ADR-0184): `setup` makes it, `check` says what it lacks, `renew` updates its job script."""

import argparse
import subprocess
import sys
from pathlib import Path
from typing import Callable, List, Optional, Sequence

ROOT = Path(__file__).resolve().parent.parent
SETUP = ROOT / "deploy" / "job-distro-setup.sh"
JOB = ROOT / "deploy" / "llmorc-job.sh"
WSL = "wsl.exe"
ENTRY = "/usr/local/bin/llmorc-job"
CLONES = "/srv/llmorc/clones"


def _decode(data: bytes) -> str:
    """wsl.exe lists distros in UTF-16 on Windows; anything else is read as UTF-8."""
    if b"\x00" in data:
        return data.decode("utf-16-le", "replace").replace("\x00", "").lstrip("\ufeff")
    return data.decode("utf-8", "replace")


def distros(run: Callable = subprocess.run) -> List[str]:
    """The names of the distros WSL holds now; an error when wsl.exe cannot list them."""
    out = run([WSL, "--list", "--quiet"], capture_output=True, check=False)
    if out.returncode != 0 and not out.stdout:
        raise OSError(f"{WSL} --list --quiet failed: {_decode(out.stderr or b'').strip()[:200]}")
    return [line.strip() for line in _decode(out.stdout or b"").splitlines() if line.strip()]


def install(name: str) -> List[dict]:
    """The commands that put the checkout's job script into the distro, a setup's and a renewal's."""
    return [
        {"argv": [WSL, "-d", name, "-u", "root", "--cd", "/", "--exec", "tee", ENTRY], "stdin": JOB},
        {"argv": [WSL, "-d", name, "-u", "root", "--cd", "/", "--exec", "chmod", "755", ENTRY], "stdin": None},
    ]


def plan(name: str, user: str, folder: str, rootfs: str, root: str, package: str) -> List[dict]:
    """The commands of a setup in order, each with the file that goes to its stdin, if any."""
    return [
        {"argv": [WSL, "--import", name, folder, rootfs], "stdin": None},
        {"argv": [WSL, "-d", name, "-u", "root", "--cd", "/", "--exec", "sh", "-s", "--", user, root, *([package] if package else [])],
         "stdin": SETUP},
        *install(name),
        {"argv": [WSL, "--terminate", name], "stdin": None},
    ]


def _steps(steps: List[dict], dry_run: bool, run: Callable, out) -> bool:
    """Each command run in order (or printed under a dry run); false, with the failure said, at the first that fails."""
    for step in steps:
        shown = " ".join(step["argv"])
        if dry_run:
            print(shown + (f" < {step['stdin']}" if step["stdin"] else ""), file=out)
            continue
        data = Path(step["stdin"]).read_bytes() if step["stdin"] else None
        done = run(step["argv"], input=data, capture_output=True, check=False)
        if done.returncode != 0:
            print(f"job_distro: {shown} failed (exit {done.returncode}): {_decode(done.stderr or b'').strip()[-300:]}", file=out)
            return False
    return True


def setup(args, run: Callable = subprocess.run, out=sys.stdout) -> int:
    """The distro made: refused when its name is taken or the folder is not empty, then the import, the inside setup, the job script
    and a stop so /etc/wsl.conf applies; then what is left for a person. 0 when it went through."""
    try:
        taken = distros(run)
    except OSError as exc:
        print(f"job_distro: {exc}", file=out)
        return 1
    if args.distro in taken:
        print(f"job_distro: a distro named {args.distro} exists: a job distro has a name of its own, so pick another", file=out)
        return 1
    folder = Path(args.folder)
    if folder.exists() and any(folder.iterdir()):
        print(f"job_distro: {folder} is not empty: the distro's disk goes in a folder of its own", file=out)
        return 1
    if not _steps(plan(args.distro, args.user, args.folder, args.rootfs, args.root, args.client_package or ""), args.dry_run, run, out):
        return 1
    print(steps_text(args.distro, args.user, args.client or "<the client>", args.root), file=out)
    return 0


def renew(args, run: Callable = subprocess.run, out=sys.stdout) -> int:
    """The distro's installed job script replaced by the checkout's, as setup put it there; 0 when it went through."""
    try:
        taken = distros(run)
    except OSError as exc:
        print(f"job_distro: {exc}", file=out)
        return 1
    if args.distro not in taken:
        print(f"missing: no distro named {args.distro}: run setup first", file=out)
        return 1
    if not _steps(install(args.distro), False, run, out):
        return 1
    print(f"ok: {ENTRY} in {args.distro} is this checkout's {JOB.relative_to(ROOT).as_posix()}", file=out)
    return 0


def stale(args, run: Callable = subprocess.run) -> str:
    """The missing: line for a distro whose installed job script is not the checkout's (an older copy, from an earlier
    setup), empty when they are the same bytes."""
    done = run([WSL, "-d", args.distro, "-u", args.user, "--cd", "/", "--exec", "cat", ENTRY], capture_output=True, check=False)
    if done.returncode == 0 and done.stdout == JOB.read_bytes():
        return ""
    return (f"missing: {ENTRY} in {args.distro} is an older copy than this checkout's {JOB.relative_to(ROOT).as_posix()}: "
            f"renew it with python scripts/job_distro.py renew --distro {args.distro}")


def steps_text(name: str, user: str, client: str, root: str = CLONES) -> str:
    """What a person does once, after setup."""
    return "\n".join([
        f"Once by hand, in this order (the distro {name} holds no GitHub login and gets none):",
        f"1. Log the client in as the job user: wsl.exe -d {name} -u {user} --cd /srv --exec {client}  (finish its own sign-in there).",
        f"2. Check it: python scripts/job_distro.py check --distro {name} --user {user} --client {client} --root {root}",
        "3. Name it in the project's dispatch entry, off until then: "
        f'"run_in": {{"distro": {{"wsl": "{name}", "user": "{user}"}}}}  (a "secrets" entry only for a token variable the client reads).',
        "4. The first real job under it is run by hand and watched (docs/usage.md).",
    ])


def check(args, run: Callable = subprocess.run, out=sys.stdout) -> int:
    """What the distro lacks for a job, one line each (the job script's own `check` run as the job user, then whether that
    script is the checkout's); 1 when anything is."""
    try:
        taken = distros(run)
    except OSError as exc:
        print(f"job_distro: {exc}", file=out)
        return 1
    if args.distro not in taken:
        print(f"missing: no distro named {args.distro}: run setup first", file=out)
        return 1
    argv = [WSL, "-d", args.distro, "-u", args.user, "--cd", "/", "--exec", "llmorc-job", "check", args.root, *([args.client] if args.client else [])]
    done = run(argv, capture_output=True, check=False)
    text = _decode(done.stdout or b"").strip()
    print(text or f"missing: llmorc-job check printed nothing (exit {done.returncode}): {_decode(done.stderr or b'').strip()[:200]}", file=out)
    old = stale(args, run)
    if old:
        print(old, file=out)
    return 0 if done.returncode == 0 and text and "missing:" not in text and not old else 1


def main(argv: Optional[Sequence[str]] = None, run: Callable = subprocess.run, out=sys.stdout) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    for name in ("setup", "check", "renew", "steps"):
        p = sub.add_parser(name)
        p.add_argument("--distro", required=True, help="the job distro's own name")
        p.add_argument("--user", default="job")
        p.add_argument("--root", default=CLONES, help="the clones' folder in the distro")
        p.add_argument("--client", default="", help="the client's command name there")
        if name == "setup":
            p.add_argument("--rootfs", required=True, help="the root file system tar for wsl --import")
            p.add_argument("--folder", required=True, help="a new folder for the distro's disk")
            p.add_argument("--client-package", default="", help="the client's npm package, installed there")
            p.add_argument("--dry-run", action="store_true", help="print the commands and run none")
    args = parser.parse_args(argv)
    if args.command == "steps":
        print(steps_text(args.distro, args.user, args.client or "<the client>", args.root), file=out)
        return 0
    return {"setup": setup, "check": check, "renew": renew}[args.command](args, run, out)


if __name__ == "__main__":
    sys.exit(main())
