"""The dispatch block's spend keys, saver and pace, as tasks/dispatch_config.py parses them."""

from datetime import datetime
from typing import NamedTuple, Optional, Tuple


class Saver(NamedTuple):
    """dispatch.saver (absent: the saver is never on by itself and steps nothing down; ADR-0212): `weekly_share` turns the
    saver on by itself while the weekly usage window is at or over it (0: never by itself); `model` and `effort`, while it is on,
    replace the model and effort of a non-safety job pull request's pre-read and of its fix rounds ("": that one stays)."""
    weekly_share: float = 0.0
    model: str = ""
    effort: str = ""


class Pace(NamedTuple):
    """dispatch.pace (absent: the pace line shows while a current reading is kept and no step runs; tasks/dispatch_pace.py): `on` runs the steps against the
    plan line, `points` the plan's (time, share) points, straight between them (an even week when none falls in the window);
    `metering_until` and `metering_factor` a metering change inside the window: until that time each action counts `factor`
    against the windows; `target_usd` the project's weekly spend target that `dispatch pace` sets its spend against."""
    on: bool = False
    points: Tuple[Tuple[datetime, float], ...] = ()
    metering_until: Optional[datetime] = None
    metering_factor: float = 1.0
    target_usd: float = 0.0
