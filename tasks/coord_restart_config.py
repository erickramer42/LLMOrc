"""coordination.restart, the block that turns a coordinator's save and restart on (ADR-0206); absent, nothing runs."""

from typing import NamedTuple, Optional

COUNTS = (("context_tokens", 150_000, 1), ("idle_s", 300, 0), ("input_idle_s", 600, 0), ("max_retries", 6, 0),
          ("max_asks", 2, 1), ("max_per_day", 3, 0), ("min_turns", 20, 0))


class RestartConfig(NamedTuple):
    """The size a coordinator restarts past (context_tokens, a token count, not a share of the window), the quiet window
    (local "HH:MM-HH:MM" ranges, kept as written: one that is unset or does not parse refuses the restart when read), the
    start file the fresh session opens with, and the waits and caps of ADR-0206."""
    context_tokens: int = 150_000
    quiet: object = None
    start_file: Optional[str] = None
    idle_s: int = 300
    input_idle_s: int = 600
    max_retries: int = 6
    max_asks: int = 2
    max_per_day: int = 3
    min_turns: int = 20


def _error(text: str) -> Exception:
    from tasks.projects import ProjectError

    return ProjectError(text)


def parse(value, name: str) -> Optional[RestartConfig]:
    """The block, None when absent; raises ProjectError naming the fix for a value that is not one."""
    if value is None:
        return None
    keys = ("quiet", "start_file", *(k for k, _, _ in COUNTS))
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
    return RestartConfig(quiet=value.get("quiet"), start_file=start, **out)
