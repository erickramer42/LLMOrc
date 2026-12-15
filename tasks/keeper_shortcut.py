"""The shortcut that starts Lumo through the keeper's launch, so a manual restart keeps its debug port (ADR-0089)."""

import os
import subprocess
import sys
from pathlib import Path
from typing import Callable, Optional

from tasks.services_install import RUN_TASKS

SHELL_TIMEOUT_S = 60
WINDOWS = os.name == "nt"


def _quote(text: str) -> str:
    return "'" + text.replace("'", "''") + "'"


def script(link: Path, python: str, config: Optional[str], exe: str) -> str:
    """The PowerShell that writes the shortcut: conhost --headless runs `lumo-keeper launch`, which sets the port only for the app it starts."""
    arguments = ["--headless", python, str(RUN_TASKS), "lumo-keeper", "launch"] + (["--config", config] if config else [])
    return "; ".join([
        "$s = (New-Object -ComObject WScript.Shell).CreateShortcut(" + _quote(str(link)) + ")",
        "$s.TargetPath = 'conhost.exe'",
        "$s.Arguments = " + _quote(subprocess.list2cmdline(arguments)),
        "$s.WindowStyle = 7",
        "$s.IconLocation = " + _quote(exe + ",0"),
        "$s.Description = 'Lumo with a loopback debug port, for the keeper'",
        "$s.Save()"])


def create(shortcut: str, exe: str, config: Optional[str], dry_run: bool, python: str = sys.executable,
           run: Callable = subprocess.run) -> dict:
    """Writes the shortcut (or, dry, only reports the script); a failure is returned, not raised."""
    link = Path(os.path.expandvars(shortcut))
    text = script(link, python, config, str(Path(os.path.expandvars(exe))))
    out = {"shortcut": str(link), "script": text}
    if dry_run:
        return dict(out, created=False)
    if not WINDOWS:
        return dict(out, created=False, why="a shortcut is made on Windows only")
    link.parent.mkdir(parents=True, exist_ok=True)
    try:
        got = run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", text],
                  capture_output=True, text=True, timeout=SHELL_TIMEOUT_S)
    except (OSError, subprocess.SubprocessError) as exc:
        return dict(out, created=False, why=type(exc).__name__)
    return dict(out, created=got.returncode == 0, **({"why": (got.stderr or got.stdout).strip()[:200]} if got.returncode else {}))
