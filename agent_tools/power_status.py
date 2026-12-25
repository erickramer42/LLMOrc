"""Whether the machine runs on battery, read per OS; anything unreadable or unknown is not on battery (ADR-0174)."""

import subprocess
from pathlib import Path

POWER_SUPPLY = Path("/sys/class/power_supply")
MAINS = ("Mains", "USB", "USB_C", "USB_PD")


def windows_ac_line() -> int:
    """GetSystemPowerStatus's ACLineStatus: 0 offline, 1 online, 255 unknown."""
    import ctypes

    class Status(ctypes.Structure):
        _fields_ = [("ACLineStatus", ctypes.c_ubyte), ("BatteryFlag", ctypes.c_ubyte),
                    ("BatteryLifePercent", ctypes.c_ubyte), ("SystemStatusFlag", ctypes.c_ubyte),
                    ("BatteryLifeTime", ctypes.c_ulong), ("BatteryFullLifeTime", ctypes.c_ulong)]

    status = Status()
    if not ctypes.windll.kernel32.GetSystemPowerStatus(ctypes.byref(status)):
        return 255
    return status.ACLineStatus


def _text(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8").strip()
    except (OSError, UnicodeDecodeError):
        return ""


def linux(base: Path = POWER_SUPPLY) -> bool:
    """True when a battery discharges and no mains or USB supply is online."""
    try:
        supplies = sorted(base.iterdir())
    except OSError:
        return False
    online = any(_text(p / "type") in MAINS and _text(p / "online") == "1" for p in supplies)
    draining = any(_text(p / "type") == "Battery" and _text(p / "status") == "Discharging" for p in supplies)
    return draining and not online


def macos(run=subprocess.run) -> bool:
    try:
        out = run(["pmset", "-g", "batt"], capture_output=True, text=True, timeout=20).stdout or ""
    except (OSError, subprocess.SubprocessError):
        return False
    return "Battery Power" in out


def on_battery(os_name: str, ac_line=windows_ac_line, base: Path = POWER_SUPPLY, run=subprocess.run) -> bool:
    if os_name == "windows":
        try:
            return ac_line() == 0
        except (OSError, AttributeError):
            return False
    if os_name == "linux":
        return linux(base)
    if os_name == "macos":
        return macos(run)
    return False
