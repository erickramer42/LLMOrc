"""A defect report's fields, limits, control-character and secret-shape refusals and dedupe key, for report-bug and --export."""

import hashlib
import re
import unicodedata
from typing import Dict, Optional

from agent_tools import state_scan

LIMITS = {"title": 100, "command": 300, "expected": 400, "actual": 600, "record": 260, "sha": 40}
DEST = {"command": "bug_command"}  # trap: args.command is the subcommand's own name, so --command needs its own dest
REQUIRED = ("title", "command", "expected", "actual")
CONTROL = frozenset({"Cc", "Cf", "Zl", "Zp"})
SHA = re.compile(r"[0-9a-f]{7,40}")
VALUE = r"""["']?\s*[=:]\s*["']?(?![<*$%{(])(?:(?=[^\s"']*\d)[^\s"']{6,}|[^\s"']{12,})"""
SHAPES = (
    ("a password, secret, key or token value", re.compile(
        r"(?i)\b(?:pass(?:word|wd)?|passphrase|secret|api[_ -]?key|access[_ -]?key|auth[_ -]?token|token)\b" + VALUE)),
    ("a bearer token", re.compile(r"(?i)\bbearer\s+[A-Za-z0-9._~+/=-]{16,}")),
    ("a JSON web token", re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}")),
)


class ReportError(Exception):
    """The report is refused; the message names the field or key and the fix, never a value."""


def shape_of(text: str) -> Optional[str]:
    """The token, key or password shape the text holds, or None."""
    data = text.encode("utf-8")
    for label, pattern in state_scan.TOKENS:
        if pattern.search(data):
            return label
    return next((label for label, pattern in SHAPES if pattern.search(text)), None)


def check_fields(fields: Dict[str, Optional[str]]) -> Dict[str, str]:
    """Each field bounded, free of control characters and of any secret shape; the text trimmed. A refusal names the field."""
    out: Dict[str, str] = {}
    for name, value in fields.items():
        text = (value or "").strip()
        if not text:
            if name in REQUIRED:
                raise ReportError(f"--{name} is needed: say it in one line")
            continue
        bad = next((c for c in text if unicodedata.category(c) in CONTROL), None)
        if bad:
            raise ReportError(f"--{name} holds a control character (U+{ord(bad):04X}, such as a line break): write it on one line")
        if len(text) > LIMITS[name]:
            raise ReportError(f"--{name} is {len(text)} characters, the limit is {LIMITS[name]}: shorten it to what a reader needs")
        if name == "sha" and not SHA.fullmatch(text):
            raise ReportError("--sha is the commit of the tools the command ran against: 7 to 40 lowercase hex digits")
        shape = shape_of(text)
        if shape:
            raise ReportError(f"--{name} holds what looks like {shape}: revoke it if it was live, take the value out, say what "
                              f"kind it was, report again")
        out[name] = text
    return out


def norm(text: str) -> str:
    return " ".join(text.lower().split())


def digest(*parts: str) -> str:
    return hashlib.sha1("\0".join(norm(p) for p in parts).encode("utf-8")).hexdigest()


def same_title(title: str) -> str:
    words = re.findall(r"[a-z0-9]+", title.lower())
    while words and re.fullmatch(r"\d+[a-z]?", words[0]):
        words.pop(0)
    return " ".join(words)


def dedupe_key(fields: Dict[str, str]) -> Dict[str, str]:
    """Two reports are the same defect with the same title, or the same command and actual result."""
    return {"title": same_title(fields["title"]), "same": digest(fields["command"], fields["actual"])}


def short_key(major: str, fields: Dict[str, str]) -> str:
    """The `key:` line of an exported report: the tools' major version, the command and the actual result, hashed short, so
    a search for it finds the earlier reports of one defect on any tracker."""
    return digest(major, fields["command"], fields["actual"])[:12]
