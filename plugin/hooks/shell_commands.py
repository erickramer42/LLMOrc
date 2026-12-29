"""One canonical line per simple command of a shell command's live texts, for the deny rules to read by canonical names."""

import re
from typing import Iterable, List, NamedTuple, Optional, Tuple

from plugin.hooks import shell_text


class Wrapper(NamedTuple):
    """A command that runs the command after it: values are its options that take the next word, operands the words it
    reads before the command (timeout's duration), stops the options with which it runs no command, dash whether a bare
    `-` is one of its options (env's `-`, as `-i`) rather than the command, numeric whether an operand is read only when
    it is a number (chrt's priority, which a policy such as `-b` may leave out)."""
    values: frozenset = frozenset()
    operands: int = 0
    stops: frozenset = frozenset()
    dash: bool = False
    numeric: bool = False


def _w(values: str = "", operands: int = 0, stops: str = "", dash: bool = False, numeric: bool = False) -> Wrapper:
    return Wrapper(frozenset(values.split()), operands, frozenset(stops.split()), dash, numeric)


WRAPPERS = {
    "sudo": _w("-u -g -h -p -C -D -R -T -U -r -t --user --group --host --prompt --close-from --chdir --role --type "
               "--other-user --command-timeout", stops="-l --list -v --validate -e --edit -V --version -K "
               "--remove-timestamp"),
    "doas": _w("-u -C", stops="-L"),
    "env": _w("-u --unset -C --chdir -S --split-string", dash=True),
    "chrt": _w("-T --sched-runtime -P --sched-period -D --sched-deadline", operands=1,
               stops="-p --pid -m --max -h --help -V --version", numeric=True),
    "taskset": _w(operands=1, stops="-p --pid -h --help -V --version"),
    "timeout": _w("-s --signal -k --kill-after", operands=1),
    "stdbuf": _w("-i -o -e --input --output --error"),
    "nice": _w("-n --adjustment"),
    "nohup": _w(),
    "xargs": _w("-a --arg-file -d --delimiter -E -I -L -n --max-args -P --max-procs -s --max-chars --process-slot-var"),
    "time": _w("-f --format -o --output"),
    "command": _w(stops="-v -V"),
    "exec": _w("-a"),
    "setsid": _w(),
    "ionice": _w("-c --class -n --classdata", stops="-p --pid -P --pgid -u --uid"),
    "flock": _w("-w --timeout -E --conflict-exit-code", operands=1),
    "winpty": _w(),
    "unbuffer": _w(),
}
KEYWORDS = frozenset(["if", "then", "else", "elif", "do", "while", "until", "!", "{"])
FIND_EXEC = frozenset(["-exec", "-execdir", "-ok", "-okdir"])
FIND_END = frozenset([";", "\\;", "';'", '";"', "+"])
POWERSHELL_ALIASES = {
    "spps": "stop-process", "kill": "stop-process", "gps": "get-process", "ps": "get-process", "saps": "start-process",
    "start": "start-process", "iex": "invoke-expression", "icm": "invoke-command", "iwr": "invoke-webrequest",
    "curl": "invoke-webrequest", "wget": "invoke-webrequest", "irm": "invoke-restmethod", "sl": "set-location",
    "cd": "set-location", "chdir": "set-location", "pushd": "push-location", "popd": "pop-location",
    "rm": "remove-item", "del": "remove-item", "ri": "remove-item", "erase": "remove-item", "rd": "remove-item",
    "rmdir": "remove-item", "cp": "copy-item", "copy": "copy-item", "cpi": "copy-item", "mv": "move-item",
    "move": "move-item", "mi": "move-item", "ni": "new-item", "cat": "get-content", "gc": "get-content",
    "type": "get-content", "sc": "set-content", "ac": "add-content", "ls": "get-childitem", "dir": "get-childitem",
    "gci": "get-childitem", "echo": "write-output", "write": "write-output", "sleep": "start-sleep",
    "%": "foreach-object", "foreach": "foreach-object", "?": "where-object", "where": "where-object",
    "select": "select-object", "sort": "sort-object", "tee": "tee-object", "sajb": "start-job", "ii": "invoke-item",
}
BASH_TOKEN = re.compile(r"""\\[\s\S]|'[^';&|\n]*'?|"(?:\\[^;&|\n]|[^"\\;&|\n])*"?|([;&|\n()`])|[^\\'";&|\n()`]+|\\""")
POWERSHELL_TOKEN = re.compile(r"""`[\s\S]|'[^';&|\n]*'?|"(?:`[^;&|\n]|[^"`;&|\n])*"?|([;&|\n(){}])|[^`'";&|\n(){}]+|`""")
WORD = re.compile(r"\S+")
ASSIGNMENT = re.compile(r"[A-Za-z_]\w*\+?=")
REDIRECT = re.compile(r"\d*(?:>>?|<<?<?|&>>?)(.*)")
QUOTES = re.compile(r"[\"']")
MAX_PEEL = 32


def canonical(word: str, powershell: bool = False) -> str:
    """The command word as the shell finds it: quotes and escapes taken out, any path dropped, lower case, no .exe, and
    in PowerShell an alias read as the command it names. A word whose quotes do not pair (a piece of a longer quoted
    string the live text left) or that is quotes alone stays as written, since it is no command word."""
    if word.count('"') % 2 or word.count("'") % 2 or not QUOTES.sub("", word):
        return word
    name = re.split(r"[/\\]", QUOTES.sub("", word))[-1].replace("`" if powershell else "\\", "").lower()
    name = name[:-4] if name.endswith(".exe") else name
    return POWERSHELL_ALIASES.get(name, name) if powershell else name


def _line(segment: str, words: List["re.Match[str]"], at: int, powershell: bool) -> str:
    rest = segment[words[at].end():].strip()
    return (canonical(words[at].group(), powershell) + " " + rest).strip()


def _value_end(words: List["re.Match[str]"], at: int) -> int:
    """The index of the last word of the assignment at index at: a quote it leaves open (its whitespace blanked in the
    live text, as `X="   "`) runs to the next word holding that quote."""
    word = words[at].group()
    for quote in "\"'":
        if word.count(quote) % 2:
            return next((j for j in range(at + 1, len(words)) if quote in words[j].group()), len(words) - 1)
    return at


def _find(segment: str, words: List["re.Match[str]"], at: int, powershell: bool, depth: int) -> List[str]:
    """The find command's own line and the line of each command its -exec, -execdir, -ok or -okdir runs."""
    out = [_line(segment, words, at, powershell)]
    i = at + 1
    while i < len(words):
        if words[i].group() in FIND_EXEC:
            end = next((j for j in range(i + 1, len(words)) if words[j].group() in FIND_END), len(words))
            stop = words[end].start() if end < len(words) else len(segment)
            out += _peel(segment[:stop], words[:end], i + 1, powershell, depth + 1)
            i = end
        i += 1
    return out


def _peel(segment: str, words: List["re.Match[str]"], at: int, powershell: bool, depth: int = 0) -> List[str]:
    """The lines of the simple command whose words start at index at: keywords, assignments, leading redirects and each
    wrapper with its options peeled, so a wrapper inside a wrapper is peeled too."""
    i = at
    while i < len(words) and depth < MAX_PEEL:
        word = words[i].group()
        name = canonical(word, powershell)
        redirect = REDIRECT.fullmatch(word)
        if word in KEYWORDS:
            i += 1
        elif ASSIGNMENT.match(word):
            i = _value_end(words, i) + 1
        elif redirect:
            i += 1 if redirect.group(1) else 2
        elif name in FIND_EXEC:
            i += 1
            depth += 1
        elif name == "find":
            return _find(segment, words, i, powershell, depth)
        elif name in WRAPPERS and not powershell:
            wrapper, start, i = WRAPPERS[name], i, i + 1
            while i < len(words) and words[i].group().startswith("-") and (len(words[i].group()) > 1 or wrapper.dash):
                option = QUOTES.sub("", words[i].group())
                if option in wrapper.stops:
                    return [_line(segment, words, start, powershell)]
                i += 2 if option in wrapper.values else 1
                if option == "--":
                    break
            for _ in range(wrapper.operands):
                if i < len(words) and (not wrapper.numeric or QUOTES.sub("", words[i].group()).isdigit()):
                    i += 1
            depth += 1
        else:
            return [_line(segment, words, i, powershell)]
    return []


def _segments(text: str, powershell: bool, ticks: bool = False) -> List[str]:
    out, part, opened = [], [], False
    for token in (POWERSHELL_TOKEN if powershell else BASH_TOKEN).finditer(text):
        if token.group(1):
            opened = not opened if token.group(1) == "`" else opened
            out.append("".join(part) + ("`" if ticks and token.group(1) == "`" and opened else ""))
            part = []
        else:
            part.append(token.group())
    return out + ["".join(part)]


def commands(text: str, powershell: bool = False, ticks: bool = False) -> List[str]:
    """One canonical line per simple command in one live text: the text split where a command ends or starts (`;`, `&`,
    `|`, a newline, a parenthesis, a backtick in bash, a brace in PowerShell), with redirects holding `&` or `|` blanked
    first so they split nothing; an escaped separator (`\\;`) splits nothing, and neither does a parenthesis, backtick
    or brace inside quotes (the live text has already blanked a quoted `;`, `&` or `|`, so those split anywhere). With
    ticks a bash backtick that opens a substitution stays at the end of the line before it, as a `$(` leaves its `$`, so
    a word built from a substitution still shows it."""
    out: List[str] = []
    for segment in _segments(shell_text.bare(text), powershell, ticks):
        words = list(WORD.finditer(segment))
        if words:
            out += _peel(segment, words, 0, powershell)
    return out


def lines(texts: Iterable[str], powershell: bool = False, ticks: bool = False) -> Tuple[str, ...]:
    """The canonical lines of every live text, each once, in the order first found: each simple command with its
    keywords, assignment prefixes, leading redirects and wrappers peeled, its command word canonical and its arguments as
    written, so `sudo pkill x`, `X=1 pkill x`, `then pkill x` and `/usr/bin/pkill x` all read `pkill x`, and `GH pr
    create` reads `gh pr create`. Every rule is matched on these lines as well as on the texts."""
    return tuple(dict.fromkeys(line for text in texts for line in commands(text, powershell, ticks) if line))


def assigned(text: str, powershell: bool = False) -> bool:
    """Whether a live text sets a variable a command could read: a command that starts with an assignment, or an assignment
    word before a git word in one command (`W=x git log`, `env W=x git log`); the canonical lines drop both."""
    for segment in _segments(shell_text.bare(text), powershell):
        words = segment.split()
        if words and ASSIGNMENT.match(words[0]):
            return True
        for word in words:
            if canonical(word, powershell) == "git":
                break
            if ASSIGNMENT.match(word):
                return True
    return False


class Slots(NamedTuple):
    """A git or gh line read for a rule: tool is git or gh, subcommand the command it runs (gh's group and its command, as
    `pr create`), options the words after it starting with `-` and operands the rest, an option's separate value among
    them, each with its quotes taken out."""
    tool: str
    subcommand: str
    options: Tuple[str, ...]
    operands: Tuple[str, ...]


GH_GLOBALS = frozenset(["-R", "--repo", "--hostname"])
GH_GROUPS = frozenset(["alias", "attestation", "auth", "cache", "codespace", "config", "extension", "gist", "gpg-key",
                       "issue", "label", "org", "pr", "project", "release", "repo", "ruleset", "run", "search", "secret",
                       "ssh-key", "variable", "workflow"])


def slots(line: str) -> Optional[Slots]:
    """The slots of a canonical git or gh line, None for any other: the global options before the subcommand (with the
    value of `-C`, `-c`, `--git-dir` and the like, or gh's `-R`) skipped."""
    words = [QUOTES.sub("", w) for w in line.split()]
    if not words or words[0] not in ("git", "gh"):
        return None
    tool, globals_, i = words[0], (shell_text.GIT_VALUE_GLOBALS if words[0] == "git" else GH_GLOBALS), 1
    while i < len(words) and words[i].startswith("-"):
        i += 2 if words[i] in globals_ else 1
    if i >= len(words):
        return Slots(tool, "", tuple(words[1:]), ())
    sub, i = words[i], i + 1
    if tool == "gh" and sub in GH_GROUPS and i < len(words) and not words[i].startswith("-"):
        sub, i = f"{sub} {words[i]}", i + 1
    rest = words[i:]
    return Slots(tool, sub, tuple(w for w in rest if w.startswith("-")), tuple(w for w in rest if not w.startswith("-")))


BASH_EXPANSION = re.compile(r"[$`]|\{[^{}\s]*(?:,|\.\.)[^{}\s]*\}")
POWERSHELL_EXPANSION = re.compile(r"[$@]")
ESCAPED = {False: re.compile(r"\\."), True: re.compile(r"`.")}


def expanded_slot(line: str, powershell: bool = False) -> Optional[str]:
    """The first word of a git or gh line (from lines with ticks) that the shell builds at run time in a slot a rule
    reads: the subcommand (gh's group and its command), quoted or not, or an option's name, before the subcommand or
    after it, holding a `$`, a backtick or a brace list (`$` or `@` in PowerShell) that no escape quotes. A long option's
    name ends at its `=` and a short one's after its letter, the rest being its value, an argument; no argument is read,
    so `-m "$(cat msg.txt)"`, `--message="$M"`, `-S"$n"` and `push origin "$B"` pass, and `--no-ver$X`,
    `--no-ver"$X"` and `-$N` do not. None when there is none."""
    words = line.split()
    if not words or words[0] not in ("git", "gh"):
        return None
    expansion = POWERSHELL_EXPANSION if powershell else BASH_EXPANSION
    globals_ = shell_text.GIT_VALUE_GLOBALS if words[0] == "git" else GH_GLOBALS
    option = lambda w: QUOTES.sub("", w).startswith("-")  # noqa: E731

    def built(word: str) -> bool:
        bare = ESCAPED[powershell].sub("", word)
        name = bare.split("=", 1)[0] if bare.startswith("--") else bare[:2] if bare.startswith("-") else bare
        return bool(expansion.search(name))
    i = 1
    while i < len(words) and option(words[i]):
        if built(words[i]):
            return words[i]
        i += 2 if QUOTES.sub("", words[i]) in globals_ else 1
    if i >= len(words):
        return None
    slot = [words[i]]
    if words[0] == "gh" and QUOTES.sub("", words[i]) in GH_GROUPS and i + 1 < len(words) and not option(words[i + 1]):
        slot.append(words[i + 1])
    return next((w for w in slot + [w for w in words[i + len(slot):] if option(w)] if built(w)), None)
