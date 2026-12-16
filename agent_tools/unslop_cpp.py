"""C and C++ generated-text patterns, read from the text with regular expressions."""

import re
from typing import List, Tuple

from agent_tools.unslop_common import DEBUG, FORWARDING, SWALLOWED, Found, comment_hits, source_line

CATCH = re.compile(r"\bcatch\s*\(([^)]*)\)\s*\{")
CATCH_ALL = re.compile(r"^\s*(?:\.\.\.|(?:const\s+)?(?:std::)?exception\b)")
REPORTS = re.compile(r"\bthrow\b|\bq(?:Warning|Critical|Fatal|CWarning|CCritical|Debug)\b|\blog\w*|\bstd::c(?:err|log)\b"
                     r"|\b(?:f?printf|perror|spdlog)\b|\bemit\b|\bwhat\s*\(", re.IGNORECASE)
DEBUG_LINE = re.compile(r"\bqDebug\b|\bOutputDebugString\w*\b"
                        r"|\b(?:std::)?c(?:err|out|log)\s*<<\s*\"\s*(?:DEBUG|debug|dbg|here|XXX)\b"
                        r"|\bf?printf\s*\([^\"]*\"\s*(?:DEBUG|debug|dbg|here|XXX)\b")
WRAPPER = re.compile(
    r"(?m)^[ \t]*(?:[\w:<>,&*]+[ \t]+)+[&*]*(\w+(?:::\w+)*)[ \t]*\(([^(){};]*)\)\s*(?:const\s*)?(?:noexcept\s*)?"
    r"(?:override\s*)?\{\s*(?:return\s+)?[\w:.>-]+\s*\(([^(){};]*)\)\s*;\s*\}")
KEYWORDS = {"if", "while", "for", "switch", "catch", "return", "else", "do"}
LINE_COMMENT = re.compile(r"^\s*//(?![/!])\s?(.*)$")
INLINE = re.compile(r"//\s?(.*)$|/\*+\s?(.*?)\s*\*/")


def comments(text: str) -> List[Tuple[int, str, bool]]:
    out = []
    for number, line in enumerate(text.splitlines(), 1):
        own = LINE_COMMENT.match(line)
        if own:
            out.append((number, own.group(1).strip(), True))
            continue
        for m in INLINE.finditer(line):
            if line[:m.start()].count('"') % 2 == 0:
                out.append((number, (m.group(1) or m.group(2) or "").strip(), line.lstrip().startswith("/*")))
                break
    return out


def _block(text: str, start: int) -> str:
    depth, i = 1, start
    while i < len(text) and depth:
        c = text[i]
        if c in "\"'":
            i += 1
            while i < len(text) and text[i] != c:
                i += 2 if text[i] == "\\" else 1
        elif text.startswith("//", i):
            i = text.find("\n", i) if "\n" in text[i:] else len(text)
            continue
        elif text.startswith("/*", i):
            i = text.find("*/", i) + 1 if "*/" in text[i:] else len(text)
        elif c == "{":
            depth += 1
        elif c == "}":
            depth -= 1
        i += 1
    return text[start:i - 1]


def _uncommented(body: str) -> str:
    return re.sub(r"//[^\n]*|/\*.*?\*/", " ", body, flags=re.DOTALL)


def _names(params: str) -> List[str]:
    out = []
    for part in (p for p in params.split(",") if p.strip()):
        words = re.findall(r"\w+", part.split("=")[0])
        out.append(words[-1] if words else "")
    return out


def scan(text: str) -> List[Found]:
    out = comment_hits(text, comments(text))
    lines = text.splitlines()
    for m in CATCH.finditer(text):
        if not CATCH_ALL.match(m.group(1)):
            continue
        body = _uncommented(_block(text, m.end()))
        bound = re.findall(r"\w+", m.group(1))[-1:] if m.group(1).strip() != "..." and "&" in m.group(1) else []
        if REPORTS.search(body) or any(re.search(rf"\b{b}\b", body) for b in bound):
            continue
        number = text.count("\n", 0, m.start()) + 1
        out.append(Found(number, number + text.count("\n", m.start(), m.end() + len(body)), SWALLOWED,
                         source_line(text, number)))
    for number, line in enumerate(lines, 1):
        if DEBUG_LINE.search(line) and not line.lstrip().startswith("//"):
            out.append(Found(number, number, DEBUG, line.strip()))
    for m in WRAPPER.finditer(text):
        if m.group(1) in KEYWORDS or not _names(m.group(2)):
            continue
        if _names(m.group(2)) == [a.strip() for a in m.group(3).split(",")]:
            number = text.count("\n", 0, m.start(1)) + 1
            out.append(Found(number, number, FORWARDING, source_line(text, number)))
    return out
