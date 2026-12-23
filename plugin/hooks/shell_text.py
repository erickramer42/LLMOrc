"""The text of a shell command that runs, read the way the shell reads it: line continuations joined, quoted text that holds whitespace, heredoc bodies fed to a non-shell command, here-strings and comments blanked, an empty quote pair inside a word dropped and a quoted word's `;`, `&` and `|` blanked; quoted words, a quoted command word, `$(...)`, backticks, `bash -c` and `eval` strings, text piped into a shell, wsl targets and shell heredocs stay."""

import bisect
import re
from typing import List, NamedTuple, Optional, Set, Tuple

KEEP = frozenset("\\$`")
SEPARATORS = re.compile(r"[;&|\n(`]")
SHELL_NAME = r"(?:bash|sh|zsh|dash|ksh|pwsh|powershell|cmd)(?:\.exe)?"
EVAL_NAME = r"(?:eval|iex|invoke-expression)"
WSL_NAME = r"wsl(?:\.exe)?"
SHELL_WORD = re.compile(r"(?<![\w.-])(?:[\w.-]*[/\\])?" + SHELL_NAME + r"(?![\w.-])", re.I)
EVAL_WORD = re.compile(r"(?<![\w.-])" + EVAL_NAME + r"(?![\w.-])", re.I)
SHELL_OR_EVAL = re.compile(SHELL_WORD.pattern + "|" + EVAL_WORD.pattern, re.I)
PIPE_INTO_SHELL = re.compile(r"(?<!\|)\|(?!\|)\s*(?:(?:sudo|env|exec|command|nohup|xargs)(?:\s+-[^\s;&|]+|\s+\w+=[^\s;&|]*)*\s+)*"
                             r"(?:[\w.:-]*[/\\])*(?:" + SHELL_NAME + "|" + EVAL_NAME + r")(?![\w.-])", re.I)
STOPS = re.compile(r"[;&\n]")
LETTERS = re.compile(r"[a-z]*", re.I)
HEREDOC = re.compile(r"""<<(-?)[ \t]*(?:'([^'\n]*)'|"([^"\n]*)"|(\\?)([\w.-]+))""")
HERE_STRING = re.compile(r"@(['\"])[ \t]*\r?\n")
CONTINUATION = re.compile(r"\\\r?\n")
IN_WORD = re.compile(r"[;&|]")
QUOTED_ESCAPE = re.compile(r'\\([$`"\\])')
QUOTED_TICK = re.compile(r"`(.)", re.S)
PLAIN = re.compile(r"[^\\'\"$`#<\n@]+")
ESCAPED_BLANK = frozenset(";&|()<>`")
ANSI_ESCAPE = re.compile(r"\\(x[0-9a-fA-F]{1,2}|u[0-9a-fA-F]{1,4}|U[0-9a-fA-F]{1,8}|[0-7]{1,3}|c.|.)", re.S)
ANSI_SIMPLE = {"a": "\a", "b": "\b", "e": "\x1b", "E": "\x1b", "f": "\f", "n": "\n", "r": "\r", "t": "\t", "v": "\v",
               "\\": "\\", "'": "'", '"': '"', "?": "?"}
NAMES = (("shell", re.compile(SHELL_NAME, re.I)), ("eval", re.compile(EVAL_NAME, re.I)), ("wsl", re.compile(WSL_NAME, re.I)))
NAME_MAX = 18
NAME_RUNS = re.compile(r"([\w.-]+)|[^\w.-]+")
SPACE_RUNS = re.compile(r"(\s+)|\S+")
TEE = re.compile(r"\btee$")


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


def _quote_end(text: str, i: int, powershell: bool) -> int:
    """The index of the quote closing the one at i, or -1; a substitution inside a double quote may hold quotes."""
    quote, i = text[i], i + 1
    escape = "`" if powershell else "\\"
    while i < len(text):
        c = text[i]
        if c == quote:
            return i
        if quote == '"' and text.startswith("$(", i):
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


def _delimiter(match: "re.Match[str]") -> Tuple[str, bool, bool]:
    """The word, whether leading tabs are stripped, and whether the word was quoted, of a heredoc head."""
    quoted = match.group(2) if match.group(2) is not None else match.group(3)
    word = quoted if quoted is not None else match.group(5)
    return word, match.group(1) == "-", quoted is not None or bool(match.group(4))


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


def _paren_end(text: str, i: int) -> int:
    """The index of the parenthesis closing the one just before i, or -1."""
    depth, pending = 1, []
    while i < len(text):
        c = text[i]
        if c == "\\":
            i += 2
            continue
        if c in "'\"":
            end = _quote_end(text, i, False)
            if end < 0:
                return -1
            i = end
        elif text.startswith("<<<", i):
            i += 2
        elif c == "<" and HEREDOC.match(text, i):
            head = HEREDOC.match(text, i)
            pending.append(_delimiter(head)[:2])
            i = head.end()
            continue
        elif c == "\n" and pending:
            for word, tabs in pending:
                i = _body(text, i + 1, word, tabs)[1] - 1
            pending = []
        elif c == "(":
            depth += 1
        elif c == ")":
            depth -= 1
            if depth == 0:
                return i
        i += 1
    return -1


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
        self.command()

    def command(self) -> None:
        self.found: Set[str] = set()
        self.nonblank = False
        self.name = ""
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
        parts = SEPARATORS.split(piece)
        if len(parts) > 1:
            self.command()
        self.grow(parts[-1])

    def grow(self, text: str) -> None:
        for run in NAME_RUNS.finditer(text):
            if run.group(1):
                self.name = (self.name + run.group())[:NAME_MAX + 1]
            else:
                self.close_name()
        for run in SPACE_RUNS.finditer(text):
            if run.group(1):
                self.close_flag()
                continue
            chunk = run.group()
            rest = chunk if self.flag else chunk[1:]
            self.flag = (self.flag + chunk)[:3]
            self.flag_letters = self.flag_letters and bool(LETTERS.fullmatch(rest))
            self.flag_c = self.flag_c or "c" in rest.lower()
            self.nonblank = True

    def named(self) -> Set[str]:
        if not self.name or len(self.name) > NAME_MAX:
            return set()
        return {kind for kind, name in NAMES if name.fullmatch(self.name)}

    def close_name(self) -> None:
        self.found |= self.named()
        self.name = ""

    def flagged(self) -> bool:
        return bool(self.flag) and (self.flag[0] == "-" and self.flag_letters and self.flag_c or self.flag.lower() == "/c")

    def close_flag(self) -> None:
        if self.flagged():
            self.found.add("flag")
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
                 unescape: bool = False):
        self.s, self.ps, self.targets, self.unescape = text, powershell, targets, unescape
        self.expand_live, self.all_live = expand_live or all_live, all_live
        self.out: List[str] = []
        self.seen = _Seen()
        self.i = 0
        self.open = False
        self.pending: List[Tuple[str, bool, bool, bool]] = []
        self.pipes: Optional[List[Tuple[int, int]]] = None
        self.shells: Optional[List[Tuple[int, int]]] = None
        self.stops: List[int] = []
        self.lines: List[int] = []

    def emit(self, piece: str) -> None:
        self.out.append(piece)
        self.seen.feed(piece)

    def rest(self, start: int) -> None:
        """An unclosed quote or substitution: the rest stays as written, and the command is marked open."""
        self.open = True
        self.emit(self.s[start:])
        self.i = len(self.s)

    def sub(self, text: str, expand: bool = False, everything: bool = False) -> str:
        """The live text of code inside the command; a quote it leaves open keeps its rest as written but does not mark the
        command open, since a quoted string is read as code by its words alone."""
        return _Scan(text, self.ps, self.targets, expand or self.expand_live, everything, self.unescape).run()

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
        """The code of a `$(...)` or backtick substitution starting at text[i] and the index after it."""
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
        return "\n" + self.sub(text[i + kind:end]) + "\n", end + 1

    def single(self) -> None:
        s, i = self.s, self.i
        end = s.find("'", i + 1)
        if end < 0:
            self.rest(i)
            return
        inner = s[i + 1:end]
        if self.string_is_code(end + 1):
            self.emit("'\n" + self.sub(inner, True) + "\n'")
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
            self.emit('"\n' + self.sub(code, True) + '\n"')
        elif self.string_is_target():
            self.emit(s[i:end + 1])
        else:
            self.emit(self.argument('"', inner, self.blanked(inner)))
        self.i = end + 1

    def blanked(self, text: str) -> str:
        """A double-quoted string's text with only its substitutions live."""
        parts, i = [], 0
        escape = "`" if self.ps else "\\"
        while i < len(text):
            found = self.expansion(text, i)
            if found is not None:
                parts.append(found[0])
                i = found[1]
            elif text[i] == escape:
                parts.append(text[i] + _blank(text[i + 1:i + 2]))
                i += 2
            else:
                parts.append(_blank(text[i]))
                i += 1
        return "".join(parts)

    def ansi(self) -> None:
        s, i = self.s, self.i + 2
        while i < len(s) and s[i] != "'":
            i += 2 if s[i] == "\\" else 1
        if i >= len(s):
            self.rest(self.i)
            return
        raw = s[self.i + 2:i]
        text = _ansi(raw)
        if self.string_is_code(i + 1):
            self.emit("$'\n" + self.sub(text, True) + "\n'")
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
            self.emit("@" + quote + "\n" + self.sub(inner, True) + "\n" + quote + "@")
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
        self.emit("\n" + self.sub(s[i + kind:end], True, True) + "\n")
        self.i = end + 1

    def comment(self) -> None:
        end = self.s.find("\n", self.i)
        self.i = len(self.s) if end < 0 else end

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

    def heredoc(self, match: "re.Match[str]") -> None:
        shell = self.seen.has("shell") or self.seen.has("eval") or self.shell_ahead(match.end())
        self.pending.append((*_delimiter(match), shell))
        self.emit("<<" + " " * (match.end() - match.start() - 2))
        self.i = match.end()

    def bodies(self) -> None:
        s = self.s
        self.emit("\n")
        self.i += 1
        for delimiter, tabs, quoted, shell in self.pending:
            end, after = _body(s, self.i, delimiter, tabs)
            body = s[self.i:end]
            if shell:
                self.emit(self.sub(body) + "\n")
            elif not quoted:
                self.emit(self.blanked_body(body) + "\n")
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

    def comment_start(self) -> bool:
        return self.i == 0 or self.s[self.i - 1] in " \t\n;&|("

    def step(self, c: str) -> None:
        """One construct at self.i that is not an escape or a quote."""
        s = self.s
        here = HEREDOC.match(s, self.i) if c == "<" and not self.ps else None
        if s.startswith("<<<", self.i):
            self.emit("<<<")
            self.i += 3
        elif c == "$" and s.startswith("$'", self.i) and not self.ps:
            self.ansi()
        elif c == "$" and s.startswith('$"', self.i) and not self.ps:
            self.i += 1
        elif (s.startswith("$(", self.i) or c == "`" and not self.ps) and self.code_expansion():
            self.code_substitution()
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
            self.emit(piece)
            self.i += len(piece)

    def run(self) -> str:
        s, n = self.s, len(self.s)
        while self.i < n:
            c = s[self.i]
            if c == ("`" if self.ps else "\\"):
                self.escape()
            elif c == "'":
                self.single()
            elif c == '"':
                self.double()
            else:
                self.step(c)
        return "".join(self.out)


class Reading(NamedTuple):
    texts: Tuple[str, ...]
    closed: bool


def live(command: str, powershell: bool = False, targets: bool = False, expand_live: bool = False, all_live: bool = False) -> str:
    """The command with its inert text blanked; targets keeps a quoted word right after a redirect or tee.
    expand_live keeps the quoted words of its substitutions, all_live every quoted word."""
    return _Scan(command, powershell, targets, expand_live, all_live).run()


def read(command: str, powershell: bool = False) -> Reading:
    """The live texts a deny rule matches: the command with each escape outside quotes as written (a Windows path keeps its
    backslashes) and with each one read as the shell reads it; closed is False when a quote, here-string, block comment or
    substitution is left open, a command the shell does not run as written."""
    scans = [_Scan(command, powershell, False), _Scan(command, powershell, False, unescape=True)]
    texts = tuple(dict.fromkeys(scan.run() for scan in scans))
    return Reading(texts, not any(scan.open for scan in scans))
