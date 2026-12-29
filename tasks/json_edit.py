"""One value of a JSON text set or removed in place: every other byte of the text stays, so a file's indentation, key order, line ends and inline lists survive a change of one key."""

import json
from json.decoder import scanstring
from typing import Any, List, NamedTuple, Sequence, Tuple

DELETE = object()
_SPACE = " \t\r\n"
_DECODER = json.JSONDecoder()


class Member(NamedTuple):
    key: str
    start: int
    key_end: int
    value: int
    end: int


def _skip(text: str, i: int) -> int:
    while i < len(text) and text[i] in _SPACE:
        i += 1
    return i


def members(text: str, at: int) -> Tuple[List[Member], int]:
    """The members of the object whose `{` is at `at`, and the index of its `}`."""
    i = _skip(text, at + 1)
    found: List[Member] = []
    while text[i] != "}":
        key, after = scanstring(text, i + 1)
        colon = _skip(text, after)
        value = _skip(text, colon + 1)
        _, end = _DECODER.raw_decode(text, value)
        found.append(Member(key, i, after, value, end))
        i = _skip(text, end)
        i = _skip(text, i + 1) if text[i] == "," else i
    return found, i


def _newline(text: str) -> str:
    return "\r\n" if "\r\n" in text else "\n"


def _line_indent(text: str, i: int) -> str:
    """The white space that starts the line holding index i."""
    begin = text.rfind("\n", 0, i) + 1
    end = begin
    while end < len(text) and text[end] in " \t":
        end += 1
    return text[begin:end]


def _own_line(text: str, i: int) -> bool:
    """Whether only white space comes before index i on its line."""
    return not text[text.rfind("\n", 0, i) + 1:i].strip(" \t")


def _unit(text: str) -> str:
    """The indentation step of the text: the first member's indent in the root object, two spaces when it has none."""
    root = _skip(text, 0)
    found, _ = members(text, root)
    if found and _own_line(text, found[0].start):
        return _line_indent(text, found[0].start) or "  "
    return "  "


def _render(value: Any, pretty: bool, base: str, unit: str, nl: str) -> str:
    """The value as JSON: on one line, or indented by unit with each line after the first starting at base."""
    if not pretty or not isinstance(value, (dict, list)) or not value:
        return json.dumps(value, ensure_ascii=False)
    body = json.dumps(value, ensure_ascii=False, indent=unit)
    return (nl + base).join(body.split("\n"))


def _nest(path: Sequence[str], value: Any) -> Any:
    for key in reversed(path):
        value = {key: value}
    return value


def _insert(text: str, at: int, found: List[Member], close: int, key: str, value: Any, unit: str) -> str:
    nl, base = _newline(text), _line_indent(text, at)
    if not found:
        indent = base + unit
        member = f'{json.dumps(key)}: {_render(value, True, indent, unit, nl)}'
        return text[:at + 1] + nl + indent + member + nl + base + text[close:]
    last = found[-1]
    multiline = _own_line(text, found[0].start)
    indent = _line_indent(text, found[0].start) if multiline else ""
    sep = text[found[0].key_end:found[0].value]
    member = f"{json.dumps(key, ensure_ascii=False)}{sep}{_render(value, multiline, indent, unit, nl)}"
    comma = "," + nl + indent if multiline else (", " if sep.endswith(" ") else ",")
    return text[:last.end] + comma + member + text[last.end:]


def _remove(text: str, found: List[Member], index: int, at: int, close: int) -> str:
    if len(found) == 1:
        return text[:at + 1] + text[close:]
    if index < len(found) - 1:
        return text[:found[index].start] + text[found[index + 1].start:]
    return text[:found[index - 1].end] + text[found[index].end:]


def _edit(text: str, at: int, path: Sequence[str], value: Any, unit: str) -> str:
    found, close = members(text, at)
    index = next((i for i, m in enumerate(found) if m.key == path[0]), None)
    if len(path) == 1:
        if index is None:
            return text if value is DELETE else _insert(text, at, found, close, path[0], value, unit)
        member = found[index]
        if value is DELETE:
            return _remove(text, found, index, at, close)
        multiline = "\n" in text[member.value:member.end]
        shown = _render(value, multiline, _line_indent(text, member.start), unit, _newline(text))
        return text[:member.value] + shown + text[member.end:]
    if index is None:
        return text if value is DELETE else _insert(text, at, found, close, path[0], _nest(path[1:], value), unit)
    member = found[index]
    if text[member.value] != "{":
        if value is DELETE:
            return text
        shown = _render(_nest(path[1:], value), True, _line_indent(text, member.start), unit, _newline(text))
        return text[:member.value] + shown + text[member.end:]
    inner, _ = members(text, member.value)
    done = _edit(text, member.value, path[1:], value, unit)
    if value is DELETE and inner and not members(done, member.value)[0]:
        found, close = members(done, at)
        return _remove(done, found, index, at, close)
    return done


def edit(text: str, path: Sequence[str], value: Any) -> str:
    """The text with the value at `path` (object keys from the root) set to `value`, or removed for DELETE, the member
    made when it is missing and an object left empty by the removal taken out too; the text itself when nothing changes.
    ValueError when the root is no object."""
    root = _skip(text, 0)
    if text[root:root + 1] != "{":
        raise ValueError("the root of the file is not a JSON object")
    return _edit(text, root, list(path), value, _unit(text))


def get(data: Any, path: Sequence[str]) -> Any:
    """The value at path in parsed data, DELETE when it is missing."""
    for key in path:
        if not isinstance(data, dict) or key not in data:
            return DELETE
        data = data[key]
    return data


def put(data: dict, path: Sequence[str], value: Any) -> dict:
    """data with the value at path set or, for DELETE, removed (an object it leaves empty removed too), as edit does it."""
    out = dict(data)
    head = path[0]
    if len(path) == 1:
        if value is DELETE:
            out.pop(head, None)
        else:
            out[head] = value
        return out
    child = out.get(head)
    if not isinstance(child, dict):
        if value is DELETE:
            return out
        out[head] = _nest(path[1:], value)
        return out
    done = put(child, path[1:], value)
    if value is DELETE and child and not done:
        out.pop(head)
    else:
        out[head] = done
    return out
