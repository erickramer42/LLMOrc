"""Creation flags that keep a background child's console children from opening their own windows."""

import os
import subprocess


def flags(new_group: bool = False, breakaway: bool = False) -> int:
    if os.name != "nt":
        return 0
    return (subprocess.CREATE_NO_WINDOW | (subprocess.CREATE_NEW_PROCESS_GROUP if new_group else 0)
            | (getattr(subprocess, "CREATE_BREAKAWAY_FROM_JOB", 0x01000000) if breakaway else 0))
