"""A suggestion of model and effort for a queued item, read from the merged jobs of its area and size."""

from collections import Counter
from statistics import median
from typing import List, Optional, Tuple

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


APPLY_MIN = 3
MODEL_COST = ("haiku", "sonnet", "opus", "fable")
EFFORT_COST = ("low", "medium", "high", "xhigh", "max")


def _cost_rank(model: str, effort: str) -> Optional[tuple]:
    found = [i for i, name in enumerate(MODEL_COST) if name in model.lower()]
    if not found or effort not in EFFORT_COST:
        return None
    return found[0], EFFORT_COST.index(effort)


def costlier(model: str, effort: str, other_model: str, other_effort: str) -> bool:
    """Whether the first pair costs more than the second: a dearer model, or the same model at a higher effort; an unknown model never does."""
    a, b = _cost_rank(model, effort), _cost_rank(other_model, other_effort)
    return a is not None and b is not None and a > b


def basis(area: Optional[str], text: str, records: List[dict]) -> Optional[Tuple[str, str, str]]:
    """`(model, effort, basis)` the merged task jobs of the area and text size, none with a fault, most often used, when at least
    APPLY_MIN exist; the basis names their count and median cost. Else None."""
    if not area:
        return None
    size = size_of(text)
    past = [r for r in records if r["state"] == "merged" and r.get("kind", "task") == "task" and r.get("area") == area
            and not r.get("fault") and size_of(r.get("text", "")) == size]
    if len(past) < APPLY_MIN:
        return None
    (model, effort), count = Counter((r["model"], r["effort"]) for r in past).most_common(1)[0]
    cost = median(r.get("cost", 0.0) for r in past)
    return model, effort, f"{count} of {len(past)} merged {size} jobs in area {area} with no fault, median ${cost:.2f}"


def beside(model: str, effort: str, area: Optional[str], text: str, records: List[dict]) -> Optional[str]:
    """The line to print beside a hand tag that names a costlier pair than the basis suggests; the tag stands."""
    found = basis(area, text, records)
    if found and costlier(model, effort, found[0], found[1]):
        return f"suggestion (the tag stands): {found[0]} {found[1]}: {found[2]}"
    return None
