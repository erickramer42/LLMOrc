"""The finding numbers the board gives a large_diff_read answer's items (ADR-0205)."""

from typing import List

from tasks import kinds


def _free_numbers(task: dict, items: list):
    """The finding numbers, lowest first, that no earlier attempt's outcome
    and no item of this answer holds: what the board gives an item that
    gives no number, or reuses one for another finding."""
    used = {o["finding"] for a in task["attempts"] for o in a["outcomes"] if isinstance(o["finding"], int)}
    used |= {i["finding"] for i in items if isinstance(i, dict) and isinstance(i.get("finding"), int)}
    return (n for n in range(kinds.MAX_FINDINGS) if n not in used)


def _given_numbers(task: dict, items: list, settled: dict) -> List[tuple]:
    """The numbers the board gave items that were rejected, that never
    passed and that no item of this answer holds, lowest first: each as
    (number, the number the item was sent under, its place in the answer),
    from the latest attempt that gave it."""
    held = {i["finding"] for i in items if isinstance(i, dict) and isinstance(i.get("finding"), int)}
    given = {}
    for attempt in task["attempts"]:
        sent = attempt["items"] if isinstance(attempt["items"], list) else []
        for place, o in enumerate(attempt["outcomes"]):
            if (o.get("numbered") and o["outcome"] == "rejected" and place < len(sent)
                    and isinstance(sent[place], dict)):
                given[o["finding"]] = (sent[place].get("finding"), place)
    return [(n, *given[n]) for n in sorted(given) if n not in settled and n not in held]


def _take(item: dict, sent, place: int, held: tuple, given: List[tuple], free):
    """The number for an item the board numbers, sent under `sent` (None
    for no number) at `place`: when it is a passed finding or an earlier
    item of this answer sent again (held: those items by number), that
    number, so it stands as it was; when it is the retry of a rejected
    item the board numbered (sent under the same number, or both with
    none), that item's number, the one at its place first, which is taken
    out of `given`; else the lowest free number, or None when none is
    left."""
    for numbers in held:
        same = next((f for f, other in numbers.items() if _same_item(item, other)), None)
        if same is not None:
            return same
    match = [g for g in given if g[1] == sent]
    if not match:
        return next(free, None)
    taken = next((g for g in match if g[2] == place), match[0])
    given.remove(taken)
    return taken[0]


def _same_item(item: dict, other: dict) -> bool:
    """Whether two items are one finding sent again: equal but for the number."""
    return ({k: v for k, v in item.items() if k != "finding"}
            == {k: v for k, v in (other or {}).items() if k != "finding"})
