"""The data fence (ADR-0011, ADR-0158): text a prompt carries as data sits between a BEGIN DATA line and an END DATA line marked with a hash of the text, so no line of the text can close the section."""

import hashlib


def mark(text: str) -> str:
    """The mark of a data section: 16 hex digits of the text's hash."""
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


def fence(text: str) -> str:
    """The text between data lines marked with a hash of it (ADR-0011)."""
    tag = mark(text)
    return f"<<<BEGIN DATA {tag}>>>\n{text}\n<<<END DATA {tag}>>>"
