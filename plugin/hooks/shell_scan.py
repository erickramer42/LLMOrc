"""Where a shell construct ends, read the way the shell reads it: a quote, an ANSI-C string, a heredoc head and body, an arithmetic, a substitution, a backtick, a parameter expansion and a comment; the scanners shell_text builds its readings on."""

import functools
import re
from typing import NamedTuple, Optional, Tuple

KEEP = frozenset("\\$`")
HEREDOC_START = re.compile(r"<<(-?)[ \t]*")
WORD_END = frozenset(" \t\r\n;&|<>()")
COMMENT_AFTER = frozenset(" \t\r\n;&|(")
PAREN_COMMENT_AFTER = COMMENT_AFTER | {")"}
CASE_LEADS = frozenset(["then", "do", "else", "elif", "if", "while", "until", "{", "!", "time"])
CASE_WORD = re.compile(r"case(?=[ \t\n])")
ESAC_WORD = re.compile(r"esac(?=[\s;&|()]|$)")
LAST_WORD = re.compile(r"(\S+)[ \t]*$")
QUOTED_ESCAPE = re.compile(r'\\([$`"\\])')
ANSI_ESCAPE = re.compile(r"\\(x[0-9a-fA-F]{1,2}|u[0-9a-fA-F]{1,4}|U[0-9a-fA-F]{1,8}|[0-7]{1,3}|c.|.)", re.S)
ANSI_SIMPLE = {"a": "\a", "b": "\b", "e": "\x1b", "E": "\x1b", "f": "\f", "n": "\n", "r": "\r", "t": "\t", "v": "\v",
               "\\": "\\", "'": "'", '"': '"', "?": "?"}
NESTED = -2
MAX_DEPTH = 8
PS_TICK = re.compile(r"`(u\{[0-9a-fA-F]{1,6}\}|.)", re.S)
PS_SIMPLE = {"0": "\0", "a": "\a", "b": "\b", "e": "\x1b", "f": "\f", "n": "\n", "r": "\r", "t": "\t", "v": "\v"}
_LEVEL, _UNCLOSED = [0], {}


class TooDeep(Exception):
    """Quotes, substitutions and arithmetic nested past MAX_DEPTH, which the scanner refuses instead of recursing on."""


def _nest(scan):
    """A scanner that recurses into the constructs it passes, counted, so one nested past MAX_DEPTH raises TooDeep."""
    @functools.wraps(scan)
    def counted(text: str, i: int, *more) -> int:
        _LEVEL[0] += 1
        try:
            if _LEVEL[0] > MAX_DEPTH:
                raise TooDeep()
            return scan(text, i, *more)
        finally:
            _LEVEL[0] -= 1
    return counted


def _blank(text: str) -> str:
    return "".join(c if c in KEEP else " " for c in text)


def _ansi_one(found: "re.Match[str]") -> str:
    code = found.group(1)
    if code[0] in "xuU" and len(code) > 1:
        return chr(min(int(code[1:], 16), 0x10FFFF))
    if code[0] in "01234567":
        return chr(int(code, 8) & 0xFF)
    if code[0] == "c" and len(code) == 2:
        return chr(ord(code[1]) & 0x1F)
    return ANSI_SIMPLE.get(code, "\\" + code)


def _ansi(text: str) -> str:
    """The value of a `$'...'` string's text, its escapes decoded as bash decodes them."""
    return ANSI_ESCAPE.sub(_ansi_one, text)


def _ansi_end(text: str, i: int) -> int:
    """The index of the quote closing a `$'...'` string whose text starts at i, or -1."""
    while i < len(text) and text[i] != "'":
        i += 2 if text[i] == "\\" else 1
    return i if i < len(text) else -1


@functools.lru_cache(maxsize=8192)
def _quote_end(text: str, i: int, powershell: bool) -> int:
    """The index of the quote closing the one at i, or -1; a substitution inside a double quote may hold quotes."""
    quote, i = text[i], i + 1
    escape = "`" if powershell else "\\"
    while i < len(text):
        c = text[i]
        if c == quote:
            return i
        arith = _arith_end(text, i + 3) if quote == '"' and text.startswith("$((", i) and not powershell else NESTED
        if arith != NESTED:
            if arith < 0:
                return -1
            i = arith - 1
        elif quote == '"' and text.startswith("$(", i):
            end = _paren_end(text, i + 2)
            if end < 0:
                return -1
            i = end
        elif quote == '"' and c == "`" and not powershell:
            end = _backtick_end(text, i + 1)
            if end < 0:
                return -1
            i = end
        elif quote == '"' and c == escape:
            i += 1
        i += 1
    return -1


class _Head(NamedTuple):
    end: int
    word: str
    tabs: bool
    quoted: bool


def _head(text: str, i: int) -> Optional[_Head]:
    """The heredoc head at text[i]: the index after it, its delimiter as the shell reads the whole word (quotes and
    escapes removed, so `E"O"F` is `EOF` and `E+F` stays whole; a `$'...'` part decoded and a `$"..."` part read as `"..."`,
    so `$'EOF'` is `EOF`, and a NUL ending the word, so `$'EOF\0x'` is `EOF`; a `$(...)` or backtick part kept as written),
    whether leading tabs are stripped and whether any part of the word was quoted; None when no word follows. In a
    double-quoted part a backslash before `$`, a backtick, `"` or a backslash drops, so `"E\\$OF"` is `E$OF`."""
    start = HEREDOC_START.match(text, i)
    if start is None:
        return None
    j, word, quoted = start.end(), [], False
    while j < len(text) and text[j] not in WORD_END:
        c = text[j]
        if c == "$" and text.startswith("$'", j):
            end = _ansi_end(text, j + 2)
            if end < 0 or "\n" in text[j:end]:
                return None
            word.append(_ansi(text[j + 2:end]))
            quoted, j = True, end + 1
        elif c == "$" and text.startswith('$"', j):
            j += 1
        elif c == "$" and text.startswith("$(", j) or c == "`":
            end = _paren_end(text, j + 2) if c == "$" else _backtick_end(text, j + 1)
            if end < 0:
                return None
            word.append(text[j:end + 1])
            j = end + 1
        elif c in "'\"":
            end = text.find(c, j + 1) if c == "'" else _quote_end(text, j, False)
            if end < 0 or "\n" in text[j:end]:
                return None
            word.append(text[j + 1:end] if c == "'" else QUOTED_ESCAPE.sub(r"\1", text[j + 1:end]))
            quoted, j = True, end + 1
        elif c == "\\" and j + 1 < len(text) and text[j + 1] != "\n":
            word.append(text[j + 1])
            quoted, j = True, j + 2
        else:
            word.append(c)
            j += 1
    if not word:
        return None
    return _Head(j, "".join(word).split("\0", 1)[0], start.group(1) == "-", quoted)


@functools.lru_cache(maxsize=8192)
@_nest
def _arith_end(text: str, i: int) -> int:
    """The index after the `))` closing an arithmetic `$((` or `((` whose text starts at i, or -1 when none closes it; a
    `<<` in it is a shift, and a double quote or substitution in it is passed whole. NESTED when the inner parenthesis
    closes before the outer one, as `((a); b)`, which bash reads as nested subshells or a substitution holding one, and
    when a single quote (no arithmetic holds one, as `$'\''` shows) leaves it in doubt, so its text is read as code. Each
    `((` after one left unclosed reads as unclosed too, unscanned: read as code, the command open, which refuses most."""
    if _UNCLOSED.get(text, len(text) + 1) <= i:
        return -1
    depth, start = 2, i
    while i < len(text):
        c = text[i]
        if c == "\\":
            i += 2
            continue
        if c == "'":
            return NESTED
        if c in "\"`" or text.startswith("$(", i) and not text.startswith("$((", i):
            end = _backtick_end(text, i + 1) if c == "`" else _paren_end(text, i + 2) if c == "$" else _quote_end(text, i, False)
            if end < 0:
                return -1
            i = end
        elif c == "(":
            depth += 1
        elif c == ")":
            depth -= 1
            if depth == 1:
                return i + 2 if text.startswith(")", i + 1) else NESTED
        i += 1
    if len(_UNCLOSED) >= 512:
        _UNCLOSED.clear()
    _UNCLOSED[text] = min(start, _UNCLOSED.get(text, start))
    return -1


def _body(text: str, start: int, delimiter: str, tabs: bool) -> Tuple[int, int]:
    """The end of a heredoc body that starts at start, and the index after its closing line."""
    pos, n = start, len(text)
    while pos < n:
        end = text.find("\n", pos)
        end = n if end < 0 else end
        line = text[pos:end].rstrip("\r")
        if (line.lstrip("\t") if tabs else line) == delimiter:
            return pos, min(end + 1, n)
        pos = end + 1
    return n, n


def _ps_one(found: "re.Match[str]") -> str:
    code = found.group(1)
    if len(code) > 1:
        return chr(min(int(code[2:-1], 16), 0x10FFFF))
    return PS_SIMPLE.get(code, code)


def _ps_unescape(text: str) -> str:
    """A PowerShell double-quoted string's text with its backtick escapes applied, as PowerShell passes it to a program."""
    return PS_TICK.sub(_ps_one, text)


def _comment_at(text: str, i: int, start: int, after: frozenset, escape: str = "\\", glued: bool = False) -> bool:
    """Whether the `#` at text[i] starts a comment: it starts a word, so the character before it, once line continuations
    are joined, is a blank or separator in after that no escape quotes (`\\ #` and `\\;#` are words), or it is the first
    of the text (glued: the text is a quoted part joined to a word before it, as `a"#b"`, so it is not)."""
    j = i
    while True:
        if j - 2 >= start and text[j - 2:j] == escape + "\n":
            j -= 2
        elif j - 3 >= start and text[j - 3:j] == escape + "\r\n":
            j -= 3
        else:
            break
    if j <= start:
        return not glued
    if text[j - 1] not in after:
        return False
    k = j - 1
    while k - 1 >= start and text[k - 1] == escape:
        k -= 1
    return (j - 1 - k) % 2 == 0


def _case_opens(text: str, i: int, start: int) -> bool:
    """Whether the `case` at text[i] is a command word that opens a case statement: first in its command, or after a
    reserved word such as then or do, so each `)` closing one of its patterns does not close a parenthesis."""
    if not CASE_WORD.match(text, i) or i > start and text[i - 1] not in COMMENT_AFTER:
        return False
    before = text[start:i].rstrip(" \t")
    if not before or before[-1] in ";&|(\n":
        return True
    last = LAST_WORD.search(before)
    return bool(last) and last.group(1) in CASE_LEADS


@functools.lru_cache(maxsize=8192)
@_nest
def _brace_end(text: str, i: int, powershell: bool = False) -> int:
    """The index of the `}` closing a `${` whose text starts at i, or -1: PowerShell's ends at the first one no backtick
    escapes; bash's passes quotes, substitutions and nested `${...}` whole, so a `)` or `#` inside it is a word's."""
    if powershell:
        while i < len(text):
            if text[i] == "`":
                i += 2
                continue
            if text[i] == "}":
                return i
            i += 1
        return -1
    while i < len(text):
        c = text[i]
        if c == "\\":
            i += 2
            continue
        if c in "'\"`" or text.startswith("$(", i) or text.startswith("${", i):
            end = (text.find("'", i + 1) if c == "'" else _quote_end(text, i, False) if c == '"'
                   else _backtick_end(text, i + 1) if c == "`" else _paren_end(text, i + 2) if text[i + 1] == "("
                   else _brace_end(text, i + 2))
            if end < 0:
                return -1
            i = end
        elif c == "}":
            return i
        i += 1
    return -1


@functools.lru_cache(maxsize=8192)
@_nest
def _paren_end(text: str, i: int) -> int:
    """The index of the parenthesis closing the one just before i, or -1. Quotes, backticks, `${...}`, comments and heredoc
    bodies are passed whole, and a `)` ending a pattern of a case statement inside closes nothing, so a `)` in any of them
    does not end the substitution early; a `#` after a `)` is taken as a comment, so one that is a word's reads longer."""
    depth, pending, start, cases = 1, [], i, []
    while i < len(text):
        c = text[i]
        if c == "\\":
            i += 2
            continue
        if c == "#" and _comment_at(text, i, start, PAREN_COMMENT_AFTER):
            newline = text.find("\n", i)
            if newline < 0:
                return -1
            i = newline
            continue
        if c == "c" and _case_opens(text, i, start):
            cases.append(depth)
            i += 4
            continue
        if c == "e" and cases and cases[-1] == depth and ESAC_WORD.match(text, i) and (i == start or text[i - 1] in PAREN_COMMENT_AFTER):
            cases.pop()
            i += 4
            continue
        if c in "'\"`" or text.startswith("$'", i) or text.startswith("${", i):
            end = (_ansi_end(text, i + 2) if text.startswith("$'", i) else _brace_end(text, i + 2) if c == "$"
                   else _backtick_end(text, i + 1) if c == "`" else _quote_end(text, i, False))
            if end < 0:
                return -1
            i = end
        elif text.startswith("$((", i) and _arith_end(text, i + 3) != NESTED:
            end = _arith_end(text, i + 3)
            if end < 0:
                return -1
            i = end
            continue
        elif text.startswith("<<<", i):
            i += 2
        elif c == "<" and _head(text, i):
            head = _head(text, i)
            pending.append((head.word, head.tabs))
            i = head.end
            continue
        elif c == "\n" and pending:
            for word, tabs in pending:
                i = _body(text, i + 1, word, tabs)[1] - 1
            pending = []
        elif c == "(":
            depth += 1
        elif c == ")" and not (cases and cases[-1] == depth):
            depth -= 1
            if depth == 0:
                return i
        i += 1
    return -1


@functools.lru_cache(maxsize=1024)
def _substitutions(text: str, powershell: bool) -> Tuple[str, ...]:
    """The code of each `$(...)` (and, for bash, backtick) substitution written in text, outermost only, read through
    any quote or comment, as a double-quoted string or unquoted heredoc body holds them before the shell expands it."""
    found, i = [], 0
    escape = "`" if powershell else "\\"
    while i < len(text):
        tick = text[i] == "`" and not powershell
        if text.startswith("$(", i) or tick:
            end = _backtick_end(text, i + 1) if tick else _paren_end(text, i + 2)
            found.append(text[i + (1 if tick else 2):end if end >= 0 else len(text)])
            i = len(text) if end < 0 else end + 1
        else:
            i += 2 if text[i] == escape else 1
    return tuple(found)


@functools.lru_cache(maxsize=8192)
def _backtick_end(text: str, i: int) -> int:
    while i < len(text):
        if text[i] == "\\":
            i += 2
            continue
        if text[i] == "`":
            return i
        i += 1
    return -1

