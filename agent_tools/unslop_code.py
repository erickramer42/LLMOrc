"""Code patterns of generated text, found in a source file's text by its extension."""

from typing import List

from agent_tools import unslop_cpp, unslop_py
from agent_tools.unslop_common import DEBUG, FIX, FORWARDING, RESTATING, SWALLOWED, TODO, Found

__all__ = ["FIX", "LANGUAGES", "RULES", "Found", "language", "scan", "supported"]

RULES = (RESTATING, SWALLOWED, DEBUG, TODO, FORWARDING)
CPP = (".c", ".cc", ".cpp", ".cxx", ".h", ".hh", ".hpp", ".hxx")


LANGUAGES = ("py", "cpp")


def language(ext: str) -> str:
    """`py`, `cpp` or the empty string for an extension without patterns."""
    return "py" if ext == ".py" else ("cpp" if ext in CPP else "")


def supported(ext: str) -> bool:
    return bool(language(ext))


def scan(ext: str, text: str) -> List[Found]:
    """Each hit of every pattern in a file of this extension, by line; none for a language without patterns."""
    if ext == ".py":
        return unslop_py.scan(text)
    return unslop_cpp.scan(text) if ext in CPP else []
