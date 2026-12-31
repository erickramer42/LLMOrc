"""A dispatch job's build-slot claim waits out its project's quiet hours (`dispatch.quiet_hours`); a run that is no job is never held."""

import os
import time
from datetime import datetime
from typing import Callable

from agent_tools import test_lock
from tasks import dispatch_config, dispatch_quiet
from tasks.pr_github import JOB_VAR


class Quiet:
    """The quiet windows of the job's project: whether one holds now, and the wait that ends with it."""

    def __init__(self, windows, clock: Callable[[], datetime] = datetime.now, sleep=None):
        self.windows = tuple(windows)
        self.clock = clock
        self.sleep = sleep

    def active(self) -> bool:
        return dispatch_quiet.active(self.windows, self.clock()) is not None

    def wait(self, say, environ: dict | None = None) -> None:
        """Holds the run, with no place in any line, until the window ends: one line says why, and each poll reports the wait so the
        dispatcher counts the time as waiting and not as the call's work."""
        said = False
        while (why := dispatch_quiet.why(self.windows, self.clock())) is not None:
            if not said:
                say(f"turn: {why}: this job's build waits for its slot claim until then (its running work is not stopped)")
                said = True
            test_lock.report_wait("quiet", os.environ if environ is None else environ)
            (self.sleep or time.sleep)(test_lock.POLL_S)


def of(proj, environ: dict | None = None, clock: Callable[[], datetime] = datetime.now, sleep=None) -> Quiet | None:
    """The quiet hours a dispatch job of the project keeps, None for a run outside a job, a project with no dispatcher or no
    quiet hours, or a dispatch block that cannot be read (the build is not held for a config that is broken)."""
    env = os.environ if environ is None else environ
    if not env.get(JOB_VAR, "").strip() or proj is None:
        return None
    try:
        windows = dispatch_config.load(proj.name).quiet_hours
    except (dispatch_config.DispatchError, OSError, ValueError, KeyError):
        return None
    return Quiet(windows, clock, sleep) if windows else None
