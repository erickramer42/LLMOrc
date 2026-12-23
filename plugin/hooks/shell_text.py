"""The text of a shell command that runs, with quoted text that holds whitespace, heredoc bodies fed to a non-shell command and trailing comments blanked; quoted words, a quoted command word, `$(...)`, backticks, `bash -c` and `eval` strings, text piped into a shell, wsl targets and shell heredocs stay."""

import re
from typing import List, Optional, Tuple

KEEP = frozenset("\\$`")
SEPARATORS = re.compile(r"[;&|\n(`]")
SHELL_WORD = re.compile(r"(?<![\w.-])(?:[\w.-]*[/\\])?(?:bash|sh|zsh|dash|ksh|pwsh|powershell|cmd)(?:\.exe)?(?![\w.-])", re.I)
EVAL_WORD = re.compile(r"(?<![\w.-])(?:eval|iex|invoke-expression)(?![\w.-])", re.I)
SHELL_OR_EVAL = re.compile(SHELL_WORD.pattern + "|" + EVAL_WORD.pattern, re.I)
WSL_WORD = re.compile(r"(?<![\w.-])(?:[\w.-]*[/\\])?wsl(?:\.exe)?(?![\w.-])", re.I)
PIPE_INTO_SHELL = re.compile(r"(?<!\|)\|(?!\|)\s*(?:" + SHELL_OR_EVAL.pattern + ")", re.I)
HERESTRING_AHEAD = re.compile(r"<<<\s*$")
COMMAND_FLAG = re.compile(r"(?:^|\s)(?:-[a-z]*c[a-z]*|/c)(?=\s|$)", re.I)
TARGET_AHEAD = re.compile(r"(?:>>?|\btee(?:\s+-a)?)\s*$")
HEREDOC = re.compile(r"""<<(-?)[ \t]*(?:'([^'\n]*)'|"([^"\n]*)"|(\\?)([\w.-]+))""")


def _blank(text: str) -> str:
    return "".join(c if c in KEEP else " " for c in text)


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


class _Scan:
    def __init__(self, text: str, powershell: bool, targets: bool, expand_live: bool = False, all_live: bool = False):
        self.s, self.ps, self.targets = text, powershell, targets
        self.expand_live, self.all_live = expand_live or all_live, all_live
        self.out: List[str] = []
        self.i = 0
        self.pending: List[Tuple[str, bool, bool, bool]] = []

    def sub(self, text: str, expand: bool = False, everything: bool = False) -> str:
        return live(text, self.ps, self.targets, expand or self.expand_live, everything)

    def tail(self) -> str:
        return SEPARATORS.split("".join(self.out))[-1]

    def string_is_code(self, after: str = "") -> bool:
        """A string the shell runs: eval's, a shell's -c or here-string, or text piped into a shell."""
        segment = self.tail()
        if self.all_live or EVAL_WORD.search(segment):
            return True
        if SHELL_WORD.search(segment) and (COMMAND_FLAG.search(segment) or HERESTRING_AHEAD.search("".join(self.out))):
            return True
        return bool(PIPE_INTO_SHELL.search(re.split(r"[;&\n]", after, maxsplit=1)[0]))

    def string_is_target(self) -> bool:
        """A quoted word a path or output rule reads: after a redirect or tee, after wsl, or the command word itself."""
        if not self.tail().strip() or WSL_WORD.search(self.tail()):
            return True
        return self.targets and bool(TARGET_AHEAD.search("".join(self.out)))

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
            return text[i:], len(text)
        return "\n" + self.sub(text[i + kind:end]) + "\n", end + 1

    def single(self) -> None:
        s, i = self.s, self.i
        end = s.find("'", i + 1)
        if end < 0:
            self.out.append(s[i:])
            self.i = len(s)
            return
        inner = s[i + 1:end]
        if self.string_is_code(s[end + 1:]):
            self.out.append("'\n" + self.sub(inner, True) + "\n'")
        elif self.string_is_target():
            self.out.append("'" + inner + "'")
        else:
            self.out.append(self.argument("'", inner, _blank(inner)))
        self.i = end + 1

    def argument(self, quote: str, inner: str, blanked: str) -> str:
        """A quoted word without whitespace is an argument the shell passes on, so its text stays; a message or pattern is blanked."""
        if self.targets or not inner or any(c.isspace() for c in inner):
            return quote + blanked + quote
        return quote + inner + quote if KEEP & set(inner) else inner

    def double(self) -> None:
        s, i = self.s, self.i
        end = _quote_end(s, i, self.ps)
        if end < 0:
            self.out.append(s[i:])
            self.i = len(s)
        elif self.string_is_code(s[end + 1:]):
            inner = re.sub(r'\\(["\\$`])', r"\1", s[i + 1:end]) if not self.ps else s[i + 1:end]
            self.out.append('"\n' + self.sub(inner, True) + '\n"')
            self.i = end + 1
        elif self.string_is_target():
            self.out.append(s[i:end + 1])
            self.i = end + 1
        else:
            inner = s[i + 1:end]
            self.out.append(self.argument('"', inner, self.blanked(inner)))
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
            self.out.append(s[self.i:])
            self.i = len(s)
            return
        if self.string_is_code(s[i + 1:]):
            inner = re.sub(r"\\(['\\])", r"\1", s[self.i + 2:i])
            self.out.append("$'\n" + self.sub(inner, True) + "\n'")
        else:
            self.out.append("$'" + _blank(s[self.i + 2:i]) + "'")
        self.i = i + 1

    def code_substitution(self) -> None:
        """A `$(...)` or backtick substitution in code the shell evaluates: its quoted words are live too."""
        s, i = self.s, self.i
        kind = 2 if s.startswith("$(", i) else 1
        end = _paren_end(s, i + 2) if kind == 2 else _backtick_end(s, i + 1)
        if end < 0:
            self.out.append(s[i:])
            self.i = len(s)
            return
        self.out.append("\n" + self.sub(s[i + kind:end], True, True) + "\n")
        self.i = end + 1

    def comment(self) -> None:
        end = self.s.find("\n", self.i)
        self.i = len(self.s) if end < 0 else end

    def heredoc(self, match: "re.Match[str]") -> None:
        line_end = self.s.find("\n", match.end())
        rest = self.s[match.end():len(self.s) if line_end < 0 else line_end]
        shell = bool(SHELL_OR_EVAL.search(self.tail()) or SHELL_OR_EVAL.search(rest))
        self.pending.append((*_delimiter(match), shell))
        self.out.append("<<" + " " * (match.end() - match.start() - 2))
        self.i = match.end()

    def bodies(self) -> None:
        s = self.s
        self.out.append("\n")
        self.i += 1
        for delimiter, tabs, quoted, shell in self.pending:
            end, after = _body(s, self.i, delimiter, tabs)
            body = s[self.i:end]
            if shell:
                self.out.append(self.sub(body) + "\n")
            elif not quoted:
                self.out.append(self.blanked_body(body) + "\n")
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

    def run(self) -> str:
        s, n = self.s, len(self.s)
        while self.i < n:
            c = s[self.i]
            here = HEREDOC.match(s, self.i) if c == "<" and not self.ps else None
            if c == "\\" and not self.ps or c == "`" and self.ps:
                self.out.append(s[self.i:self.i + 2])
                self.i += 2
            elif s.startswith("<<<", self.i):
                self.out.append("<<<")
                self.i += 3
            elif c == "'":
                self.single()
            elif c == '"':
                self.double()
            elif c == "$" and s.startswith("$'", self.i) and not self.ps:
                self.ansi()
            elif (s.startswith("$(", self.i) or c == "`" and not self.ps) and self.code_expansion():
                self.code_substitution()
            elif c == "#" and self.comment_start():
                self.comment()
            elif here:
                self.heredoc(here)
            elif c == "\n" and self.pending:
                self.bodies()
            else:
                self.out.append(c)
                self.i += 1
        return "".join(self.out)


def live(command: str, powershell: bool = False, targets: bool = False, expand_live: bool = False, all_live: bool = False) -> str:
    """The command with its inert text blanked; targets keeps a quoted word right after a redirect or tee.
    expand_live keeps the quoted words of its substitutions, all_live every quoted word."""
    return _Scan(command, powershell, targets, expand_live, all_live).run()
