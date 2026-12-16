"""What every language's generated-text patterns share: a hit, the rule names with their fixes, comment rules."""

import re
from typing import Dict, List, NamedTuple, Set, Tuple

RESTATING = "restating-comment"
SWALLOWED = "swallowed-exception"
DEBUG = "debug-print"
TODO = "todo-without-issue"
FORWARDING = "forwarding-wrapper"
FIX: Dict[str, str] = {
    RESTATING: "delete the comment, or say why instead of what",
    SWALLOWED: "log it, re-raise it, or catch the narrow error and say why it is safe to ignore",
    DEBUG: "delete the debug output",
    TODO: "file an issue and cite it as #N, or delete the note",
    FORWARDING: "call the wrapped function directly and delete the wrapper",
}
REPORT_CALLS = {"debug", "info", "warning", "warn", "error", "exception", "critical", "log", "print", "print_exc",
                "format_exc", "write", "exit", "abort", "fail", "skip"}
REPORTS = {"log", "logger", "logging", "traceback", "warnings"}
DEBUG_TEXT = re.compile(r"^\W*(?:debug|dbg|here|hello|xxx|zzz|foo|bar|wtf|got here|reached|testing?)\b"
                        r"|^\W*\d+\W*$", re.IGNORECASE)
TODO_WORD = re.compile(r"\b(?:TODO|FIXME|XXX|HACK)\b")
TRACKED = re.compile(r"#\d+|/(?:issues|pull)/\d+|\b[A-Z][A-Z0-9]+-\d+\b|\bM-\d+\b")
DIRECTIVE = re.compile(r"^(?:noqa\b|type:|pragma\b|trap:|pylint:|pyright:|mypy:|fmt:|nosec\b|shellcheck\b|coding[:=]"
                       r"|NOLINT|clang-format|SPDX-)")
STOP = {"the", "and", "this", "that", "then", "with", "from", "into", "over", "each", "all", "are", "its",
        "our", "now", "here", "will", "can", "just", "also", "for", "when", "new", "was", "has", "have", "any"}
SAME: Dict[str, Tuple[str, ...]] = {
    "loop": ("for", "while"), "iterate": ("for",), "iterating": ("for",), "looping": ("for", "while"),
    "check": ("if", "assert", "elif"), "verify": ("assert", "if"), "test": ("assert", "if"),
    "increment": ("inc",), "decrement": ("dec",), "append": ("push",), "initialize": ("init",),
    "initialise": ("init",), "create": ("make", "new"), "define": ("def", "let", "const"),
}
SYMBOLS: Dict[str, Tuple[str, ...]] = {
    "increment": ("+=", "++"), "increase": ("+=", "++"), "decrement": ("-=", "--"), "decrease": ("-=", "--"),
    "add": ("+=", "++", "append", "push"), "set": ("=",), "assign": ("=",), "initialize": ("=",),
    "initialise": ("=",), "create": ("=",), "define": ("=",), "declare": ("=",), "return": ("return", "yield"),
    "returns": ("return", "yield"), "import": ("import", "include"),
}


class Found(NamedTuple):
    line: int
    end: int
    rule: str
    text: str


def source_line(text: str, number: int) -> str:
    lines = text.splitlines()
    return lines[number - 1].strip() if 0 < number <= len(lines) else ""


def _parts(text: str) -> List[str]:
    spaced = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", " ", text)
    return [w.lower() for w in re.findall(r"[A-Za-z]+", spaced)]


def restates(comment: str, code: str) -> bool:
    """Whether the comment says only what the code line says: two or more content words, each one in the line."""
    want = [w for w in _parts(comment) if len(w) >= 3 and w not in STOP]
    if len(want) < 2:
        return False
    have: Set[str] = set(_parts(code))
    return all(w in have or any(e in have for e in SAME.get(w, ())) or any(s in code for s in SYMBOLS.get(w, ()))
               for w in want)


def comment_hits(text: str, comments: List[Tuple[int, str, bool]]) -> List[Found]:
    """The restating-comment and todo-without-issue hits among (line, text, on a line of its own) comments."""
    lines = text.splitlines()
    alone = {n for n, _, own in comments if own}
    out = []
    for number, body, own in comments:
        if DIRECTIVE.match(body):
            continue
        if TODO_WORD.search(body):
            if not TRACKED.search(body):
                out.append(Found(number, number, TODO, source_line(text, number)))
            continue
        after = lines[number] if number < len(lines) else ""
        if own and number - 1 not in alone and number + 1 not in alone and after.strip() \
                and restates(body, after):
            out.append(Found(number, number, RESTATING, source_line(text, number)))
    return out
