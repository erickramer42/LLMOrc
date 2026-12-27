"""A fake systemctl --user, crontab and launchctl held in memory, for the schedule_os tests."""

import plistlib
import subprocess
from pathlib import Path

NL, TAB = chr(10), chr(9)


def done(code=0, out="", err=""):
    return subprocess.CompletedProcess([], code, out, err)


class FakeOS:
    """systemd user timers (stem to enabled or disabled), one crontab (None for none) and launchd's disabled and
    loaded labels; a command on no tool in `have` is not found."""

    def __init__(self, have=("systemctl", "crontab", "launchctl", "flock")):
        self.have = set(have)
        self.units = {}
        self.cron = None
        self.disabled = set()
        self.loaded = set()
        self.calls = []

    def which(self, name):
        return "/usr/bin/" + name if name in self.have else None

    def snapshot(self):
        return dict(self.units), self.cron, set(self.disabled), set(self.loaded)

    def __call__(self, argv, input=None, **kw):
        self.calls.append(list(argv))
        tool = argv[0]
        if tool not in self.have:
            raise FileNotFoundError(tool)
        if tool == "systemctl":
            return self.systemctl(argv[2:])
        if tool == "crontab":
            return self.crontab(argv[1], input)
        return self.launchctl(argv[1:])

    def systemctl(self, args):
        verb = args[0]
        if verb == "list-unit-files":
            return done(0, "".join(f"{stem}.timer {state} enabled{NL}" for stem, state in sorted(self.units.items())))
        if verb in ("enable", "disable"):
            self.units[args[-1][:-len(".timer")]] = verb + "d"
        return done(0)

    def crontab(self, flag, text):
        if flag == "-l":
            return done(1, err="no crontab for user") if self.cron is None else done(0, self.cron)
        self.cron = text
        return done(0)

    def launchctl(self, args):
        verb, target = args[0], args[-1]
        label = target.rsplit("/", 1)[-1]
        if verb == "print-disabled":
            rows = "".join(f'{TAB}"{x}" => disabled{NL}' for x in sorted(self.disabled))
            return done(0, "disabled services = {" + NL + rows + "}" + NL)
        if verb == "enable":
            self.disabled.discard(label)
        elif verb == "disable":
            self.disabled.add(label)
        elif verb == "bootout":
            if label not in self.loaded:
                return done(3, err="Boot-out failed: 3: No such process")
            self.loaded.discard(label)
        elif verb == "bootstrap":
            label = plistlib.loads(Path(target).read_bytes())["Label"]
            if label in self.disabled:
                return done(119, err="Bootstrap failed: 119: Service is disabled")
            if label in self.loaded:
                return done(5, err="Bootstrap failed: 5: Input/output error")
            self.loaded.add(label)
        return done(0)
