"""coordination.restart, the block that turns a coordinator's save and restart on (ADR-0206); absent, nothing runs."""

from typing import NamedTuple, Optional

RECORD_ENV = "LLMORCH_COORD_RECORD"
COUNTS = (("context_tokens", 150_000, 1), ("idle_s", 60, 0), ("input_idle_s", 120, 0), ("max_retries", 6, 0),
          ("max_asks", 2, 1), ("max_per_day", 3, 0), ("min_turns", 20, 0), ("max_reasks", 3, 0),
          ("batch_now_hold_min", 10, 1), ("focus_idle_s", 30, 0), ("typing_poll_s", 20, 1))


class RestartConfig(NamedTuple):
    """The size a coordinator restarts past (context_tokens, a token count, not a share of the window), the start file
    the fresh session opens with, and the waits and caps of ADR-0206; the restart runs at any hour. batch_now_hold_min
    is the minutes a held notifier line of a kind in notify.batch_now waits before it goes to the old session.
    focus_idle_s is the input wait while the coordinator's own terminal window has the focus (input_idle_s stays the
    machine-wide wait where the window cannot be read), and typing_poll_s the seconds between the detached run's reads
    after a refusal for typing."""
    context_tokens: int = 150_000
    start_file: Optional[str] = None
    idle_s: int = 60
    input_idle_s: int = 120
    max_retries: int = 6
    max_asks: int = 2
    max_per_day: int = 3
    min_turns: int = 20
    max_reasks: int = 3
    batch_now_hold_min: int = 10
    focus_idle_s: int = 30
    typing_poll_s: int = 20


def _error(text: str) -> Exception:
    from tasks.projects import ProjectError

    return ProjectError(text)


def parse(value, name: str) -> Optional[RestartConfig]:
    """The block, None when absent; raises ProjectError naming the fix for a value that is not one."""
    if value is None:
        return None
    keys = ("start_file", *(k for k, _, _ in COUNTS))
    if not isinstance(value, dict) or set(value) - set(keys):
        raise _error(f"project {name!r}: coordination.restart takes an object of {', '.join(keys)}, each optional")
    out = {}
    for key, default, least in COUNTS:
        found = value.get(key, default)
        if isinstance(found, bool) or not isinstance(found, int) or found < least:
            raise _error(f"project {name!r}: coordination.restart.{key} takes a whole number, {least} or more "
                         f"(default {default})")
        out[key] = found
    start = value.get("start_file")
    if start is not None and (not isinstance(start, str) or not start.strip()):
        raise _error(f"project {name!r}: coordination.restart.start_file takes the path of the fresh session's start text")
    return RestartConfig(start_file=start, **out)
