"""A project's quiet hours (dispatch.quiet_hours): local windows in which no job starts and no running job's next build-slot claim is served."""

import re
from datetime import datetime, timedelta
from typing import Optional, Sequence, Tuple

Window = Tuple[int, int]
CLOCK = re.compile(r"(\d{2}):(\d{2})")
WINDOW = re.compile(r"\s*(\d{2}:\d{2})\s*-\s*(\d{2}:\d{2})\s*")


def _minutes(text: str) -> Optional[int]:
    found = CLOCK.fullmatch(text)
    if not found or int(found.group(1)) > 23 or int(found.group(2)) > 59:
        return None
    return int(found.group(1)) * 60 + int(found.group(2))


def parse_one(text) -> Optional[Window]:
    """One `HH:MM-HH:MM` as (start, end) minutes of the day, None when it is not a window: 24-hour clock, the end a different
    time than the start, an end before the start crossing midnight."""
    found = WINDOW.fullmatch(text) if isinstance(text, str) else None
    if not found:
        return None
    start, end = _minutes(found.group(1)), _minutes(found.group(2))
    return None if start is None or end is None or start == end else (start, end)


def clock(minutes: int) -> str:
    return f"{minutes // 60:02d}:{minutes % 60:02d}"


def text(window: Window) -> str:
    return f"{clock(window[0])}-{clock(window[1])}"


def _inside(window: Window, minute: int) -> bool:
    start, end = window
    return start <= minute < end if start < end else minute >= start or minute < end


def _end_of(window: Window, now: datetime) -> datetime:
    """The next time the window ends, for a `now` inside it."""
    end = now.replace(hour=window[1] // 60, minute=window[1] % 60, second=0, microsecond=0)
    return end if end > now else end + timedelta(days=1)


def active(windows: Sequence[Window], now: datetime) -> Optional[Window]:
    """The window `now` is inside, the one that ends last when several are, None outside them all."""
    minute = now.hour * 60 + now.minute
    inside = [w for w in windows if _inside(w, minute)]
    return max(inside, key=lambda w: _end_of(w, now)) if inside else None


def until(windows: Sequence[Window], now: datetime) -> Optional[datetime]:
    """When the quiet hours `now` is inside end, windows that meet or overlap counted as one stretch; None outside them."""
    found = active(windows, now)
    if found is None:
        return None
    end = _end_of(found, now)
    for _ in range(len(windows)):
        nxt = active(windows, end)
        if nxt is None:
            break
        end = _end_of(nxt, end)
    return end


def why(windows: Sequence[Window], now: datetime) -> Optional[str]:
    """What a start or a build claim says while quiet hours hold it, None outside them."""
    found = active(windows, now)
    stop = until(windows, now)
    if found is None or stop is None:
        return None
    return f"quiet hours {text(found)} (dispatch.quiet_hours) until {stop:%H:%M}"
