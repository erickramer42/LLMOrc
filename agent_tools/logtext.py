"""Reading a log as clean lines: UTF-8 with replacement, no carriage
returns, no ANSI color codes, and without the prefixes GitHub Actions adds
(`gh run view --log` puts the job, the step and a timestamp before each
line; a downloaded raw log puts the timestamp alone). Pure apart from
reading the one file.
"""

import re
from pathlib import Path

# gh run view --log prints the escape character as a literal ^[
_ANSI = re.compile(r"(?:\x1b|\^\[)\[[0-9;?]*[A-Za-z]")
# A step's first line carries a byte order mark before its timestamp
_STAMP = r"\ufeff?\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d+)?Z ?\ufeff?"
_GH_LINE = re.compile(r"^[^\t\n]*\t[^\t\n]*\t" + _STAMP)
_RAW_LINE = re.compile(r"^" + _STAMP)
_MARKER = re.compile(r"^##\[(?:error|warning|group|endgroup|debug|notice)\]")
_SNIFF_LINES = 20


def clean_lines(text: str, markers: bool = False) -> list[str]:
    lines = [_ANSI.sub("", line) for line in text.replace("\r", "").split("\n")]
    head = [line for line in lines[:_SNIFF_LINES] if line.strip()]
    prefix = None
    if head and all(_GH_LINE.match(line) for line in head):
        prefix = _GH_LINE
    elif head and all(_RAW_LINE.match(line) for line in head):
        prefix = _RAW_LINE
    if prefix is not None:
        lines = [prefix.sub("", line) for line in lines]
    return lines if markers else [_MARKER.sub("", line) for line in lines]


def read_log(path) -> list[str]:
    return clean_lines(Path(path).read_text(encoding="utf-8", errors="replace"))


def shorten(text: str, limit: int = 200) -> str:
    text = text.rstrip()
    return text if len(text) <= limit else text[: limit - 3] + "..."


def source_location(path: str, line) -> str:
    """`\\tests\\x.cpp`, 81 -> `tests/x.cpp:81`: gtest under MSVC prints
    paths relative to the source root with a leading separator."""
    path = path.strip()
    if re.match(r"^\\[^\\]", path):
        path = path[1:]
    path = path.replace("\\", "/")
    return f"{path}:{line}" if line not in (None, "") else path
