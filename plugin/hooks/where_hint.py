"""PreToolUse hook on shell calls: a symbol lookup by grep or a read chain gets one line naming the `where` call that answers it, once per symbol per session (ADR-0157)."""

import json
import os
import re
import shlex
import sys
from pathlib import Path, PurePosixPath
from typing import Dict, List, Optional, Tuple

_HERE = Path(__file__).resolve().parent
sys.path[:] = [p for p in sys.path if p and Path(p).resolve() != _HERE]
sys.path.insert(0, str(_HERE.parents[1]))

from plugin.hooks import common  # noqa: E402
from tasks import pipe_inbox  # noqa: E402

SOURCE = {".c", ".cc", ".cpp", ".cxx", ".h", ".hh", ".hpp", ".hxx", ".qml", ".py"}
TYPES = {"c", "cpp", "h", "py", "python", "qml"}
BREAKS = {"|", "||", "&&", ";", "&"}
GREPS = {"grep", "egrep", "fgrep", "rg", "ag", "ack", "select-string", "sls"}
READERS = {"cat", "head", "tail", "type", "get-content", "gc"}
VALUE_SHORT = {"grep": set("efmABCdD"), "rg": set("efgmtTjABCrE")}
VALUE_LONG = {"--regexp", "--include", "--exclude", "--exclude-dir", "--glob", "--type", "--type-not", "--file",
              "--max-count", "--after-context", "--before-context", "--context", "-pattern", "-path", "-literalpath",
              "-include", "-exclude", "-context", "-encoding"}
GLOBS = {"--include", "--glob", "-g", "-include"}
TYPE_FLAGS = {"--type", "-t"}
KEYWORD = r"(?:def|class|struct|enum|union|function|fn|func|type|interface|namespace)"
SPACE = r"(?:\s+|\\s\+|\\s\*|\s)"
DEFINED = re.compile(rf"^{KEYWORD}{SPACE}+(.+)$")
SYMBOL = re.compile(r"^[A-Za-z_]\w*(?:(?:::|\.|->)[A-Za-z_]\w*)*$")
ENDING = re.compile(r"(?:\\s\*)?\\?\(?$")


def segments(command: str) -> List[List[str]]:
    """The command's simple commands as token lists, split at pipes, `;`, `&&` and newlines; none when it cannot be tokenized."""
    lex = shlex.shlex(command.replace("\r", "").replace("\n", " ; "), posix=True, punctuation_chars=True)
    lex.whitespace_split, lex.escape = True, ""
    try:
        tokens = list(lex)
    except ValueError:
        return []
    out: List[List[str]] = [[]]
    for token in tokens:
        if token in BREAKS:
            out.append([])
        else:
            out[-1].append(token)
    return [s for s in out if s]


def program(tokens: List[str]) -> Tuple[str, List[str]]:
    """The program's lowercase name without a path or .exe, and the tokens after it; `git grep` is `rg`-like."""
    name = PurePosixPath(tokens[0].replace("\\", "/")).name.lower()
    name = name[:-4] if name.endswith(".exe") else name
    if name == "git" and len(tokens) > 1 and tokens[1] == "grep":
        return "git-grep", tokens[2:]
    return name, tokens[1:]


def symbol_of(pattern: str) -> Optional[str]:
    """The identifier a search pattern names, or None for a phrase, an alternation or a plain common word."""
    text = re.sub(r"\\[bB<>]|^\^|\$$", "", pattern.strip().strip("'\""))
    found = DEFINED.match(text)
    text = ENDING.sub("", found.group(1) if found else text)
    if not SYMBOL.match(text) or len(re.split(r"::|\.|->", text)[-1]) < 3:
        return None
    plain = re.fullmatch(r"[A-Za-z]+", text) is not None and (text.islower() or text.isupper())
    return None if plain and not found else text


def parsed(family: str, args: List[str]) -> Tuple[str, List[str], List[str]]:
    """A search command's pattern, its path operands and its file-type filters."""
    values = VALUE_SHORT.get("rg" if family in ("rg", "git-grep") else "grep", set())
    pattern, positional, filters, i = "", [], [], 0
    while i < len(args):
        arg = args[i]
        value = None
        if arg.startswith("--") and "=" in arg:
            arg, value = arg.split("=", 1)
        low = arg.lower() if family in ("select-string", "sls") else arg
        takes = low in VALUE_LONG
        if arg.startswith("-") and not arg.startswith("--") and len(arg) > 1 and not takes:
            for n, char in enumerate(arg[1:], 1):
                if char in values:
                    value, takes = (arg[n + 1:] or None), not arg[n + 1:]
                    low = "-" + char
                    break
        elif not arg.startswith("-"):
            positional.append(arg)
            i += 1
            continue
        if takes and value is None and i + 1 < len(args):
            i, value = i + 1, args[i + 1]
        if value is not None:
            if low in ("-e", "--regexp", "-pattern", "-f", "--file"):
                pattern = pattern or value
            elif low in GLOBS:
                filters.append(value)
            elif low in TYPE_FLAGS:
                filters.append("type:" + value)
            elif low in ("-path", "-literalpath"):
                positional.append(value)
        i += 1
    if not pattern and positional:
        pattern, positional = positional[0], positional[1:]
    return pattern, positional, filters


def kind(path: str) -> str:
    """named (a source file), other (any other file), or scope (a folder, a glob or a source pattern)."""
    suffix = PurePosixPath(path.replace("\\", "/")).suffix.lower()
    if not suffix:
        return "scope"
    if re.search(r"[*?\[]", path):
        return "scope" if suffix in SOURCE else "other"
    return "named" if suffix in SOURCE else "other"


def filtered_out(filters: List[str]) -> bool:
    """Whether the search's include globs or types name no source language."""
    wanted = [f for f in filters if not f.startswith("!")]
    return bool(wanted) and not any(f[5:].lower() in TYPES if f.startswith("type:") else kind(f) != "other" for f in wanted)


def reads_source(parts: List[List[str]]) -> bool:
    """Whether a segment reads a source file with cat, head, tail or sed -n."""
    for tokens in parts:
        name, args = program(tokens)
        if name in READERS or (name == "sed" and "-n" in args):
            if any(kind(a) == "named" for a in args if not a.startswith("-")):
                return True
    return False


def sed_symbol(tokens: List[str]) -> Optional[str]:
    """The symbol in a `sed -n '/pattern/,...p' file` over a source file."""
    name, args = program(tokens)
    if name != "sed" or "-n" not in args:
        return None
    rest = [a for a in args if not a.startswith("-")]
    found = re.match(r"^/(.+?)/", rest[0]) if rest else None
    if not found or not any(kind(a) == "named" for a in rest[1:]):
        return None
    return symbol_of(found.group(1))


def search_symbol(parts: List[List[str]], at: int) -> Optional[str]:
    """The symbol a search segment looks up where `where` answers it, else None."""
    family, args = program(parts[at])
    if family not in GREPS | {"git-grep"}:
        return None
    pattern, operands, filters = parsed(family, args)
    symbol = symbol_of(pattern)
    if symbol is None or filtered_out(filters):
        return None
    searched = {kind(o) for o in operands}
    if not operands:
        recursive = family in ("rg", "git-grep", "ag", "ack") or any(a in ("-r", "-R", "--recursive") or re.match(r"^-[a-zA-Z]*[rR]", a) for a in args)
        before = program(parts[at - 1])[0] if at else ""
        if recursive:
            return symbol
        return symbol if before in READERS and reads_source(parts[:at]) else None
    if "scope" in searched:
        return symbol
    if searched == {"named"} and reads_source(parts):
        return symbol
    return None


def lookup(command: str) -> Optional[str]:
    """The one symbol the command's search or read chain looks up, or None."""
    parts = segments(command)
    for at, tokens in enumerate(parts):
        found = sed_symbol(tokens) or search_symbol(parts, at)
        if found:
            return found
    return None


def load(path: Path) -> Dict[str, list]:
    try:
        state = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(state.get("hinted"), list):
            return state
    except (OSError, ValueError, AttributeError):
        pass
    return {"hinted": []}


def save(path: Path, state: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    part = path.with_name(path.name + ".part")
    part.write_text(json.dumps(state), encoding="utf-8")
    os.replace(part, path)


def hint(symbol: str) -> str:
    root = str(_HERE.parents[1]).replace("\\", "/")
    return (f'where_hint: `python "{root}/agent_tools" where {symbol}` gives the definitions, callers and tests of '
            f"{symbol} in one call; run it before reading more files for it")


def main(argv=None, home: Optional[Path] = None) -> int:
    ns = common.parse(argv)
    data = common.stdin_json()
    session = common.text(data.get("session_id"))
    if common.text(data.get("tool_name")) not in ("Bash", "PowerShell") or not session:
        return 0
    symbol = lookup(common.text(common.tool_input(data).get("command")))
    if symbol is None:
        return 0
    path = (home or Path.home()) / ".claude" / f"{ns.project}-where" / pipe_inbox.inbox_name(session)
    state = load(path)
    if symbol in state["hinted"]:
        return 0
    state["hinted"].append(symbol)
    try:
        save(path, state)
    except OSError:
        return 0
    print(json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", "additionalContext": hint(symbol)}}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
