"""A suggestion of model and effort for a queued item, read from the merged jobs of its area and size."""

from collections import Counter
from statistics import median
from typing import List, Optional, Tuple

from tasks import dispatch_cause, dispatch_queue, dispatch_state

MIN_JOBS = 2
SIZES = ((200, "short"), (500, "medium"))


def size_of(text: str) -> str:
    for limit, name in SIZES:
        if len(text) < limit:
            return name
    return "long"


def suggest(item: dispatch_queue.Item, records: List[dict]) -> Optional[str]:
    """The cheapest clean pair of the item's area and size (cheapest), unless the item is a safety one. With none, `<model>
    <effort>` the merged task jobs of that area and size most often used, with their count and median wall minutes, when at
    least MIN_JOBS of them exist. None when there is no pair or it is the tag's."""
    if not item.area:
        return None
    size = size_of(item.text)
    found = None if item.safety else cheapest(item.area, item.text, records)
    if found:
        model, effort, why = found
        return None if (model, effort) == (item.model, item.effort) else f"{model} {effort}: {why}"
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


FIX_MAX = 1


def _items(records: List[dict]) -> List[Tuple[dict, List[dict]]]:
    """Each item that merged: its task record and all its records (its fix rounds with it), the latest of them merged."""
    by_item: dict = {}
    for r in records:
        by_item.setdefault(r["item"], []).append(r)
    out = []
    for rows in by_item.values():
        task = next((r for r in rows if r.get("kind", "task") == "task"), None)
        if task and max(rows, key=lambda r: r["round"])["state"] == "merged":
            out.append((task, rows))
    return out


def _clean(rows: List[dict]) -> bool:
    """Whether the item ran no fix round but a conflict's, counted as the fix-round cap counts them."""
    others = [r for r in rows if r.get("start_cause") != dispatch_cause.CONFLICT]
    return not dispatch_state.fix_rounds_run(others, rows[0]["item"])


def cheapest(area: Optional[str], text: str, records: List[dict]) -> Optional[Tuple[str, str, str]]:
    """`(model, effort, basis)` of the pair with the lowest median job cost (all rounds of the item) among those with at least
    APPLY_MIN clean merges in the area and text size; a merge whose task rounds record no cost is not counted. Else None."""
    if not area:
        return None
    size = size_of(text)
    costs: dict = {}
    for task, rows in _items(records):
        if task.get("area") != area or size_of(task.get("text", "")) != size or not _clean(rows):
            continue
        if not sum(r.get("cost") or 0.0 for r in rows if r.get("kind", "task") == "task"):
            continue
        costs.setdefault((task["model"], task["effort"]), []).append(sum(r.get("cost") or 0.0 for r in rows))
    ranked = sorted((median(found), -len(found), pair) for pair, found in costs.items() if len(found) >= APPLY_MIN)
    if not ranked:
        return None
    cost, count, (model, effort) = ranked[0]
    return model, effort, f"cheapest clean pair in {size} jobs in area {area}: {-count} clean merges, median ${cost:.2f}"


def basis(area: Optional[str], text: str, records: List[dict], safety: bool = False) -> Optional[Tuple[str, str, str]]:
    """The cheapest clean pair (cheapest), unless the item is a safety one. With none, `(model, effort, basis)` of the items of
    the area and text size that merged with no fault and at most FIX_MAX fix rounds, most often used, when at least APPLY_MIN
    exist; the basis names their count and median cost with the fix rounds. Else None."""
    if not area:
        return None
    found = None if safety else cheapest(area, text, records)
    if found:
        return found
    size = size_of(text)
    past = [(t, rows) for t, rows in _items(records) if t.get("area") == area and size_of(t.get("text", "")) == size
            and not any(r.get("fault") for r in rows) and sum(1 for r in rows if r.get("kind") == "fix") <= FIX_MAX]
    if len(past) < APPLY_MIN:
        return None
    (model, effort), count = Counter((t["model"], t["effort"]) for t, _ in past).most_common(1)[0]
    cost = median(sum(r.get("cost", 0.0) for r in rows) for _, rows in past)
    return model, effort, (f"{count} of {len(past)} merged {size} jobs in area {area} with no fault and at most {FIX_MAX} fix round, "
                           f"median ${cost:.2f} with fix rounds")


def beside(model: str, effort: str, area: Optional[str], text: str, records: List[dict], safety: bool = False) -> Optional[str]:
    """The line to print beside a hand tag that names a costlier pair than the basis suggests; the tag stands."""
    found = basis(area, text, records, safety)
    if found and costlier(model, effort, found[0], found[1]):
        return f"suggestion (the tag stands): {found[0]} {found[1]}: {found[2]}"
    return None
