"""The entries a change to a JSON file touches, and whether two changes share one, for the overlap rule (pr_ready.earlier_why)."""

import json
from typing import Any, Dict, Optional, Set, Tuple

Entry = Tuple[Any, ...]


def _ids(items: list) -> Optional[Dict[Any, Any]]:
    """A list of objects that each carry a distinct string or number id, keyed by it; None for any other list."""
    keyed: Dict[Any, Any] = {}
    for item in items:
        key = item.get("id") if isinstance(item, dict) else None
        if isinstance(key, bool) or not isinstance(key, (str, int, float)) or ("id", key) in keyed:
            return None
        keyed[("id", key)] = item
    return keyed


def _walk(base: Any, side: Any, at: Entry, out: Set[Entry]) -> None:
    if base == side:
        return
    if isinstance(base, list) and isinstance(side, list):
        base, side = _ids(base), _ids(side)
        if base is None or side is None:
            out.add(at)
            return
    if not (isinstance(base, dict) and isinstance(side, dict)):
        out.add(at)
        return
    for key in base.keys() | side.keys():
        if key in base and key in side:
            _walk(base[key], side[key], at + (key,), out)
        else:
            out.add(at + (key,))


def changed(base: str, side: str) -> Optional[Set[Entry]]:
    """The entries side changes from base: each by its key path, an object in a list of objects by its id (("id", 3)); a
    list of anything else is one entry. None when either text is not JSON."""
    try:
        old, new = json.loads(base), json.loads(side)
    except ValueError:
        return None
    out: Set[Entry] = set()
    _walk(old, new, (), out)
    return out


def separate(earlier: Tuple[str, str], later: Tuple[str, str]) -> bool:
    """Whether two changes, each (base text, changed text), touch no entry in common: neither changed entry is the other
    or holds it. False when any of the four texts is not JSON."""
    a, b = changed(*earlier), changed(*later)
    if a is None or b is None:
        return False
    return not any(x[:len(y)] == y or y[:len(x)] == x for x in a for y in b)
