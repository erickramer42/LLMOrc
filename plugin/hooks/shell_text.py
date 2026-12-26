"""The text of a shell command that runs, read the way the shell reads it: line continuations joined, quoted text that holds whitespace, heredoc bodies fed to a non-shell command, here-strings and comments blanked, an empty quote pair inside a word dropped and a quoted word's `;`, `&` and `|` blanked; quoted words, a quoted command word, `$(...)`, backticks, `bash -c`, `cmd /c` and `eval` strings (each read as the shell that runs it reads it), text piped or process-substituted into a shell, wsl targets and shell heredocs stay. read() adds texts that only widen what a rule sees: substitutions moved after their command, `&` and `|` redirects blanked, git calls spelled `git <subcommand>`, a PowerShell -EncodedCommand decoded, and, when a command may hand code to an interpreter, a runner, a variable or a file it writes, every quoted word and heredoc body read as code."""

import base64
import bisect
import functools
import re
from typing import List, NamedTuple, Optional, Set, Tuple

KEEP = frozenset("\\$`")
SEPARATORS = re.compile(r"[;&|\n(`]")
SEPARATOR_ONLY = re.compile(r"[\s;&|]*")
SHELL_NAME = r"(?:bash|sh|zsh|dash|ksh|mksh|ash|yash|fish|csh|tcsh|pwsh|powershell|cmd)(?:\.exe)?"
EVAL_NAME = r"(?:eval|iex|invoke-expression)"
WSL_NAME = r"wsl(?:\.exe)?"
SHELL_WORD = re.compile(r"(?<![\w.-])(?:[\w.-]*[/\\])?" + SHELL_NAME + r"(?![\w.-])", re.I)
EVAL_WORD = re.compile(r"(?<![\w.-])" + EVAL_NAME + r"(?![\w.-])", re.I)
SHELL_OR_EVAL = re.compile(SHELL_WORD.pattern + "|" + EVAL_WORD.pattern, re.I)
PIPE_INTO_SHELL = re.compile(r"(?<!\|)\|(?!\|)&?\s*(?:[({]\s*|(?:sudo|env|exec|command|nohup|xargs|time|winpty|nice|stdbuf|busybox)"
                             r"(?:\s+-[^\s;&|]+|\s+\w+=[^\s;&|]*)*\s+|timeout(?:\s+-[^\s;&|]+)*\s+[^\s;&|]+\s+|\w+=[^\s;&|]*\s+)*"
                             r"[\"']?(?:[\w.:-]*[/\\])*(?:" + SHELL_NAME + "|" + EVAL_NAME + r")[\"']?(?![\w.-])", re.I)
STOPS = re.compile(r"[;\n]|(?<![|<>])&(?!>)")
LETTERS = re.compile(r"[a-z]*", re.I)
HEREDOC_START = re.compile(r"<<(-?)[ \t]*")
WORD_END = frozenset(" \t\r\n;&|<>()")
CMD_FLAGS = frozenset(["/c", "//c", "/k", "//k", "/r", "//r"])
COMMENT_AFTER = frozenset(" \t\r\n;&|(")
PAREN_COMMENT_AFTER = COMMENT_AFTER | {")"}
CASE_LEADS = frozenset(["then", "do", "else", "elif", "if", "while", "until", "{", "!", "time"])
CASE_WORD = re.compile(r"case(?=[ \t\n])")
ESAC_WORD = re.compile(r"esac(?=[\s;&|()]|$)")
LAST_WORD = re.compile(r"(\S+)[ \t]*$")
REDIRECT = re.compile(r"(?:\d+|\*)?(?:[<>]&(?:\d+-?|-)?|&>>?)|>\|")
HERE_STRING = re.compile(r"@(['\"])[ \t]*\r?\n")
CONTINUATION = re.compile(r"\\\r?\n")
IN_WORD = re.compile(r"[;&|]")
QUOTED_ESCAPE = re.compile(r'\\([$`"\\])')
QUOTED_TICK = re.compile(r"`(.)", re.S)
PLAIN = re.compile(r"[^\\'\"$`#<\n@(^]+")
ESCAPED_BLANK = frozenset(";&|()<>`")
ANSI_ESCAPE = re.compile(r"\\(x[0-9a-fA-F]{1,2}|u[0-9a-fA-F]{1,4}|U[0-9a-fA-F]{1,8}|[0-7]{1,3}|c.|.)", re.S)
ANSI_SIMPLE = {"a": "\a", "b": "\b", "e": "\x1b", "E": "\x1b", "f": "\f", "n": "\n", "r": "\r", "t": "\t", "v": "\v",
               "\\": "\\", "'": "'", '"': '"', "?": "?"}
NAMES = (("shell", re.compile(SHELL_NAME, re.I)), ("eval", re.compile(EVAL_NAME, re.I)), ("wsl", re.compile(WSL_NAME, re.I)))
NAME_MAX = 18
NAME_RUNS = re.compile(r"([\w.-]+)|[^\w.-]+")
SPACE_RUNS = re.compile(r"(\s+)|\S+")
TEE = re.compile(r"\btee$")
NESTED = -2
MAX_DEPTH = 8
MARKS = re.compile(r"""[$()'"`\\]""")
SIMPLE = re.compile(r"[\w \t./:,=+%@~-]*")
PS_TICK = re.compile(r"`(u\{[0-9a-fA-F]{1,6}\}|.)", re.S)
PS_SIMPLE = {"0": "\0", "a": "\a", "b": "\b", "e": "\x1b", "f": "\f", "n": "\n", "r": "\r", "t": "\t", "v": "\v"}
VALUE_BEFORE = re.compile(r"[<>=]")
EVENTS = re.compile(r"[;&|\n(`)]|\.(?=\s)")
COMMAND_STATE = ("found", "nonblank", "name", "shell", "value", "reopen", "flag", "flag_letters", "flag_c")
WORD_FED = "_"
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


class _Seen:
    """What the checks read of the text written so far, kept as it grows so a check costs only the text since the last one:
    whether the current command (the text after the last separator) has a word yet and holds a shell, eval or wsl word or a
    -c flag, and the last two words of the whole text."""

    def __init__(self) -> None:
        self.words = ["", ""]
        self.in_word = False
        self.last = ""
        self.stack: List[Tuple[dict, List[int]]] = []
        self.command()

    def command(self) -> None:
        self.found: Set[str] = set()
        self.nonblank = False
        self.name = ""
        self.shell = ""
        self.value = ""
        self.reopen = False
        self.flag, self.flag_letters, self.flag_c = "", True, False

    def feed(self, piece: str) -> None:
        for run in SPACE_RUNS.finditer(piece):
            if run.group(1):
                self.in_word = False
            elif self.in_word:
                self.words[1] = (self.words[1] + run.group())[-7:]
            else:
                self.words = [self.words[1], (" " + run.group())[-7:]]
                self.in_word = True
        pos = 0
        for found in EVENTS.finditer(piece):
            k, c = found.start(), found.group()
            before = piece[k - 1] if k else self.last
            if (c in "&|" and before and before in "<>" or piece.startswith("&>", k)
                    or c == "." and (self.nonblank or piece[pos:k].strip())):
                continue
            self.grow(piece[pos:k + (c == ")")])
            pos = k + 1
            if c == ")":
                self.close_paren()
            elif c == "(" and before == "$":
                self.stack.append((self.state(), [0]))
                self.command()
            else:
                if c == "(" and self.stack:
                    self.stack[-1][1][0] += 1
                self.command()
        self.grow(piece[pos:])
        self.last = piece[-1:] or self.last

    def state(self) -> dict:
        return {key: getattr(self, key) for key in COMMAND_STATE}

    def close_paren(self) -> None:
        """A `)` closing a subshell inside a substitution, or the substitution itself, after which the command that holds
        it reads on as it stood before the `$(`."""
        if not self.stack:
            return
        if self.stack[-1][1][0]:
            self.stack[-1][1][0] -= 1
            return
        for key, value in self.stack.pop()[0].items():
            setattr(self, key, value)

    def grow(self, text: str) -> None:
        for run in SPACE_RUNS.finditer(text):
            if run.group(1):
                self.close_name(run.group())
                self.close_flag()
                continue
            chunk = run.group()
            for part in NAME_RUNS.finditer(chunk):
                if part.group(1):
                    self.name = (self.name + part.group())[:NAME_MAX + 1]
                else:
                    self.close_name(part.group())
            rest = chunk if self.flag else chunk[1:]
            self.flag = (self.flag + chunk)[:4]
            self.flag_letters = self.flag_letters and bool(LETTERS.fullmatch(rest))
            self.flag_c = self.flag_c or "c" in rest.lower()
            self.nonblank = True

    def named(self) -> Set[str]:
        if not self.name or len(self.name) > NAME_MAX:
            return set()
        return {kind for kind, name in NAMES if name.fullmatch(self.name)}

    def close_name(self, after: str) -> None:
        """The name just ended by after; a shell name sets the shell that receives the command's strings when it is the
        first named, or the first after a shell's -c or /c, and is not a directory, a redirect target or a value."""
        kinds = self.named()
        if "shell" in kinds and (not self.shell or self.reopen) and not self.value and after[:1] not in "/\\":
            self.shell, self.reopen = self.name.lower(), False
        self.found |= kinds
        mark = VALUE_BEFORE.findall(after)
        if self.name or mark:
            self.value = mark[-1] if mark else ""
        elif after.isspace() and self.value == "=":
            self.value = ""
        self.name = ""

    def shell_mode(self) -> str:
        """How the shell that receives the command's strings reads one it runs: "ps", "cmd", "sh", or "" when none is
        named."""
        name = self.shell or (self.name.lower() if "shell" in self.named() and not self.value else "")
        name = name[:-4] if name.endswith(".exe") else name
        return "ps" if name in ("pwsh", "powershell") else "cmd" if name == "cmd" else "sh" if name else ""

    def flagged(self) -> bool:
        """A shell's -c (any letter cluster holding c) or cmd's /c or /k, which Git Bash passes written as //c."""
        return bool(self.flag) and (self.flag[0] == "-" and self.flag_letters and self.flag_c or self.flag.lower() in CMD_FLAGS)

    def close_flag(self) -> None:
        if self.flagged():
            self.found.add("flag")
            self.reopen = bool(self.shell)
        self.flag, self.flag_letters, self.flag_c = "", True, False

    def has(self, kind: str) -> bool:
        return kind in self.found or (self.flagged() if kind == "flag" else kind in self.named())

    def herestring_ahead(self) -> bool:
        return self.words[1].endswith("<<<")

    def target_ahead(self) -> bool:
        """A redirect or tee ends the text written so far."""
        last = self.words[1]
        return last.endswith(">") or bool(TEE.search(last)) or (last == " -a" and bool(TEE.search(self.words[0])))


class _Scan:
    def __init__(self, text: str, powershell: bool, targets: bool, expand_live: bool = False, all_live: bool = False,
                 unescape: bool = False, lift: bool = False, cmd: bool = False, joined: bool = False, glued: bool = False,
                 wide: bool = False):
        self.s, self.ps, self.targets, self.unescape = text, powershell, targets, unescape
        self.expand_live, self.all_live = expand_live or all_live, all_live
        self.lift, self.cmd, self.joined, self.glued, self.wide = lift, cmd, joined, glued, wide
        self.brace_end, self.ticks = -1, 0
        self.lifted: List[str] = []
        self.extras: List[Tuple[str, int]] = []
        self.substituted = self.coded = False
        self.out: List[str] = []
        self.seen = _Seen()
        self.i = 0
        self.open = self.heredoc_open = False
        self.pending: List[Tuple[str, bool, bool, bool]] = []
        self.pipes: Optional[List[Tuple[int, int]]] = None
        self.shells: Optional[List[Tuple[int, int]]] = None
        self.stops: List[int] = []
        self.lines: List[int] = []

    def emit(self, piece: str, word: bool = False) -> None:
        """Write piece; a word (an arithmetic, a code string or a substitution) is one word of the current command, so
        what it holds does not end the command or name its shell."""
        self.out.append(piece)
        self.seen.feed(WORD_FED if word else piece)

    def rest(self, start: int) -> None:
        """An unclosed quote or substitution: the rest stays as written, and the command is marked open."""
        self.open = True
        self.emit(self.s[start:])
        self.i = len(self.s)

    def sub(self, text: str, expand: bool = False, everything: bool = False, mode: str = "", nested: bool = False,
            glued: bool = False) -> str:
        """The live text of code inside the command, read as the shell of mode reads it ("ps", "cmd" or "sh"; "" for this
        one); a quote it leaves open keeps its rest as written but does not mark the command open, since a quoted string
        is read as code by its words alone. nested: the code is a substitution's, so the extras it finds sit a level deeper;
        glued: the code is a quoted part joined to a word before it, so a `#` it starts with is that word's."""
        ps, cmd = (mode == "ps", mode == "cmd") if mode else (self.ps, self.cmd)
        scan = _Scan(text, ps, self.targets, expand or self.expand_live, everything or self.wide, self.unescape, self.lift,
                     cmd, self.joined, glued, self.wide)
        if self.joined:
            scan.walk()
            found = "".join(scan.out)
            self.lifted += scan.lifted
        else:
            found = scan.run()
        self.substituted = self.substituted or scan.substituted
        self.coded = self.coded or scan.coded
        self.extras += [(code, level + nested) for code, level in scan.extras]
        if scan.heredoc_open:
            self.open = self.heredoc_open = True
        return found

    def code(self, text: str, ps_quoted: bool = False) -> str:
        """A string the shell runs, read with the escapes and quotes of the shell that receives it; a PowerShell
        double-quoted one given to bash, sh or cmd is read after PowerShell applies its backtick escapes."""
        mode = "" if self.all_live or self.seen.has("eval") else self.seen.shell_mode()
        if ps_quoted and mode in ("sh", "cmd"):
            text = _ps_unescape(text)
        glued = self.i > 0 and self.s[self.i - 1] not in WORD_END
        return self.sub(text, True, mode=mode, glued=glued)

    def code_string(self, quote: str, text: str, close: str, ps_quoted: bool = False) -> None:
        """A string the shell runs, its code between newlines, or with joined its code alone, as eval joins the parts of a
        word into one string; an empty or separator-only one stays as its text, so a word it ends keeps the boundary the
        shell reads."""
        self.coded = True
        if SEPARATOR_ONLY.fullmatch(text):
            self.emit(text, word=True)
        elif self.joined:
            self.emit(self.code(text, ps_quoted), word=True)
        else:
            self.emit(quote + "\n" + self.code(text, ps_quoted) + "\n" + close, word=True)

    def substitution(self, code: str, mark: str) -> str:
        """The text a substitution's code leaves in place: the code between newlines, or with lift a blank where it stood
        and the code after the whole command, so the words around it stay one command; each after the substitution's
        first character, its `$` or backtick, which a rule on a substitution in a string reads."""
        self.substituted = True
        if not self.lift:
            return mark + "\n" + code + "\n"
        self.lifted.append(code)
        return mark + " "

    def pipe_after(self, i: int) -> bool:
        """Whether the text from i to the next `;`, `&` or newline pipes into a shell."""
        if self.pipes is None:
            self.pipes = [(m.start(), m.end()) for m in PIPE_INTO_SHELL.finditer(self.s)]
            self.stops = [m.start() for m in STOPS.finditer(self.s)]
        k = bisect.bisect_left(self.pipes, (i, -1))
        if k == len(self.pipes):
            return False
        j = bisect.bisect_left(self.stops, i)
        return self.pipes[k][1] <= (self.stops[j] if j < len(self.stops) else len(self.s))

    def string_is_code(self, after: int = -1) -> bool:
        """A string the shell runs: eval's, a shell's -c or here-string, or text piped into a shell."""
        seen = self.seen
        if self.all_live or seen.has("eval"):
            return True
        if seen.has("shell") and (seen.has("flag") or seen.herestring_ahead()):
            return True
        return after >= 0 and self.pipe_after(after)

    def string_is_target(self) -> bool:
        """A quoted word a path or output rule reads: after a redirect or tee, after wsl, or the command word itself."""
        if not self.seen.nonblank or self.seen.has("wsl"):
            return True
        return self.targets and self.seen.target_ahead()

    def code_expansion(self) -> bool:
        return self.expand_live or self.string_is_code()

    def expansion(self, text: str, i: int) -> Optional[Tuple[str, int]]:
        """The code of a `$(...)` or backtick substitution starting at text[i] and the index after it; an arithmetic
        `$((...))` stays as written but for the substitutions in it."""
        if text.startswith("$((", i) and not self.ps and _arith_end(text, i + 3) != NESTED:
            end = _arith_end(text, i + 3)
            if end < 0:
                self.open = True
                return text[i:], len(text)
            return "$((" + self.arith_text(text[i + 3:end - 2]) + "))", end
        if text.startswith("$(", i):
            end = _paren_end(text, i + 2)
            kind = 2
        elif text[i] == "`" and not self.ps:
            end = _backtick_end(text, i + 1)
            kind = 1
        else:
            return None
        if end < 0:
            self.open = True
            return text[i:], len(text)
        return self.substitution(self.sub(text[i + kind:end], nested=True), text[i]), end + 1

    def single(self) -> None:
        s, i = self.s, self.i
        end = s.find("'", i + 1)
        if end < 0:
            self.rest(i)
            return
        inner = s[i + 1:end]
        if self.string_is_code(end + 1):
            self.code_string("'", inner, "'")
        elif self.string_is_target():
            self.emit("'" + inner + "'")
        else:
            self.emit(self.argument("'", inner, _blank(inner)))
        self.i = end + 1

    def argument(self, quote: str, inner: str, blanked: str) -> str:
        """A quoted word without whitespace is an argument the shell passes on, so its text stays with its separators blanked,
        and an empty one drops; a message or pattern is blanked."""
        if self.targets or any(c.isspace() for c in inner):
            return quote + blanked + quote
        if not inner:
            return ""
        word = IN_WORD.sub(" ", inner)
        if self.unescape and quote == '"':
            word = (QUOTED_TICK if self.ps else QUOTED_ESCAPE).sub(r"\1", word)
        return quote + word + quote if KEEP & set(word) else word

    def double(self) -> None:
        s, i = self.s, self.i
        end = _quote_end(s, i, self.ps)
        if end < 0:
            self.rest(i)
            return
        inner = s[i + 1:end] if self.ps else CONTINUATION.sub("", s[i + 1:end])
        if self.string_is_code(end + 1):
            code = inner if self.ps else re.sub(r'\\(["\\$`])', r"\1", inner)
            self.code_string('"', code, '"', self.ps)
            if not self.cmd:
                self.extras += [(code, 1) for code in _substitutions(inner, self.ps)]
        elif self.string_is_target():
            self.emit(s[i:end + 1])
        elif not self.targets and ("$(" in inner or "`" in inner and not self.ps) and not self.literal_space(inner):
            self.emit('"' + self.blanked(inner, keep=True) + '"')
        else:
            self.emit(self.argument('"', inner, self.blanked(inner)))
        self.i = end + 1

    def literal_space(self, text: str) -> bool:
        """Whether a double-quoted string holds whitespace outside its substitutions: a message, not one word."""
        i = 0
        while i < len(text):
            if text.startswith("$((", i) and not self.ps and _arith_end(text, i + 3) != NESTED:
                end = _arith_end(text, i + 3) - 1
                if end < 0:
                    return True
                i = end + 1
            elif text.startswith("$(", i) or text[i] == "`" and not self.ps:
                end = _paren_end(text, i + 2) if text[i] == "$" else _backtick_end(text, i + 1)
                if end < 0:
                    return True
                i = end + 1
            elif text[i] == ("`" if self.ps else "\\"):
                i += 2
            elif text[i].isspace():
                return True
            else:
                i += 1
        return False

    def blanked(self, text: str, keep: bool = False) -> str:
        """A double-quoted string's text with only its substitutions live; keep leaves the rest of one word as written
        (as `"$(git rev-parse --git-dir)/hooks"`), its `;`, `&` and `|` blanked."""
        parts, i = [], 0
        escape = "`" if self.ps else "\\"
        while i < len(text):
            found = self.expansion(text, i)
            if found is not None:
                parts.append(found[0])
                i = found[1]
            elif text[i] == escape:
                parts.append(text[i] + (IN_WORD.sub(" ", text[i + 1:i + 2]) if keep else _blank(text[i + 1:i + 2])))
                i += 2
            else:
                parts.append(IN_WORD.sub(" ", text[i]) if keep else _blank(text[i]))
                i += 1
        return "".join(parts)

    def ansi(self) -> None:
        s = self.s
        i = _ansi_end(s, self.i + 2)
        if i < 0:
            self.rest(self.i)
            return
        raw = s[self.i + 2:i]
        text = _ansi(raw)
        if self.string_is_code(i + 1):
            self.code_string("$'", text, "'")
        elif self.targets or any(c.isspace() for c in text):
            self.emit("$'" + _blank(raw) + "'")
        else:
            self.emit(self.argument("'", text, ""))
        self.i = i + 1

    def here_string(self, head: "re.Match[str]") -> None:
        """A PowerShell here-string: code when the shell runs it, else blanked but for an expandable one's substitutions."""
        quote = head.group(1)
        close = re.compile(r"^[ \t]*" + quote + "@", re.M).search(self.s, head.end())
        if close is None:
            self.rest(self.i)
            return
        inner = self.s[head.end():close.start()]
        if self.string_is_code(close.end()):
            self.emit("@" + quote + "\n" + self.code(inner) + "\n" + quote + "@")
            self.extras += [(code, 1) for code in _substitutions(inner, self.ps)] if quote == '"' else []
        else:
            self.emit("@" + quote + (self.blanked(inner) if quote == '"' else _blank(inner)) + quote + "@")
        self.i = close.end()

    def block_comment(self) -> None:
        end = self.s.find("#>", self.i + 2)
        if end < 0:
            self.rest(self.i)
            return
        self.emit(" ")
        self.i = end + 2

    def escape(self) -> None:
        """An escape outside quotes. A line continuation joins its lines (PowerShell's reads as a space); any other escape
        stays as written, or with unescape stands for the character it escapes, a separator or space blanked."""
        s, i = self.s, self.i
        ahead = s[i + 1:i + 2]
        if ahead == "\n" or s.startswith("\r\n", i + 1):
            self.i = i + (2 if ahead == "\n" else 3)
            if self.ps:
                self.emit(" ")
            return
        if not self.unescape or not ahead:
            self.emit(s[i:i + 2])
        else:
            self.emit(" " if ahead in ESCAPED_BLANK or ahead.isspace() else ahead)
        self.i = i + 2

    def code_substitution(self) -> None:
        """A `$(...)` or backtick substitution in code the shell evaluates: its quoted words are live too."""
        s, i = self.s, self.i
        kind = 2 if s.startswith("$(", i) else 1
        end = _paren_end(s, i + 2) if kind == 2 else _backtick_end(s, i + 1)
        if end < 0:
            self.rest(i)
            return
        self.emit(self.substitution(self.sub(s[i + kind:end], True, True, nested=True), s[i]), word=True)
        self.i = end + 1

    def process_substitution(self) -> None:
        """A `<(...)` or `>(...)` given to a shell or eval, whose output the shell runs: its quoted words are code too, read
        after the whole command, with a blank where it stood so the words around it stay one command."""
        end = _paren_end(self.s, self.i + 2)
        if end < 0:
            self.rest(self.i)
            return
        self.lifted.append(self.sub(self.s[self.i + 2:end], True, True, nested=True))
        self.emit(" ")
        self.i = end + 1

    def arithmetic(self) -> None:
        """An arithmetic `$((...))` or `((...))` that closes as `))`, kept as written but for the substitutions in it: a `<<`
        in it is a shift, not a heredoc; one whose inner parenthesis closes first is read as the subshells or substitution
        bash reads it as. One left open marks the command open and the text after it is read as code."""
        start = self.i + (3 if self.s[self.i] == "$" else 2)
        end = _arith_end(self.s, start)
        if end < 0:
            self.open = True
            self.emit(self.s[self.i:start])
            self.i = start
            return
        self.emit(self.s[self.i:start] + self.arith_text(self.s[start:end - 2]) + "))", word=True)
        self.i = end

    def arith_text(self, text: str) -> str:
        """An arithmetic expression as written but for the substitutions in it, which bash runs: each read as code."""
        parts, i = [], 0
        while i < len(text):
            found = self.expansion(text, i) if text[i] in "$`" else None
            if found is not None:
                parts.append(found[0])
                i = found[1]
            else:
                parts.append(text[i:i + 2] if text[i] == "\\" else text[i])
                i += 2 if text[i] == "\\" else 1
        return "".join(parts)

    def comment(self) -> None:
        """A comment, to its line's end, or inside an open backtick to the backtick closing it, as bash ends it there."""
        end = self.s.find("\n", self.i)
        end = len(self.s) if end < 0 else end
        tick = _backtick_end(self.s, self.i) if self.ticks % 2 else -1
        self.i = tick if 0 <= tick < end else end

    def shell_ahead(self, i: int) -> bool:
        """Whether a shell or eval word follows i on its line."""
        if self.shells is None:
            self.shells = [(m.start(), m.end()) for m in SHELL_OR_EVAL.finditer(self.s)]
            self.lines = [m.start() for m in re.finditer("\n", self.s)]
        k = bisect.bisect_left(self.shells, (i, -1))
        if k == len(self.shells):
            return False
        j = bisect.bisect_left(self.lines, i)
        return self.shells[k][1] <= (self.lines[j] if j < len(self.lines) else len(self.s))

    def heredoc(self, head: _Head) -> None:
        shell = self.wide or self.seen.has("shell") or self.seen.has("eval") or self.shell_ahead(head.end)
        self.pending.append((head.word, head.tabs, head.quoted, shell))
        self.emit("<<" + " " * (head.end - self.i - 2))
        self.i = head.end

    def bodies(self) -> None:
        """The bodies of the heredocs opened on the line just ended; one whose delimiter never comes marks the command
        open, since its body would swallow every line after it, and is read as code so the refusal names any rule in it."""
        s = self.s
        self.emit("\n")
        self.i += 1
        for delimiter, tabs, quoted, shell in self.pending:
            end, after = _body(s, self.i, delimiter, tabs)
            if end == len(s):
                self.open = self.heredoc_open = True
            body = s[self.i:end]
            if shell or end == len(s):
                self.emit(self.sub(body) + "\n")
            elif not quoted:
                self.emit(self.blanked_body(CONTINUATION.sub("", body)) + "\n")
            if shell and not quoted:
                self.extras += [(code, 1) for code in _substitutions(CONTINUATION.sub("", body), self.ps)]
            self.i = after
        self.pending = []

    def blanked_body(self, body: str) -> str:
        found = []
        i = 0
        while i < len(body):
            hit = self.expansion(body, i)
            if hit is None:
                i += 2 if body[i] == "\\" else 1
            else:
                found.append(hit[0])
                i = hit[1]
        return "".join(found)

    def brace_ahead(self) -> int:
        """The index of the `}` closing the `${` at self.i, -1 when none does, or NESTED for a PowerShell one spanning a line,
        which is read as plain text (a `#` in it a comment), the reading that refuses more."""
        end = _brace_end(self.s, self.i + 2, self.ps)
        return NESTED if self.ps and end >= 0 and "\n" in self.s[self.i:end] else end

    def comment_start(self) -> bool:
        """A `#` that starts a comment: at a word's start, not after an escape or inside `${...}`; cmd has none."""
        return (not self.cmd and self.i >= self.brace_end
                and _comment_at(self.s, self.i, 0, COMMENT_AFTER, "`" if self.ps else "\\", self.glued))

    def arithmetic_ahead(self, c: str) -> bool:
        if self.ps or self.cmd:
            return False
        if c == "$":
            return self.s.startswith("$((", self.i) and _arith_end(self.s, self.i + 3) != NESTED
        return (c == "(" and self.s.startswith("((", self.i) and (self.i == 0 or self.s[self.i - 1] in " \t\n;&|(")
                and _arith_end(self.s, self.i + 2) != NESTED)

    def step(self, c: str) -> None:
        """One construct at self.i that is not an escape or a quote."""
        s = self.s
        here = _head(s, self.i) if c == "<" and not self.ps and not self.cmd else None
        if self.arithmetic_ahead(c):
            self.arithmetic()
        elif (c in "<>" and s.startswith("(", self.i + 1) and not self.ps
              and (self.seen.has("shell") or self.seen.has("eval") or self.wide)):
            self.process_substitution()
        elif s.startswith("<<<", self.i):
            self.emit("<<<")
            self.i += 3
        elif c == "$" and s.startswith("$'", self.i) and not self.ps and not self.cmd:
            self.ansi()
        elif c == "$" and s.startswith('$"', self.i) and not self.ps and not self.cmd:
            self.i += 1
        elif (s.startswith("$(", self.i) or c == "`" and not self.ps) and self.code_expansion():
            self.code_substitution()
        elif c == "$" and s.startswith("${", self.i) and not self.cmd and self.brace_ahead() != NESTED:
            end = self.brace_ahead()
            if end < 0:
                self.rest(self.i)
                return
            self.brace_end = max(self.brace_end, end)
            self.emit("${")
            self.i += 2
        elif c == "#" and self.comment_start():
            self.comment()
        elif here:
            self.heredoc(here)
        elif c == "\n" and self.pending:
            self.bodies()
        elif self.ps and s.startswith("<#", self.i):
            self.block_comment()
        elif self.ps and c == "@" and HERE_STRING.match(s, self.i):
            self.here_string(HERE_STRING.match(s, self.i))
        else:
            plain = PLAIN.match(s, self.i)
            piece = plain.group() if plain else c
            self.ticks += piece == "`" and not self.ps and not self.cmd
            self.emit(piece.replace("&>", "& >") if self.cmd else piece)
            self.i += len(piece)

    def run(self) -> str:
        self.walk()
        return "".join(self.out) + "".join("\n" + code for code in self.lifted)

    def walk(self) -> None:
        s, n = self.s, len(self.s)
        while self.i < n:
            c = s[self.i]
            if self.cmd and c in "^'":
                self.cmd_char(c)
            elif c == ("`" if self.ps else "\\"):
                self.escape()
            elif c == "'":
                self.single()
            elif c == '"':
                self.double()
            else:
                self.step(c)

    def cmd_char(self, c: str) -> None:
        """cmd's `^` escape (with unescape the character it escapes stands, a separator or space blanked) and its `'`,
        which quotes nothing for cmd; with unescape a `'` drops, as an MSYS program such as sed reads its arguments."""
        s, i = self.s, self.i
        ahead = s[i + 1:i + 2] if c == "^" else ""
        if c == "'" and self.unescape:
            self.i = i + 1
            return
        if not ahead or not self.unescape:
            piece = s[i:i + 1 + len(ahead)]
        else:
            piece = " " if ahead in ESCAPED_BLANK or ahead.isspace() else ahead
        self.emit(piece)
        self.i = i + 1 + len(ahead)


class Reading(NamedTuple):
    texts: Tuple[str, ...]
    closed: bool
    deep: bool = False


def live(command: str, powershell: bool = False, targets: bool = False, expand_live: bool = False, all_live: bool = False) -> str:
    """The command with its inert text blanked; targets keeps a quoted word right after a redirect or tee.
    expand_live keeps the quoted words of its substitutions, all_live every quoted word; one too deep stays as written."""
    try:
        return _Scan(command, powershell, targets, expand_live, all_live).run()
    except TooDeep:
        return command


GIT_CALL = re.compile(r"""(?i)(?<![\w.$-])(?:(["'])(?:[^"'\n]*[\\/])?git(?:\.exe)?\1|(?:[^\s;&|"'()<>]*[\\/])?git(?:\.exe)?)(?=\s)""")
GIT_TOKEN = re.compile(r"""[ \t]+((?:\\.|'[^']*'|"(?:\\.|[^"\\])*"|[^\s;&|'"\\])+)""", re.S)
GIT_VALUE_GLOBALS = frozenset(["-c", "-C", "--git-dir", "--work-tree", "--namespace", "--config-env", "--super-prefix",
                               "--attr-source"])
GIT_SKIP = re.compile(r"""[ \t]+(?:(?:\d+|&)?(?:>>?|<)[&|]?[ \t]*(?:\\.|'[^']*'|"(?:\\.|[^"\\])*"|[^\s;&|'"\\()<>])+"""
                      r"""|\$\([^()\n]*\)|`[^`\n]*`)(?=\s)""")


def bare(text: str) -> str:
    """The text with each redirect that holds `&` or `|` (`2>&1`, `&>`, `>&2`, `>|`) blanked, so a flag or ref after it
    stays in the same command."""
    return REDIRECT.sub(lambda found: " " * len(found.group()), text)


def git_calls(text: str) -> str:
    """The text with each git call spelled `git <subcommand>`: a quoted or path-qualified git or git.exe read as git, and
    the global options before the subcommand (a separate value with them, as `-C dir`, `--work-tree dir`) dropped, and
    with them each redirect (`2> log`, `>&2`) and unquoted `$(...)` or backtick word, which the shell takes out of the
    words wherever it stands."""
    out, last = [], 0
    for call in GIT_CALL.finditer(text):
        if call.start() < last:
            continue
        pos = call.end()
        while True:
            skip = GIT_SKIP.match(text, pos)
            if skip:
                pos = skip.end()
                continue
            token = GIT_TOKEN.match(text, pos)
            word = token.group(1).strip("'\"") if token else ""
            if not word.startswith("-"):
                break
            pos = token.end()
            if word in GIT_VALUE_GLOBALS:
                value = GIT_TOKEN.match(text, pos)
                pos = value.end() if value else pos
        out += [text[last:call.start()], "git"]
        last = pos
    return "".join(out) + text[last:]


AT_COMMAND = (r"(?:^|[\n;&|({`!]|\b(?:then|do|else|elif|if|while|until|exec|command|time|builtin|sudo|doas|env|nohup|xargs)"
              r"[ \t])[ \t]*(?:\w+=[^\s;&|]*[ \t]+)*[\"']?(?:[\w.:~-]*[/\\])*")
WRAPPED = re.compile(
    AT_COMMAND + r"(?:python[\d.]*|pythonw|py|pypy[\d.]*|node(?:js)?|deno|bun|perl|ruby|php|lua(?:jit)?|rscript|r|osascript)"
    r"(?:\.exe)?[\"']?[ \t][^\n;&|]*?(?<=\s)(?:-[a-z]*[ceEr]|-p|--(?:eval|print|command|run|execute))(?![\w-])"
    "|" + AT_COMMAND + r"(?:tclsh[\d.]*|wish[\d.]*|expect|awk|gawk|mawk|nawk|busybox|sed|gsed|vim?|nvim|ex|view|make|gmake"
    r"|trap|ssh|xargs|parallel|watch|start-process|start|saps|runas|schtasks|at|crontab|read|readarray|mapfile)"
    r"(?:\.exe)?[\"']?(?![\w.-])"
    "|" + AT_COMMAND + r"(?:su|runuser|script|flock|npm|npx|pnpm|yarn)(?:\.exe)?[\"']?[ \t][^\n;&|]*?(?<=\s)"
    r"(?:-[a-z]*c|--(?:command|call|shell))(?![\w-])"
    r"|(?<![\w.$-])env(?:\.exe)?[ \t][^\n;&|]*?(?<=\s)(?:-[a-z]*S|--split-string)"
    r"|(?-i:\b(?:PROMPT_COMMAND|BASH_ENV|ENV|GIT_EXTERNAL_DIFF|GIT_SSH(?:_COMMAND)?|GIT_(?:PAGER|EDITOR|SEQUENCE_EDITOR|ASKPASS)"
    r"|SSH_ASKPASS|PAGER|EDITOR|VISUAL|LESSOPEN|GIT_CONFIG_PARAMETERS)\b)"
    r"|\$\{?(?:SHELL|COMSPEC|BASH)\b|%COMSPEC%"
    r"|\b(?:alias|pager|filter|difftool|mergetool|diff|merge|credential)\.\w"
    r"|\bcore\.(?:pager|sshcommand|editor|fsmonitor|hookspath|askpass)\b|\bsequence\.editor\b|\binteractive\.difffilter\b"
    r"|\bgpg\.program\b|\bremote\.[^\s=]*\.(?:uploadpack|receivepack)\b"
    r"|\bgit\b[^\n;&|]*\b(?:rebase\b[^\n;&|]*\s(?:-[a-z]*x|--exec)\b|submodule\b[^\n;&|]*\bforeach\b|bisect\s+run\b)"
    "|" + AT_COMMAND + r"(?:\$[\w{(\n]|`(?![\s;&|)`]|$))"
    r"|\b(?:eval|iex|invoke-expression|source)\b[^\n;&|]*[$`]|&[ \t]*[\"']?\$"
    r"|(?<![\w.$-])(?:source|\.)[ \t]+[<>]\("
    r"|\d<<|<&[ \t]*\d|<<[^\n]*\|[ \t]*\r?\n|\(\)[ \t]*\{|\bfunction\s"
    r"|(?<![\w.$-])cmd(?:\.exe)?\b[^\n;&|]*\s//?r\b", re.I)
WRITTEN = re.compile(r"""(?:\d?>>?\|?|\btee(?:\s+-a)?|\b(?:set-content|add-content|out-file|cp|mv|install)\b[^\n;&|]*?)\s*["']?"""
                     r"""([\w.~:/\\-]+)""", re.I)
ENCODED = re.compile(r"""(?i)\b(?:pwsh|powershell)(?:\.exe)?\b[^\n;&|]*?\s[-/](?:e|ec|en\w*)(?:[ \t]+|:)["']?([^\s"';&|]*)""")


def _wide(texts: Tuple[str, ...], powershell: bool) -> bool:
    """Whether the live text (quoted messages blanked) may hand code to something that runs it where the readings do not
    look: an interpreter's or runner's code argument, a variable or substitution run as code, a hook a variable or git
    setting names, heredoc text moved through a pipe, a group, a read loop, a function or a descriptor, or a file the
    command writes and then names again; such a command is read again with every quoted word and heredoc body as code."""
    for text in texts:
        text = text.replace("`", " ") if powershell else text
        if WRAPPED.search(text) or "<<" in text and SHELL_OR_EVAL.search(text):
            return True
        for found in WRITTEN.finditer(text):
            name = found.group(1).replace("\\", "/").rsplit("/", 1)[-1]
            if len(name) > 1 and name.lower() not in ("null", "nul", "dev", "-") and name in text[found.end():]:
                return True
    return False


def _encoded(texts: Tuple[str, ...]) -> Tuple[List[str], bool]:
    """The code of each PowerShell -EncodedCommand in the live text, decoded, and whether every one decoded."""
    found, ok = [], True
    for text in texts:
        for hit in ENCODED.finditer(text):
            try:
                found.append(base64.b64decode(hit.group(1), validate=True).decode("utf-16-le"))
            except (ValueError, UnicodeDecodeError):
                ok = False
    return found, ok


def read(command: str, powershell: bool = False) -> Reading:
    """read_plain's reading, with two more where the shell may run code it does not show: when the command may hand code to
    an interpreter, a runner, a variable or a file it writes (_wide), every quoted word and heredoc body read as code too;
    and each PowerShell -EncodedCommand decoded and read, one that does not decode leaving the command unread."""
    reading = read_plain(command, powershell)
    if reading.deep:
        return reading
    texts, closed = list(reading.texts), reading.closed
    first = reading.texts[:2]
    codes, decoded = _encoded(first)
    closed = closed and decoded
    if _wide(first, powershell):
        try:
            scans = [_Scan(command, powershell, False, all_live=True, unescape=unescape, wide=True) for unescape in (False, True)]
            wide = [scan.run() for scan in scans]
        except TooDeep:
            return Reading(reading.texts, False, True)
        texts += wide + [git_calls(bare(text)) for text in wide]
        codes += [code for scan in scans for code, _ in scan.extras]
    for code in codes:
        more = read_plain(code, powershell)
        if more.deep:
            return Reading(tuple(dict.fromkeys(texts + list(more.texts))), False, True)
        texts += more.texts
    return Reading(tuple(dict.fromkeys(texts)), closed)


def read_plain(command: str, powershell: bool = False) -> Reading:
    """The live texts of _read, and of each substitution the shell expands in a string it then runs as code or in an
    unquoted heredoc body fed to a shell (where quotes inside do not stop it), each read on its own as a separate command,
    so these only add texts. Each distinct code is read once, at the depth of the substitutions around it; when they
    nest past MAX_DEPTH, or quotes in one code do (read as written, marks blanked), it stops: closed False, deep True."""
    texts, closed, pending, seen = [], True, [(command, 0)], set()
    while pending:
        code, depth = pending.pop()
        try:
            reading, extras = _simple(code) if depth and SIMPLE.fullmatch(code) else _read(code, powershell)
        except TooDeep:
            return Reading(tuple(dict.fromkeys(texts + [code, git_calls(MARKS.sub(" ", code))])), False, True)
        texts += reading.texts
        closed = closed and (reading.closed or depth > 0)
        if any(depth + level > MAX_DEPTH for _, level in extras):
            return Reading(tuple(dict.fromkeys(texts)), False, True)
        for extra, level in extras:
            if extra not in seen:
                seen.add(extra)
                pending.append((extra, depth + level))
    return Reading(tuple(dict.fromkeys(texts)), closed)

def _simple(command: str) -> Tuple[Reading, List[Tuple[str, int]]]:
    """_read of a command of words alone (no quote, escape, substitution, redirect, separator or comment), which is the
    command itself and its git calls, without the scans."""
    return Reading(tuple(dict.fromkeys((command, git_calls(command)))), True), []


def _read(command: str, powershell: bool = False) -> Tuple[Reading, List[Tuple[str, int]]]:
    """The live texts a deny rule matches: the command with each escape outside quotes as written (a Windows path keeps its
    backslashes) and with each one read as the shell reads it; when a quoted word holds a substitution, each again with
    the substitution's code moved after the command, so the words around it stay one command; when a string is code, each
    again with each such string's code joined to the words around it, as eval joins them; and each of these with its
    `&` or `|` redirects blanked, and each with its git calls spelled `git <subcommand>`. A rule hit in any text counts, so a
    text added here only widens what is read. closed is False when a quote, heredoc, here-string, block comment or
    substitution is left open, a command the shell does not run as written."""
    scans = [_Scan(command, powershell, False), _Scan(command, powershell, False, unescape=True)]
    texts = [scan.run() for scan in scans]
    if any(scan.substituted for scan in scans):
        texts += [_Scan(command, powershell, False, unescape=unescape, lift=True).run() for unescape in (False, True)]
    if any(scan.coded for scan in scans):
        lifts = (False, True) if any(scan.substituted for scan in scans) else (False,)
        texts += [_Scan(command, powershell, False, unescape=unescape, lift=lift, joined=True).run()
                  for unescape in (False, True) for lift in lifts]
    widened = [bare(text) for text in texts]
    texts += widened + [git_calls(text) for text in dict.fromkeys(texts + widened)]
    return Reading(tuple(dict.fromkeys(texts)), not any(scan.open for scan in scans)), scans[0].extras + scans[1].extras
