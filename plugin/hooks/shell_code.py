"""What a sed script, an awk program or a file a command writes runs, as the deny reading of shell_text widens for it."""

import re
from typing import List, Optional, Tuple

SEPARATORS = re.compile(r"[;&|\n(`]")
SHELL_NAME = r"(?:bash|sh|zsh|dash|ksh|mksh|ash|yash|fish|csh|tcsh|pwsh|powershell|cmd)(?:\.exe)?"
EVAL_NAME = r"(?:eval|iex|invoke-expression)"
AT_COMMAND = (r"(?:^|[\n;&|({`]|(?<![^\s;&|({`])![ \t]|\b(?:then|do|else|elif|if|while|until|exec|command|time|builtin|sudo|doas|env|nohup|xargs)"
              r"[ \t])[ \t]*(?:\w+=[^\s;&|]*[ \t]+)*[\"']?(?:[\w.:~-]*[/\\])*")
INTERPRETER = r"(?:python[\d.]*|pythonw|py|pypy[\d.]*|node(?:js)?|deno|bun|perl|ruby|php|lua(?:jit)?|rscript|r|osascript)(?:\.exe)?"
READ_LOOP = re.compile(AT_COMMAND + r"(?:read|readarray|mapfile)(?![\w.-])", re.I)
SED_AT = re.compile(AT_COMMAND + r"g?sed(?:\.exe)?[\"']?(?![\w.-])", re.I)
AWK_AT = re.compile(AT_COMMAND + r"[gmn]?awk(?:\.exe)?[\"']?(?![\w.-])", re.I)
AWK_RUNS = re.compile(r"\bsystem\s*\(|(?<!\|)\|&?\s*getline\b|\|&|\bprintf?\b[^;{}\n]*?(?<!\|)\|(?!\|)")
AWK_SYSTEM = re.compile(r"\bsystem\s*\(")
AWK_STRING = re.compile(r'"(?:\\.|[^"\\\n])*"')
STDIN = ("-", "/dev/stdin")
PREFIX_WORD = re.compile(r"(?i)(?:exec|sudo|doas|env|nohup|command|time|xargs|builtin|timeout|nice|ionice|setsid|stdbuf|chrt|taskset)")
LIMIT_WORD = re.compile(r"\d[\w.:,-]*")
RUNS_FILE = re.compile(r"(?i)(?:" + SHELL_NAME + "|" + EVAL_NAME + "|" + INTERPRETER + r"|source|\.|tclsh[\d.]*|expect|start"
                       r"|start-process|saps|invoke-item|ii|&)")
SHELL_RUNNER = re.compile("(?:" + SHELL_NAME + "|" + EVAL_NAME + "|source)", re.I)
PIPED_TO_RUNNER = re.compile(r"[^;&|\n]*\|[ \t]*(?:[\w.:~-]*[/\\])?(?:" + SHELL_NAME + "|" + EVAL_NAME + r"|source)(?![\w.-])", re.I)
FILE_FLAG_RUNNERS = re.compile(r"(?i)(?:g?sed|[gmn]?awk|g?make)(?:\.exe)?")


def _words(text: str, pos: int) -> List[Tuple[str, bool]]:
    """The words of the simple command from pos, quotes taken off, each with whether the shell computes part of it (a
    `$` or backtick outside single quotes), up to a separator; a redirect's target is left out and a heredoc ends them as
    the word `<<`. A quote left open ends them with a computed word."""
    words, n = [], len(text)
    while pos < n:
        while pos < n and text[pos] in " \t":
            pos += 1
        if pos >= n or text[pos] in ";&|\n()":
            break
        if text.startswith("<<", pos):
            words.append(("<<", False))
            break
        redirect = re.match(r"\d*[<>]+[&|]?", text[pos:])
        target = bool(redirect)
        pos += redirect.end() if redirect else 0
        while target and pos < n and text[pos] in " \t":
            pos += 1
        value, computed = [], False
        while pos < n and text[pos] not in " \t;&|\n<>()":
            c = text[pos]
            if c == "'":
                end = text.find("'", pos + 1)
                if end < 0:
                    return words + [(text[pos + 1:], True)]
                value.append(text[pos + 1:end])
                pos = end + 1
            elif c == '"':
                end = pos + 1
                while end < n and text[end] != '"':
                    end += 2 if text[end] == "\\" else 1
                if end >= n:
                    return words + [(text[pos + 1:], True)]
                inner = text[pos + 1:end]
                computed = computed or bool(re.search(r"\$[\w({]|`", inner))
                value.append(re.sub(r"\\([\\\"$`])", r"\1", inner))
                pos = end + 1
            elif c == "\\":
                value.append(text[pos + 1:pos + 2])
                pos += 2
            else:
                computed = computed or c == "`" or c == "$" and text[pos + 1:pos + 2] not in ("", " ", "\t")
                value.append(c)
                pos += 1
        if not target:
            words.append(("".join(value), computed))
    return words


def _bracket_end(script: str, i: int) -> int:
    """The index after the bracket expression that opens at i, or i when none closes."""
    j, n = i + 1, len(script)
    j += 1 if script[j:j + 1] == "^" else 0
    j += 1 if script[j:j + 1] == "]" else 0
    while j < n and script[j] != "]":
        if script[j] == "[" and script[j + 1:j + 2] in (":", ".", "="):
            close = script.find(script[j + 1] + "]", j + 2)
            j = j + 1 if close < 0 else close + 2
        else:
            j += 1
    return j + 1 if j < n else i


def _delimited(script: str, i: int, delim: str, brackets: bool = False) -> int:
    """The index after the delimiter closing a part of a sed address or s/// command that starts at i; with brackets, a
    delimiter inside a [...] expression does not close it."""
    while i < len(script) and script[i] != delim:
        if brackets and script[i] == "[":
            end = _bracket_end(script, i)
            i = end if end > i else i + 1
        else:
            i += 2 if script[i] == "\\" else 1
    return i + 1


def _sed_script_runs(script: str) -> bool:
    """Whether a sed script runs a command or writes a file, read both with a / inside [...] closing a part (as POSIX
    has it) and not closing it (as GNU sed has it), so a script either way is read."""
    return _sed_script_reads(script, False) or _sed_script_reads(script, True)


def _sed_script_reads(script: str, brackets: bool) -> bool:
    """Whether a sed script runs a command or writes a file: an e or w/W command, or an s command with the e or w flag."""
    i, n = 0, len(script)
    while i < n:
        c = script[i]
        if c in " \t\r\n;{}!,$+~" or c.isdigit():
            i += 1
        elif c in "/\\":
            delim = "/" if c == "/" else script[i + 1:i + 2]
            i = _delimited(script, i + (1 if c == "/" else 2), delim, brackets)
            while i < n and script[i] in "IM":
                i += 1
        elif c in "ewW":
            return True
        elif c in "sy":
            delim = script[i + 1:i + 2]
            if delim in ("", "\n", "\\"):
                return True
            i = _delimited(script, _delimited(script, i + 2, delim, brackets and c == "s"), delim)
            flags = re.match(r"[a-zA-Z0-9]*", script[i:]).group()
            if c == "s" and ("e" in flags or "w" in flags):
                return True
            i += len(flags)
        elif c in "aicrR:#":
            end = script.find("\n", i)
            i = n if end < 0 else end + 1
        elif c in "btTv":
            found = re.compile(r"[;\n]").search(script, i)
            i = n if found is None else found.end()
        else:
            i += 1
    return False


def _program(words: List[Tuple[str, bool]], valued: str, code: str, files: str, longs: dict) -> Optional[List[Tuple[str, bool]]]:
    """The code words of a sed or awk call: each given with a code flag, else the first word that is not an option;
    None when the program comes from stdin. valued holds the short flags that take a value; longs maps a long option
    to "code", "file" or "value"."""
    found, named = [], False
    i = 0
    while i < len(words):
        word, computed = words[i]
        if word == "<<":
            break
        if word.startswith("--") and len(word) > 2:
            name, eq, value = word[2:].partition("=")
            kind = longs.get(name)
            if kind and not eq and i + 1 < len(words):
                i += 1
                value, computed = words[i]
            if kind == "code":
                found.append((value, computed))
            elif kind == "file":
                named = True
                if value in STDIN:
                    return None
        elif word.startswith("-") and len(word) > 1:
            for j, flag in enumerate(word[1:], 1):
                if flag == "i" and flag not in valued:
                    break
                if flag in valued:
                    value = word[j + 1:]
                    if not value and i + 1 < len(words):
                        i += 1
                        value, computed = words[i]
                    if flag in code:
                        found.append((value, computed))
                    elif flag in files:
                        named = True
                        if value in STDIN:
                            return None
                    break
        elif not found and not named:
            found.append((word, computed))
            named = True
        i += 1
    return found


def _runs_code(command: str, at: "re.Pattern", runs) -> bool:
    """Whether some sed or awk call at a command's start in the command as written runs code: runs is given each code
    word; a computed one, one read from stdin, or a call the live text shows and the written text does not counts."""
    calls = list(at.finditer(command))
    if not calls:
        return True
    for call in calls:
        program = runs(_words(command, call.end()))
        if program:
            return True
    return False


def _sed_runs(words: List[Tuple[str, bool]]) -> bool:
    if any(word == "--sandbox" for word, _ in words):
        return False
    program = _program(words, "efl", "e", "f", {"expression": "code", "file": "file", "line-length": "value"})
    return program is None or any(computed or _sed_script_runs(code) for code, computed in program)


def _awk_runs(words: List[Tuple[str, bool]]) -> bool:
    program = _program(words, "Fvfeil", "e", "f", {"source": "code", "file": "file", "field-separator": "value",
                                                     "assign": "value", "include": "value", "load": "value"})
    return program is None or any(computed or _awk_code_runs(code) for code, computed in program)


def _awk_code_runs(code: str) -> bool:
    """Whether awk program text calls system( or pipes to or from a command. Strings are blanked first, so a quoted word
    is no call; but a quote inside a /regex/ (as in /"/) makes the blanking swallow code, so system( is also sought in the
    text as written, and the pipes too when the quotes do not pair up or sit beside a slash."""
    if AWK_SYSTEM.search(code):
        return True
    if AWK_RUNS.search(AWK_STRING.sub('""', code)):
        return True
    unpaired = len(re.findall(r'(?<!\\)"', code)) % 2 or re.search(r'/"|"/', code)
    return bool(unpaired and AWK_RUNS.search(code))


def _runs_written(text: str, start: int, name: str) -> bool:
    """Whether a file the command writes is named again after start where it runs: as a command, or as the script a shell,
    an interpreter, source or a runner reads, or the -f file of sed, awk or make."""
    for found in re.finditer(r"(?<![\w.-])" + re.escape(name) + r"(?![\w.-])", text[start:]):
        before = SEPARATORS.split(text[start:start + found.start()])[-1]
        words = [w.strip("\"'") for w in re.sub(r"[^\s\"']*$", "", before).split()]
        words = [w for w in words if not re.fullmatch(r"\w+=\S*", w)]
        while words and (words[0].startswith("-") or PREFIX_WORD.fullmatch(words[0].replace("\\", "/").rsplit("/", 1)[-1])
                         or LIMIT_WORD.fullmatch(words[0])):
            words = words[1:]
        if not words:
            return True
        head = words[0].replace("\\", "/").rsplit("/", 1)[-1]
        if RUNS_FILE.fullmatch(head) and all(w.startswith("-") for w in words[1:]):
            return True
        if SHELL_RUNNER.fullmatch(head) and not any(re.search(r"[./\\]", w) for w in words[1:]):
            return True
        if PIPED_TO_RUNNER.match(text, start + found.end()):
            return True
        if FILE_FLAG_RUNNERS.fullmatch(head) and words[-1] in ("-f", "--file"):
            return True
    return False
