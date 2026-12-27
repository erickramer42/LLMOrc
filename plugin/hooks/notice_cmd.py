"""The command that shows one desktop notice off Windows: notify-send on Linux, osascript on macOS, none elsewhere (the caller's inbox line stands)."""

import shutil
from typing import Callable, List, Optional

APPLESCRIPT = ("on run argv\n display notification (item 2 of argv) with title (item 1 of argv)\nend run")


def argv(title: str, message: str, platform: str, which: Callable = shutil.which) -> Optional[List[str]]:
    """The argv that shows the notice, or None when this platform has no tool for it on PATH."""
    if platform.startswith("linux") and which("notify-send"):
        return ["notify-send", "--", title, message]
    if platform == "darwin" and which("osascript"):
        return ["osascript", "-e", APPLESCRIPT, title, message]
    return None
