"""Registers, lists, disables and removes one job through this machine's real scheduler: scheduler_smoke.py [systemd|cron|launchd] (ADR-0174)."""

import plistlib
import shutil
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from agent_tools import schedule_os as so  # noqa: E402

NAME = "llmorch scheduler-smoke"


def say(text: str) -> None:
    print(text, flush=True)


def check(ok: bool, what: str) -> None:
    say(("ok: " if ok else "FAIL: ") + what)
    if not ok:
        raise SystemExit(1)


def run(*argv: str, text_in: str = None) -> None:
    subprocess.run(list(argv), input=text_in, text=True, capture_output=True, check=False)


def remove(backend: str, plan: so.Plan, home: Path) -> None:
    """The job gone from its scheduler, by that scheduler's own commands; a job already gone is no error."""
    if backend == "systemd":
        run("systemctl", "--user", "disable", "--now", f"{plan.unit}.timer")
        run("systemctl", "--user", "stop", f"{plan.unit}.service")
        for name, _ in plan.files:
            (so.unit_dir(home) / name).unlink(missing_ok=True)
        run("systemctl", "--user", "daemon-reload")
    elif backend == "cron":
        table = so.read_cron(subprocess.run)
        kept = [line for line in table.splitlines() if so.cron_name(line) != NAME]
        if kept:
            run("crontab", "-", text_in="\n".join(kept) + "\n")
        else:
            run("crontab", "-r")
    else:
        run("launchctl", "bootout", f"gui/{so._uid(None)}/{plan.unit}")
        (so.agents_dir(home) / plan.files[0][0]).unlink(missing_ok=True)


def main(argv: list) -> int:
    os_name = so.current_os()
    if os_name == "windows":
        say("no scheduler smoke on Windows: schtasks is the path the owner's machine runs")
        return 0
    have = shutil.which
    backends = {"linux": ["systemd", "cron"], "macos": ["launchd"]}[os_name]
    backend = argv[1] if len(argv) > 1 else next((b for b in backends if have({"systemd": "systemctl", "cron": "crontab",
                                                                                "launchd": "launchctl"}[b])), "")
    check(backend in backends, f"{backend or 'no backend'} is a scheduler of {os_name}")
    which = (lambda tool: None if tool == "systemctl" else have(tool)) if backend == "cron" else have
    home = Path.home()
    plan = so.plan(os_name, NAME, [sys.executable, "-c", "pass"], None, Path.cwd(), every=30, oneshot=True)
    try:
        so.register([plan], os_name, which=which)
        say(f"registered {NAME!r} on {backend}")
        scheduler = so.default_scheduler(os_name, which=which)
        found = scheduler.tasks()
        check(found.get(NAME) is True, f"{backend} lists the job enabled: {found}")
        scheduler.set_enabled(NAME, False)
        found = scheduler.tasks()
        check(found.get(NAME) is False, f"{backend} lists the job disabled: {found}")
        if backend == "launchd":
            plist = plistlib.loads((so.agents_dir(home) / plan.files[0][0]).read_bytes())
            check(plist.get("ServiceDescription") == NAME, "the launch agent carries the job's name")
    finally:
        remove(backend, plan, home)
    check(NAME not in so.default_scheduler(os_name, which=which).tasks(), f"{backend} lists the job no more after the removal")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
