"""One job as each OS schedules it, registered only on --apply, and each OS's registered jobs read, set and rerun (ADR-0174)."""

import csv
import io
import os
import plistlib
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Dict, List, Optional

OSES = ("windows", "linux", "macos")
BOM = b"\xff\xfe"
XML_NOTE = ("save the XML as UTF-16 LE with a BOM (--out writes it so); a file saved by hand with text after the closing "
            "Task tag fails to register")
NAME_KEY = "X-Llmorch-Name"
MARK = "# llmorch-job: "
LABEL = "com.llmorch."
TIMEOUT_S = 60
NO_BUS = ("failed to connect to bus", "no medium found")
WEEKDAYS = {"MON": ("Monday", "Mon", 1), "TUE": ("Tuesday", "Tue", 2), "WED": ("Wednesday", "Wed", 3),
            "THU": ("Thursday", "Thu", 4), "FRI": ("Friday", "Fri", 5), "SAT": ("Saturday", "Sat", 6),
            "SUN": ("Sunday", "Sun", 0)}
ENV_VARS = ("LLMORC_GH_TOKEN", "LLMORCH_PROJECTS_FILE", "LLMORCH_RECORDS_DIR")
PLIST_VARS = ("PATH", "LLMORCH_PROJECTS_FILE", "LLMORCH_RECORDS_DIR")
ENV_FILE = ".config/llmorch/env"
UNIT_ENV = f"EnvironmentFile=-%h/{ENV_FILE}\n"
CRON_ENV = f'set -a; [ -r "$HOME/{ENV_FILE}" ] && . "$HOME/{ENV_FILE}"; set +a; '
CRON_COMMAND = re.compile(r"^(?:@\w+|(?:\S+\s+){5})\s*(?:sleep \d+ && )?(.*?)\s*" + re.escape(MARK))
ENV_LINE = re.compile(r"^([A-Za-z_][A-Za-z0-9_]*)=(.*)$")


class ScheduleError(Exception):
    """A job cannot be registered, read or set; the message names the fix."""


def env_path(home: Optional[Path] = None) -> Path:
    """The env file a scheduled job reads off Windows: its PATH and llmorch variables, captured at register."""
    return Path(home or Path.home()) / ENV_FILE


def read_env(home: Optional[Path] = None) -> Dict[str, str]:
    """The env file's variables; empty when there is none or it cannot be read."""
    try:
        text = env_path(home).read_text(encoding="utf-8")
    except (OSError, ValueError):
        return {}
    out = {}
    for line in text.splitlines():
        found = ENV_LINE.match(line.strip())
        if found:
            value = found.group(2)
            out[found.group(1)] = value[1:-1] if len(value) >= 2 and value[0] == value[-1] and value[0] in "'\"" else value
    return out


def captured_env(environ: Optional[dict] = None) -> Dict[str, str]:
    """PATH and each of ENV_VARS that is set and not blank in `environ` (this process's environment by default)."""
    src = os.environ if environ is None else environ
    return {k: src[k] for k in ("PATH", *ENV_VARS) if src.get(k, "").strip()}


def write_env(home: Optional[Path] = None, environ: Optional[dict] = None) -> Path:
    """Writes the env file, mode 600: the file's variables with the captured ones over them, so a register from a shell
    without the token keeps a stored one; a value holding a quote or a line break is refused."""
    found = {**read_env(home), **captured_env(environ)}
    bad = [k for k, v in found.items() if "'" in v or "\n" in v or "\r" in v]
    if bad:
        raise ScheduleError(f"{', '.join(bad)} holds a single quote or a line break, which the env file cannot carry: "
                            "set it without one, then rerun")
    path = env_path(home)
    path.parent.mkdir(parents=True, exist_ok=True)
    handle = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(handle, "w", encoding="utf-8", newline="\n") as f:
        f.write("".join(f"{k}='{v}'\n" for k, v in found.items()))
    os.chmod(path, 0o600)
    return path


def stored_token(name: str = "LLMORC_GH_TOKEN", home: Optional[Path] = None) -> str:
    """The token register stored in the env file off Windows; "" on Windows or when none is stored."""
    return "" if os.name == "nt" else read_env(home).get(name, "").strip()


@dataclass
class Plan:
    files: list = field(default_factory=list)
    commands: list = field(default_factory=list)
    notes: list = field(default_factory=list)
    job: str = ""
    unit: str = ""
    cron: str = ""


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


def xml_file(name: str) -> str:
    return f"{name.replace(' ', '_')}.xml"


def windows(name: str, argv: list, at: Optional[str], folder: Path, every: Optional[int] = None,
            xml: Optional[str] = None, weekday: Optional[str] = None, logon: Optional[int] = None,
            oneshot: bool = False) -> Plan:
    """The task XML (a daily or weekly trigger, a logon trigger delayed `logon` minutes, or a logon and an
    install-time trigger repeating every `every` minutes) and its schtasks line; `xml` replaces the XML built here."""
    from tasks import services_install
    if xml is None:
        xml = (services_install.task_xml(argv, folder=folder, daily_at=at, weekday=weekday) if at else
               services_install.task_xml(argv, folder=folder, logon_delay=logon) if logon is not None else
               services_install.task_xml(argv, folder=folder, repeat=f"PT{every}M"))
    file = xml_file(name)
    return Plan([(file, xml)], [subprocess.list2cmdline(["schtasks", "/Create", "/F", "/TN", name, "/XML", file])],
                [XML_NOTE], job=name, unit=name)


def linux(name: str, argv: list, at: Optional[str], folder: Path, minutes: int = 180, every: Optional[int] = None,
          weekday: Optional[str] = None, logon: Optional[int] = None, oneshot: bool = False) -> Plan:
    """A user service and its timer: a oneshot run daily at `at` (on `weekday` alone when set) or `logon` minutes
    after the user's manager starts, or a run at the timer's start (logon or enable) and every `every` minutes after
    the last start or exit, restarted on failure unless `oneshot` (one pass that exits); with the crontab line that
    does the same."""
    unit, cwd, command = slug(name), folder.as_posix(), shlex.join(argv)
    once = (f"[Unit]\nDescription={name}\n\n[Service]\nType=oneshot\nWorkingDirectory={cwd}\n{UNIT_ENV}"
            f"ExecStart={command}\nTimeoutStartSec={minutes}min\n")
    if every:
        service = once if oneshot else (f"[Unit]\nDescription={name}\n\n[Service]\nType=simple\nWorkingDirectory={cwd}\n"
                                        f"{UNIT_ENV}ExecStart={command}\nRestart=on-failure\nRestartSec=60\n")
        when = f"every {every} minutes"
        trigger = f"OnActiveSec=1s\nOnUnitActiveSec={every}min\nOnUnitInactiveSec={every}min\n"
        cron = f"*/{every} * * * * {CRON_ENV}cd {shlex.quote(cwd)} && flock -n /tmp/{unit}.lock {command} {MARK}{name}"
    elif logon is not None:
        service, when = once, f"{logon} minutes after logon"
        trigger = f"OnStartupSec={logon}min\n" if logon else "OnStartupSec=1s\n"
        cron = f"@reboot sleep {logon * 60} && {CRON_ENV}cd {shlex.quote(cwd)} && {command} {MARK}{name}"
    else:
        hour, minute = hour_minute(at)
        service = once
        day = WEEKDAYS[weekday] if weekday else None
        when = f"each {day[0]} at {at}" if day else f"daily at {at}"
        trigger = f"OnCalendar={day[1] + ' ' if day else ''}*-*-* {hour:02d}:{minute:02d}:00\nPersistent=true\n"
        cron = f"{minute} {hour} * * {day[2] if day else '*'} {CRON_ENV}cd {shlex.quote(cwd)} && {command} {MARK}{name}"
    timer = (f"[Unit]\nDescription={name} {when}\n{NAME_KEY}={name}\n\n[Timer]\n{trigger}Unit={unit}.service\n\n"
             f"[Install]\nWantedBy=timers.target\n")
    return Plan([(f"{unit}.service", service), (f"{unit}.timer", timer)],
                ["systemctl --user daemon-reload", f"systemctl --user enable --now {unit}.timer"],
                ["save both files under ~/.config/systemd/user/, then run the commands; a user timer runs while "
                 "the user is logged in unless `loginctl enable-linger $USER` is set",
                 f"the job reads PATH and the llmorch variables from ~/{ENV_FILE} (mode 600), which --apply writes "
                 "from this shell",
                 f"crontab fallback instead of the timer, one line for crontab -e: {cron}"], job=name, unit=unit, cron=cron)


def macos(name: str, argv: list, at: Optional[str], folder: Path, every: Optional[int] = None,
          weekday: Optional[str] = None, logon: Optional[int] = None, oneshot: bool = False) -> Plan:
    """A launch agent: daily at `at` (on `weekday` alone when set), at load (logon or bootstrap) for a logon job, or at
    load and every `every` minutes; launchd starts no second copy of a job that still runs."""
    label = LABEL + slug(name)
    body = {"Label": label, "ServiceDescription": name, "ProgramArguments": list(argv),
            "WorkingDirectory": folder.as_posix(),
            "StandardOutPath": f"/tmp/{slug(name)}.log", "StandardErrorPath": f"/tmp/{slug(name)}.log"}
    notes = ["save the plist under ~/Library/LaunchAgents/; launchd runs a job missed in sleep at the next wake",
             "--apply adds this shell's PATH and llmorch variables as EnvironmentVariables and stores the token in "
             f"~/{ENV_FILE} (mode 600)"]
    if every:
        body.update({"RunAtLoad": True, "StartInterval": every * 60})
    elif logon is not None:
        body["RunAtLoad"] = True
        notes.append("launchd has no start delay: the job runs at logon")
    else:
        hour, minute = hour_minute(at)
        body["StartCalendarInterval"] = ({"Weekday": WEEKDAYS[weekday][2]} if weekday else {}) | {"Hour": hour, "Minute": minute}
    file = f"{label}.plist"
    return Plan([(file, plistlib.dumps(body).decode("utf-8"))],
                [f"launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/{file}"], notes, job=name, unit=label)


def plan(os_name: str, name: str, argv: list, at: Optional[str], folder: Path, every: Optional[int] = None,
         weekday: Optional[str] = None, logon: Optional[int] = None, oneshot: bool = False) -> Plan:
    """The files and commands that schedule `argv` on one OS: daily at `at` (HH:MM, local; with `weekday`, one of
    WEEKDAYS, that day each week), `logon` minutes (0 to 59) after each logon, or with `every` from logon and every
    that many minutes (1 to 59); `oneshot` marks a repeating job as one pass that exits, never restarted on failure."""
    if os_name not in OSES:
        raise ValueError(f"--os takes one of {', '.join(OSES)}")
    if (sum(x is not None for x in (at, every, logon)) != 1 or (every is not None and not 1 <= every <= 59)
            or (logon is not None and not 0 <= logon <= 59)):
        raise ValueError("a job takes a daily time, a repeat of 1 to 59 minutes or a logon delay of 0 to 59 minutes, "
                         "one of the three")
    if weekday is not None and (at is None or weekday not in WEEKDAYS):
        raise ValueError(f"a weekday goes with a time and is one of {', '.join(WEEKDAYS)}")
    return {"windows": windows, "linux": linux, "macos": macos}[os_name](
        name, argv, at, folder, every=every, weekday=weekday, logon=logon, oneshot=oneshot)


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


def _call(run: Callable, argv: List[str], text_in: Optional[str] = None) -> tuple:
    """(exit status, stdout, stderr or stdout cut short) of one command; a command that cannot start is status 1."""
    extra = {} if text_in is None else {"input": text_in}
    try:
        done = run(argv, capture_output=True, text=True, timeout=TIMEOUT_S, **extra)
    except (OSError, subprocess.SubprocessError) as exc:
        return 1, "", f"{argv[0]} could not run: {type(exc).__name__}"
    return done.returncode, done.stdout or "", (done.stderr or done.stdout or "").strip()[:200]


def _uid(uid: Optional[int]) -> int:
    return uid if uid is not None else getattr(os, "getuid", lambda: 0)()


def unit_dir(home: Path) -> Path:
    return home / ".config" / "systemd" / "user"


def agents_dir(home: Path) -> Path:
    return home / "Library" / "LaunchAgents"


def merge_cron(table: str, plans: list) -> str:
    """The crontab with each plan's line in place of the line of the same job, the rest kept as it was."""
    names = {p.job for p in plans}
    kept = [line for line in table.splitlines() if cron_name(line) not in names]
    return "\n".join(kept + [p.cron for p in plans]) + "\n"


def cron_name(line: str) -> Optional[str]:
    return line.rsplit(MARK, 1)[1].strip() if MARK in line else None


def read_cron(run: Callable) -> str:
    code, out, err = _call(run, ["crontab", "-l"])
    if code and "no crontab" not in err.lower():
        raise ScheduleError(f"crontab -l failed: {err}")
    return "" if code else out


def with_env(plist: str, env: Dict[str, str]) -> str:
    """The plist text with PLIST_VARS from `env` as its EnvironmentVariables; the token stays in the env file."""
    body = plistlib.loads(plist.encode("utf-8"))
    chosen = {k: env[k] for k in PLIST_VARS if k in env}
    if chosen:
        body["EnvironmentVariables"] = chosen
    return plistlib.dumps(body).decode("utf-8")


def register(plans: list, os_name: str, run: Callable = subprocess.run, home: Optional[Path] = None,
             which: Callable = shutil.which, uid: Optional[int] = None, environ: Optional[dict] = None) -> List[str]:
    """Registers each plan on `os_name`, which must be this OS: Windows through schtasks from a UTF-16 file; Linux
    as systemd user units enabled now, or the crontab lines when systemctl is not on PATH; macOS as launch agents
    bootstrapped now. Off Windows it first writes the env file from `environ` (this process's by default), which the
    units and crontab lines read and the plists carry PATH from. The output lines; a failure is raised after the rest ran."""
    home = Path(home or Path.home())
    lines: List[str] = []
    failed: List[str] = []
    if os_name in ("linux", "macos"):
        write_env(home, environ)
        env = read_env(home)

    def step(argv: List[str], what: str, text_in: Optional[str] = None, quiet: bool = False) -> bool:
        code, out, err = _call(run, argv, text_in)
        lines.extend(out.strip().splitlines())
        if code and not quiet:
            failed.append(f"{what}: {err}")
        return not code

    if os_name == "windows":
        with tempfile.TemporaryDirectory() as scratch:
            for item in plans:
                for name, text in item.files:
                    (Path(scratch) / name).write_bytes(encode(name, text))
                xml = str(Path(scratch) / item.files[0][0])
                step(["schtasks", "/Create", "/F", "/TN", item.job, "/XML", xml], item.job)
    elif os_name == "linux" and which("systemctl"):
        dest = unit_dir(home)
        dest.mkdir(parents=True, exist_ok=True)
        for item in plans:
            for name, text in item.files:
                (dest / name).write_text(text, encoding="utf-8")
        if step(["systemctl", "--user", "daemon-reload"], "daemon-reload"):
            for item in plans:
                step(["systemctl", "--user", "enable", "--now", f"{item.unit}.timer"], item.job)
    elif os_name == "linux" and which("crontab"):
        if not which("flock") and any(" flock -n " in p.cron for p in plans):
            raise ScheduleError("the crontab lines run under flock, which is not on PATH: install util-linux (flock), "
                                "or register the jobs by hand without it")
        step(["crontab", "-"], "crontab", merge_cron(read_cron(run), plans))
    elif os_name == "linux":
        raise ScheduleError("neither systemctl nor crontab is on PATH: register the jobs above by hand")
    elif os_name == "macos":
        dest, domain = agents_dir(home), f"gui/{_uid(uid)}"
        dest.mkdir(parents=True, exist_ok=True)
        for item in plans:
            name, text = item.files[0]
            (dest / name).write_text(with_env(text, env), encoding="utf-8")
            step(["launchctl", "bootout", f"{domain}/{item.unit}"], item.job, quiet=True)
            step(["launchctl", "bootstrap", domain, str(dest / name)], item.job)
    else:
        raise ScheduleError(f"no scheduler for {os_name!r}: one of {', '.join(OSES)}")
    if failed:
        raise ScheduleError("registering failed for " + "; ".join(failed))
    return lines


def check_apply(os_name: str) -> None:
    """--apply registers on this OS alone: a plan printed for another OS is for its own machine."""
    if os_name != current_os():
        raise ScheduleError(f"--apply registers on this machine ({current_os()}) only; the {os_name} plan is printed "
                            "for that machine: drop --apply, or run it there")


class Scheduler:
    """The OS's registered jobs: each job's name and whether it is enabled, a way to set that, and a run now."""

    def tasks(self) -> Dict[str, bool]:
        raise NotImplementedError

    def set_enabled(self, name: str, enabled: bool) -> None:
        raise NotImplementedError

    def rerun(self, name: str) -> None:
        raise ScheduleError(f"{type(self).__name__} cannot run {name!r} now")


class NoScheduler(Scheduler):
    def __init__(self, why: str = "no scheduler here: neither systemctl nor crontab is on PATH"):
        self.why = why

    def tasks(self) -> Dict[str, bool]:
        raise ScheduleError(self.why)

    def set_enabled(self, name: str, enabled: bool) -> None:
        self.tasks()

    def rerun(self, name: str) -> None:
        self.tasks()


class Schtasks(Scheduler):
    """Windows scheduled tasks through schtasks, in the root folder."""

    def __init__(self, run: Callable = subprocess.run):
        self.run = run

    def _call(self, *argv: str) -> str:
        code, out, err = _call(self.run, ["schtasks", *argv])
        if code:
            raise ScheduleError(f"schtasks {' '.join(argv[:3])} failed: {err}")
        return out

    def tasks(self) -> Dict[str, bool]:
        """Task name to enabled, for the root-folder tasks; a task with several triggers lists once, enabled unless every row says Disabled."""
        out: Dict[str, bool] = {}
        for row in csv.reader(io.StringIO(self._call("/Query", "/FO", "CSV", "/NH"))):
            if len(row) < 3 or not row[0].startswith("\\") or "\\" in row[0][1:]:
                continue
            name, off = row[0][1:], row[-1].strip().lower() == "disabled"
            out[name] = out.get(name, False) or not off
        return out

    def set_enabled(self, name: str, enabled: bool) -> None:
        self._call("/Change", "/TN", name, "/ENABLE" if enabled else "/DISABLE")

    def rerun(self, name: str) -> None:
        """Ends the task's run, if any, and runs it again."""
        _call(self.run, ["schtasks", "/End", "/TN", name])
        self._call("/Run", "/TN", name)


class Systemd(Scheduler):
    """systemd user timers: a timer's name is its X-Llmorch-Name line, else its unit name; enabled is its unit-file state."""

    def __init__(self, run: Callable = subprocess.run, home: Optional[Path] = None):
        self.run, self.home, self.units = run, Path(home or Path.home()), {}

    def _call(self, *argv: str) -> str:
        code, out, err = _call(self.run, ["systemctl", "--user", *argv])
        if code:
            raise ScheduleError(f"systemctl --user {' '.join(argv[:2])} failed: {err}")
        return out

    def _name(self, stem: str) -> str:
        try:
            text = (unit_dir(self.home) / f"{stem}.timer").read_text(encoding="utf-8")
        except OSError:
            return stem
        found = re.search(rf"^{NAME_KEY}=(.+)$", text, re.M)
        return found.group(1).strip() if found else stem

    def tasks(self) -> Dict[str, bool]:
        """Timer name to enabled; no user manager to talk to (no bus) is no timers, since none can run."""
        code, out, err = _call(self.run, ["systemctl", "--user", "list-unit-files", "--type=timer", "--no-legend"])
        if code and any(n in err.lower() for n in NO_BUS):
            return {}
        if code:
            raise ScheduleError(f"systemctl --user list-unit-files failed: {err}")
        found: Dict[str, bool] = {}
        for line in out.splitlines():
            parts = line.split()
            if len(parts) >= 2 and parts[0].endswith(".timer"):
                stem = parts[0][:-len(".timer")]
                name = self._name(stem)
                self.units[name] = stem
                found[name] = parts[1] in ("enabled", "enabled-runtime")
        return found

    def _unit(self, name: str) -> str:
        if name not in self.units:
            self.tasks()
        if name in self.units:
            return self.units[name]
        if slug(name) in self.units.values():
            return slug(name)
        raise ScheduleError(f"no systemd user timer is named {name!r}")

    def set_enabled(self, name: str, enabled: bool) -> None:
        self._call("enable" if enabled else "disable", "--now", f"{self._unit(name)}.timer")

    def rerun(self, name: str) -> None:
        self._call("restart", f"{self._unit(name)}.service")


class Crontab(Scheduler):
    """The user's crontab lines that end in the llmorch-job mark; a disabled one is the same line behind a `#`."""

    def __init__(self, run: Callable = subprocess.run, spawn: Callable = subprocess.Popen):
        self.run, self.spawn = run, spawn

    def tasks(self) -> Dict[str, bool]:
        found: Dict[str, bool] = {}
        for line in read_cron(self.run).splitlines():
            name = cron_name(line)
            if name:
                found[name] = not line.startswith("#")
        return found

    def set_enabled(self, name: str, enabled: bool) -> None:
        lines, hit = [], False
        for line in read_cron(self.run).splitlines():
            if cron_name(line) == name:
                hit = True
                off = line.startswith("#")
                line = line[1:] if enabled and off else line if enabled or off else "#" + line
            lines.append(line)
        if not hit:
            raise ScheduleError(f"no crontab line is marked {name!r}")
        code, _, err = _call(self.run, ["crontab", "-"], "\n".join(lines) + "\n")
        if code:
            raise ScheduleError(f"crontab - failed: {err}")

    def rerun(self, name: str) -> None:
        for line in read_cron(self.run).splitlines():
            if cron_name(line) == name:
                found = CRON_COMMAND.match(line.lstrip("#").strip())
                if not found:
                    raise ScheduleError(f"the crontab line of {name!r} has no command to run: run it by hand")
                try:
                    self.spawn(["sh", "-c", found.group(1)], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                               stderr=subprocess.DEVNULL, start_new_session=True)
                except OSError as exc:
                    raise ScheduleError(f"cannot run {name!r} from its crontab line: {exc}") from None
                return
        raise ScheduleError(f"cron has no run now for {name!r}: no crontab line is marked with it")


class Launchd(Scheduler):
    """Launch agents under ~/Library/LaunchAgents: a job's name is its ServiceDescription, else its label; disabled is
    launchctl's disabled list, and setting it also boots the job out or in so the change holds at once."""

    def __init__(self, run: Callable = subprocess.run, home: Optional[Path] = None, uid: Optional[int] = None):
        self.run, self.home, self.domain, self.jobs = run, Path(home or Path.home()), f"gui/{_uid(uid)}", {}

    def _call(self, *argv: str, quiet: bool = False) -> str:
        code, out, err = _call(self.run, ["launchctl", *argv])
        if code and not quiet:
            raise ScheduleError(f"launchctl {' '.join(argv[:2])} failed: {err}")
        return out

    def disabled(self) -> set:
        out = self._call("print-disabled", self.domain)
        return {m.group(1) for m in re.finditer(r'"([^"]+)"\s*=>\s*(?:disabled|true)', out)}

    def tasks(self) -> Dict[str, bool]:
        off, found = self.disabled(), {}
        for path in sorted(agents_dir(self.home).glob("*.plist")):
            try:
                body = plistlib.loads(path.read_bytes())
            except (OSError, ValueError, plistlib.InvalidFileException):
                continue
            label = body.get("Label") if isinstance(body, dict) else None
            if isinstance(label, str):
                name = body.get("ServiceDescription") or label
                self.jobs[name] = (label, path)
                found[name] = label not in off
        return found

    def _job(self, name: str) -> tuple:
        if name not in self.jobs:
            self.tasks()
        if name in self.jobs:
            return self.jobs[name]
        found = [job for job in self.jobs.values() if job[0] in (name, LABEL + slug(name))]
        if found:
            return found[0]
        raise ScheduleError(f"no launch agent is named {name!r}")

    def set_enabled(self, name: str, enabled: bool) -> None:
        label, path = self._job(name)
        target = f"{self.domain}/{label}"
        if enabled:
            self._call("enable", target)
            self._call("bootout", target, quiet=True)
            self._call("bootstrap", self.domain, str(path))
        else:
            self._call("disable", target)
            self._call("bootout", target, quiet=True)

    def rerun(self, name: str) -> None:
        self._call("kickstart", "-k", f"{self.domain}/{self._job(name)[0]}")


class Combined(Scheduler):
    """Several backends as one: the jobs of each, and a set or run sent to the backend that holds the job."""

    def __init__(self, parts: List[Scheduler]):
        self.parts, self.owner = parts, {}

    def tasks(self) -> Dict[str, bool]:
        found: Dict[str, bool] = {}
        for part in self.parts:
            for name, on in part.tasks().items():
                self.owner.setdefault(name, part)
                found.setdefault(name, on)
        return found

    def _part(self, name: str) -> Scheduler:
        if name not in self.owner:
            self.tasks()
        for key in (name, slug(name)):
            if key in self.owner:
                return self.owner[key]
        raise ScheduleError(f"no scheduled job is named {name!r}")

    def set_enabled(self, name: str, enabled: bool) -> None:
        self._part(name).set_enabled(name, enabled)

    def rerun(self, name: str) -> None:
        self._part(name).rerun(name)


def default_scheduler(os_name: Optional[str] = None, run: Callable = subprocess.run, which: Optional[Callable] = None,
                      home: Optional[Path] = None) -> Scheduler:
    """This OS's backend: schtasks on Windows, launchd on macOS, systemd user timers and the crontab on Linux (each
    when its command is on PATH)."""
    os_name, which = os_name or current_os(), which or shutil.which
    if os_name == "windows":
        return Schtasks(run)
    if os_name == "macos":
        return Launchd(run, home)
    parts = ([Systemd(run, home)] if which("systemctl") else []) + ([Crontab(run)] if which("crontab") else [])
    return Combined(parts) if parts else NoScheduler()
