"""One os.replace for a record write, retried while Windows refuses it because a reader holds the target open."""

import os
import time
from pathlib import Path
from typing import Callable, Optional, Union

WAIT_S = 1.0
PAUSE_S = 0.05


def replace(source: Union[str, Path], target: Union[str, Path], wait_s: Optional[float] = None,
            sleep: Callable[[float], None] = time.sleep) -> None:
    """`source` moved over `target`; a PermissionError is tried again for `wait_s` (WAIT_S by default), then raised as it came."""
    deadline = time.monotonic() + (WAIT_S if wait_s is None else wait_s)
    while True:
        try:
            os.replace(source, target)
            return
        except PermissionError:
            if time.monotonic() > deadline:
                raise
            sleep(PAUSE_S)
