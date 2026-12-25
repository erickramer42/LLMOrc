"""One daily job as each OS schedules it: Windows task XML, a systemd user timer with a crontab fallback, a launchd plist. Printed for the owner to register; nothing here registers anything (ADR-0174)."""

import plistlib
import re
import shlex
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path

from tasks import services_install

OSES = ("windows", "linux", "macos")
BOM = b"\xff\xfe"
XML_NOTE = ("save the XML as UTF-16 LE with a BOM (--out writes it so); a file saved by hand with text after the closing "
            "Task tag fails to register")


@dataclass
class Plan:
    files: list = field(default_factory=list)
    commands: list = field(default_factory=list)
    notes: list = field(default_factory=list)


def current_os() -> str:
    return "windows" if sys.platform.startswith("win") else "macos" if sys.platform == "darwin" else "linux"


def python_for(os_name: str) -> str:
    return sys.executable if os_name == current_os() else "python" if os_name == "windows" else "python3"


def encode(name: str, text: str) -> bytes:
    """A file's bytes: task XML as UTF-16 LE with a BOM, everything else UTF-8."""
    return BOM + text.encode("utf-16-le") if name.endswith(".xml") else text.encode("utf-8")


def slug(text: str) -> str:
    return re.sub(r"[^A-Za-z0-9_.-]+", "-", text).strip("-").lower()


def hour_minute(at: str) -> tuple:
    hour, minute = at.split(":")
    return int(hour), int(minute)


def windows(name: str, argv: list, at: str, folder: Path) -> Plan:
    xml = services_install.task_xml(argv, folder=folder, daily_at=at)
    file = f"{name.replace(' ', '_')}.xml"
    return Plan([(file, xml)], [subprocess.list2cmdline(["schtasks", "/Create", "/F", "/TN", name, "/XML", file])],
                [XML_NOTE])


def linux(name: str, argv: list, at: str, folder: Path, minutes: int = 180) -> Plan:
    unit = slug(name)
    hour, minute = hour_minute(at)
    service = (f"[Unit]\nDescription={name}\n\n[Service]\nType=oneshot\nWorkingDirectory={folder.as_posix()}\n"
               f"ExecStart={shlex.join(argv)}\nTimeoutStartSec={minutes}min\n")
    timer = (f"[Unit]\nDescription={name} daily at {at}\n\n[Timer]\nOnCalendar=*-*-* {hour:02d}:{minute:02d}:00\n"
             f"Persistent=true\nUnit={unit}.service\n\n[Install]\nWantedBy=timers.target\n")
    cron = f"{minute} {hour} * * * cd {shlex.quote(folder.as_posix())} && {shlex.join(argv)}"
    return Plan([(f"{unit}.service", service), (f"{unit}.timer", timer)],
                ["systemctl --user daemon-reload", f"systemctl --user enable --now {unit}.timer"],
                ["save both files under ~/.config/systemd/user/, then run the commands; a user timer runs while "
                 "the user is logged in unless `loginctl enable-linger $USER` is set",
                 f"crontab fallback instead of the timer, one line for crontab -e: {cron}"])


def macos(name: str, argv: list, at: str, folder: Path) -> Plan:
    label = "com.llmorch." + slug(name)
    hour, minute = hour_minute(at)
    body = {"Label": label, "ProgramArguments": list(argv), "WorkingDirectory": folder.as_posix(),
            "StartCalendarInterval": {"Hour": hour, "Minute": minute},
            "StandardOutPath": f"/tmp/{slug(name)}.log", "StandardErrorPath": f"/tmp/{slug(name)}.log"}
    file = f"{label}.plist"
    return Plan([(file, plistlib.dumps(body).decode("utf-8"))],
                [f"launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/{file}"],
                ["save the plist under ~/Library/LaunchAgents/; launchd runs a job missed in sleep at the next wake"])


def plan(os_name: str, name: str, argv: list, at: str, folder: Path) -> Plan:
    """The files and commands that schedule `argv` daily at `at` (HH:MM, local) on one OS."""
    if os_name not in OSES:
        raise ValueError(f"--os takes one of {', '.join(OSES)}")
    return {"windows": windows, "linux": linux, "macos": macos}[os_name](name, argv, at, folder)


def describe(plans: list) -> list:
    """The printable lines of each plan: its files, then its commands and notes; registers nothing."""
    lines = []
    for item in plans:
        for name, text in item.files:
            lines += [f"--- {name}", text.rstrip("\n")]
        lines += [f"--- run: {c}" for c in item.commands] + [f"--- note: {n}" for n in item.notes]
    return lines


def write(plans: list, folder: Path) -> list:
    """Each file of each plan under `folder`, in its OS's encoding; the paths written."""
    folder.mkdir(parents=True, exist_ok=True)
    paths = []
    for item in plans:
        for name, text in item.files:
            (folder / name).write_bytes(encode(name, text))
            paths.append(folder / name)
    return paths
