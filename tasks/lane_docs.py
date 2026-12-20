"""A project's lane_docs entry: the files that must name every agent_tools command, and the commands they may skip."""

from typing import Optional, Tuple

LaneDocs = Tuple[Tuple[str, ...], Tuple[str, ...]]


def _texts(value) -> bool:
    return isinstance(value, list) and bool(value) and all(isinstance(v, str) and v.strip() for v in value)


def parse(entry, name: str) -> Optional[LaneDocs]:
    """Files and excluded commands; ValueError names the fix."""
    if entry is None:
        return None
    why = (f"project {name!r}: lane_docs takes files (a non-empty list of paths or globs under the project root) "
           "and optional exclude (a list of agent_tools command names the coordinator alone uses)")
    if not isinstance(entry, dict) or set(entry) - {"files", "exclude"} or not _texts(entry.get("files")):
        raise ValueError(why)
    exclude = entry.get("exclude", [])
    if exclude != [] and not _texts(exclude):
        raise ValueError(why)
    return tuple(v.strip() for v in entry["files"]), tuple(v.strip() for v in exclude)
