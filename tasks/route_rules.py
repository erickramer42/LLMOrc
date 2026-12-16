"""The diff class of a change: ordered rules over its languages, size, moves share, touched areas and labels, from config; pure, no git."""

import json
from pathlib import Path
from typing import Dict, NamedTuple, Optional, Tuple

DEFAULT_FILE = Path(__file__).with_name("route_classes.json")
OTHER = "other"
SECTIONS = ("languages", "areas", "classes")
LISTS = ("labels", "areas", "languages", "only_languages")
NUMBERS = ("min_lines", "max_lines", "min_files", "max_files")
SHARES = ("min_moves_share", "max_moves_share")


class Facts(NamedTuple):
    """What a change shows the classifier: its changed paths, changed lines and files, the share
    of its added lines that moved (None when not told) and its pull request labels."""
    paths: Tuple[str, ...]
    lines: int
    files: int
    moves_share: Optional[float]
    labels: Tuple[str, ...]


class ClassRule(NamedTuple):
    name: str
    labels: Tuple[str, ...] = ()
    areas: Tuple[str, ...] = ()
    languages: Tuple[str, ...] = ()
    only_languages: Tuple[str, ...] = ()
    min_lines: Optional[int] = None
    max_lines: Optional[int] = None
    min_files: Optional[int] = None
    max_files: Optional[int] = None
    min_moves_share: Optional[float] = None
    max_moves_share: Optional[float] = None


class RouteRule(NamedTuple):
    """language name to path endings, area name to path prefixes, and the classes in order:
    the first class every condition of which holds is the change's."""
    languages: Tuple[Tuple[str, Tuple[str, ...]], ...]
    areas: Tuple[Tuple[str, Tuple[str, ...]], ...]
    classes: Tuple[ClassRule, ...]


def _names(value, where: str) -> Tuple[str, ...]:
    if not isinstance(value, list) or not all(isinstance(v, str) and v for v in value):
        raise ValueError(f"{where} takes a list of non-empty strings")
    return tuple(value)


def _table(value, where: str) -> Tuple[Tuple[str, Tuple[str, ...]], ...]:
    if not isinstance(value, dict):
        raise ValueError(f"{where} maps a name to a list of strings")
    return tuple((k, _names(v, f"{where} {k}")) for k, v in value.items())


def _class(value, languages: set, areas: set) -> ClassRule:
    if not isinstance(value, dict) or not isinstance(value.get("name"), str) or not value["name"]:
        raise ValueError("each class is an object with a name")
    name = value["name"]
    unknown = set(value) - {"name", *LISTS, *NUMBERS, *SHARES}
    if unknown:
        raise ValueError(f"class {name!r} takes {', '.join(('name', *LISTS, *NUMBERS, *SHARES))}, "
                         f"not {', '.join(sorted(unknown))}")
    fields: Dict[str, object] = {}
    for key in LISTS:
        if key in value:
            fields[key] = _names(value[key], f"class {name!r} {key}")
    for key in NUMBERS:
        if key in value:
            if isinstance(value[key], bool) or not isinstance(value[key], int) or value[key] < 0:
                raise ValueError(f"class {name!r} {key} takes a whole number")
            fields[key] = value[key]
    for key in SHARES:
        if key in value:
            share = value[key]
            if isinstance(share, bool) or not isinstance(share, (int, float)) or not 0 <= share <= 1:
                raise ValueError(f"class {name!r} {key} takes a number from 0 to 1")
            fields[key] = float(share)
    for key, known in (("languages", languages), ("only_languages", languages), ("areas", areas)):
        missing = [n for n in fields.get(key, ()) if n not in known and n != OTHER]
        if missing:
            raise ValueError(f"class {name!r} {key} names {', '.join(missing)}, which "
                             "the rules do not define")
    return ClassRule(name, **fields)


def parse(value: dict) -> RouteRule:
    """A rule from its object; raises ValueError naming the first thing wrong."""
    if not isinstance(value, dict) or set(value) - set(SECTIONS):
        raise ValueError(f"route takes {', '.join(SECTIONS)}")
    missing = [s for s in SECTIONS if s not in value]
    if missing:
        raise ValueError(f"route lacks {', '.join(missing)}")
    languages, areas = _table(value["languages"], "languages"), _table(value["areas"], "areas")
    raw = value["classes"]
    if not isinstance(raw, list) or not raw:
        raise ValueError("classes takes a non-empty list")
    classes = tuple(_class(c, {k for k, _ in languages}, {k for k, _ in areas}) for c in raw)
    names = [c.name for c in classes]
    if len(set(names)) != len(names):
        raise ValueError("each class name appears once")
    if classes[-1][1:] != ClassRule("")[1:]:
        raise ValueError(f"the last class, {names[-1]!r}, takes every change: no conditions")
    return RouteRule(languages, areas, classes)


def default() -> RouteRule:
    return parse(json.loads(DEFAULT_FILE.read_text(encoding="utf-8")))


def merged(value: Optional[dict]) -> RouteRule:
    """The default rule with each section the project's object names replaced."""
    if value is None:
        return default()
    base = json.loads(DEFAULT_FILE.read_text(encoding="utf-8"))
    if not isinstance(value, dict) or set(value) - set(SECTIONS):
        raise ValueError(f"route takes {', '.join(SECTIONS)}")
    return parse({**base, **value})


def language_of(rule: RouteRule, path: str) -> str:
    low = path.lower()
    for name, endings in rule.languages:
        if low.endswith(tuple(e.lower() for e in endings)):
            return name
    return OTHER


def _holds(rule: RouteRule, c: ClassRule, facts: Facts) -> bool:
    langs = [language_of(rule, p) for p in facts.paths]
    areas = dict(rule.areas)
    for key, got in (("min_lines", facts.lines), ("min_files", facts.files)):
        if getattr(c, key) is not None and got < getattr(c, key):
            return False
    for key, got in (("max_lines", facts.lines), ("max_files", facts.files)):
        if getattr(c, key) is not None and got > getattr(c, key):
            return False
    for key, ok in (("min_moves_share", lambda s, t: s >= t), ("max_moves_share", lambda s, t: s <= t)):
        if getattr(c, key) is not None and (facts.moves_share is None
                                            or not ok(facts.moves_share, getattr(c, key))):
            return False
    return ((not c.labels or bool(set(c.labels) & set(facts.labels)))
            and (not c.languages or bool(set(c.languages) & set(langs)))
            and (not c.only_languages or (bool(langs) and set(langs) <= set(c.only_languages)))
            and (not c.areas or any(p.startswith(prefix) for p in facts.paths
                                    for a in c.areas for prefix in areas.get(a, ()))))


def classify(rule: RouteRule, facts: Facts) -> str:
    """The name of the first class whose every condition holds; the last class holds for any change."""
    for c in rule.classes:
        if _holds(rule, c, facts):
            return c.name
    return rule.classes[-1].name
