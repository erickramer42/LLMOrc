"""A suggestion of model and effort for a queued item, read from the merged jobs of its area and size; it never changes a tag."""

from collections import Counter
from statistics import median
from typing import List, Optional

from tasks import dispatch_queue

MIN_JOBS = 2
SIZES = ((200, "short"), (500, "medium"))


def size_of(text: str) -> str:
    for limit, name in SIZES:
        if len(text) < limit:
            return name
    return "long"


def suggest(item: dispatch_queue.Item, records: List[dict]) -> Optional[str]:
    """`<model> <effort>` the merged task jobs of the item's area and size most often used, with their count and median wall
    minutes, when at least MIN_JOBS of them exist and the pair differs from the tag; else None."""
    if not item.area:
        return None
    size = size_of(item.text)
    past = [r for r in records if r["state"] == "merged" and r.get("kind", "task") == "task" and r.get("area") == item.area
            and size_of(r.get("text", "")) == size]
    if len(past) < MIN_JOBS:
        return None
    (model, effort), count = Counter((r["model"], r["effort"]) for r in past).most_common(1)[0]
    if (model, effort) == (item.model, item.effort):
        return None
    wall = median(r.get("wall_min", 0.0) for r in past)
    return f"{model} {effort}: {count} of {len(past)} merged {size} jobs in area {item.area}, median {wall:.0f} min"
