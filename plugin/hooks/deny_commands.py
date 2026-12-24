"""PreToolUse hook on shell and edit tools: refuses at once what the project's deny file lists, naming the safe way."""

import json
import os
import re
import shlex
import subprocess
import sys
import traceback
from pathlib import Path
from typing import List, NamedTuple, Optional, Set, Tuple

_HERE = Path(__file__).resolve().parent
sys.path[:] = [p for p in sys.path if p and Path(p).resolve() != _HERE]
sys.path.insert(0, str(_HERE.parents[1]))

PLAIN_TOKEN = re.compile(r"[A-Za-z0-9_.,/:@^~=-]+")
NUMBER = re.compile(r"[0-9]+")
GIT_READ_FLAGS = {"status": {"-s", "--short", "-b"}, "diff": {"--stat", "--name-only", "--cached"},
                  "log": {"--oneline", "-n"}, "show": {"--stat", "--name-only"}}


def _plain_path(word: str) -> bool:
    return not any(part.startswith("-") for part in word.split(","))


def _git_reads(args: List[str]) -> bool:
    if args == ["merge", "--abort"]:
        return True
    if not args or args[0] not in GIT_READ_FLAGS:
        return False
    flags, i = GIT_READ_FLAGS[args[0]], 1
    while i < len(args):
        word = args[i]
        if args[0] == "log" and word == "-n":
            if i + 1 >= len(args) or not NUMBER.fullmatch(args[i + 1]):
                return False
            i += 2
            continue
        counted = args[0] == "log" and word.startswith("-") and NUMBER.fullmatch(word[1:]) is not None
        if not (word in flags or counted or _plain_path(word)):
            return False
        i += 1
    return True


def _head_reads(args: List[str]) -> bool:
    i = 0
    while i < len(args):
        if args[i] == "-n":
            if i + 1 >= len(args) or not NUMBER.fullmatch(args[i + 1]):
                return False
            i += 2
        elif _plain_path(args[i]):
            i += 1
        else:
            return False
    return True


def plain_read(command: str, powershell: bool = False) -> bool:
    """Whether a shell command only reads, by a whitelist: one command, its name a bare cat, ls, head or git, every word a
    plain token (letters, digits and _.,/:@^~=-, so no variable, brace, quote, redirect, separator or escape), no path
    starting with -, and for git only status (-s, --short, -b), diff (--stat, --name-only, --cached), log (--oneline,
    -n N, -N), show (--stat, --name-only) or merge --abort; head also takes -n N."""
    words = [w for w in re.split(r"[ \t]+", command) if w]
    if not words or not all(PLAIN_TOKEN.fullmatch(w) for w in words):
        return False
    if powershell and any(w.startswith("@") for w in words):
        return False
    name, args = words[0], words[1:]
    if name in ("cat", "ls"):
        return all(_plain_path(a) for a in args)
    if name == "head":
        return _head_reads(args)
    return name == "git" and _git_reads(args)


HOOK_MODULES = ("plugin/__init__.py", "plugin/hooks/__init__.py", "plugin/hooks/common.py", "plugin/hooks/deny_commands.py",
                "plugin/hooks/last_good.py", "plugin/hooks/shell_text.py", "tasks/__init__.py", "tasks/lane_docs.py",
                "tasks/profile_pin.py", "tasks/projects.py", "tasks/projects_ask.py", "tasks/projects_coordination.py",
                "tasks/route_rules.py", "tasks/router.py", "tasks/skills_config.py")


def _module_paths() -> List[Path]:
    return [(_HERE.parents[1] / m).resolve() for m in HOOK_MODULES]


def _in_repo(name: str) -> bool:
    try:
        return Path(name).resolve().is_relative_to(_HERE.parents[1].resolve())
    except (OSError, ValueError):
        return False


def _imported_file(error: ImportError) -> Optional[str]:
    """The file an ImportError names: for a name a package lacks, the module of that name beside the package's
    __init__.py, the name read from name_from or, before Python 3.12, from the message."""
    named_from = getattr(error, "name_from", None)
    if named_from is None:
        said = re.match(r"cannot import name '([\w.]+)' from '", str(error))
        named_from = said.group(1) if said else None
    if isinstance(error.path, str) and error.path:
        package = Path(error.path).name == "__init__.py" and isinstance(named_from, str) and bool(named_from)
        return str(Path(error.path).with_name(f"{named_from}.py")) if package else error.path
    if isinstance(error.name, str) and error.name:
        return str(_HERE.parents[1].joinpath(*error.name.split(".")).with_suffix(".py"))
    return None


def _named_file(error: BaseException) -> Optional[Path]:
    """The hook module an import error points at: the first of its filename, a hook module holding a NUL byte for a
    syntax error, the module an ImportError names, and the frames of its traceback from the innermost out, that is one of
    HOOK_MODULES inside the repository; None when none is."""
    candidates = [getattr(error, "filename", None)]
    if isinstance(error, (SyntaxError, ValueError)):
        for path in _module_paths():
            try:
                candidates += [str(path)] if b"\0" in path.read_bytes() else []
            except OSError:
                continue
    candidates += [_imported_file(error)] if isinstance(error, ImportError) else []
    candidates += [f.filename for f in reversed(traceback.extract_tb(error.__traceback__))]
    modules = _module_paths()
    for name in candidates:
        if isinstance(name, str) and name and _in_repo(name) and Path(name).resolve() in modules:
            return Path(name).resolve()
    return None


def _passes_unimported(error: BaseException, raw: str) -> bool:
    """Whether a call may run while the hook's own code does not import: an edit of one of the modules the hook imports,
    or a shell command plain_read passes."""
    try:
        data = json.loads(raw)
        tool, given = data["tool_name"], data["tool_input"]
        if tool in ("Bash", "PowerShell"):
            return isinstance(given["command"], str) and plain_read(given["command"], tool == "PowerShell")
        path = given.get("file_path") or given.get("notebook_path")
        if tool not in ("Edit", "Write", "NotebookEdit", "MultiEdit") or not isinstance(path, str) or not path:
            return False
        return _in_repo(path) and Path(path).resolve() in _module_paths()
    except Exception:  # trap: any shape of call the plain reading cannot follow is refused
        return False


def _unimported(error: BaseException) -> None:
    try:
        raw = sys.stdin.read()
    except Exception:  # trap: a stdin that cannot be read is refused
        raw = ""
    if _passes_unimported(error, raw):
        sys.exit(0)
    named = _named_file(error)
    fix = f"edit {named}" if named is not None else "edit the hook module the error names"
    print(f"denied: the deny hook cannot import its code ({type(error).__name__}: {error}), so nothing runs until it is "
          f"fixed but a plain git status, diff, log or show, git merge --abort, cat, ls or head and an edit of a "
          f"module the hook imports: {fix}, or run git "
          "merge --abort in a terminal outside the agent", file=sys.stderr)
    sys.exit(2)


try:
    from plugin.hooks import common, last_good, shell_text
    from tasks import profile_pin
    from tasks.projects import ProjectError
except Exception as _exc:  # trap: a module that does not import (a conflict marker) exits 1 and the call runs unread
    _unimported(_exc)

SHELL_TOOLS = ("Bash", "PowerShell")
EDIT_TOOLS = ("Edit", "Write", "NotebookEdit", "MultiEdit")
GROUPS = {"shell": SHELL_TOOLS, "edit": EDIT_TOOLS}
JOB_ENV = "LLMORCH_JOB_DENY_FILE"
FIELDS = {"id", "tools", "match", "unless", "unless_whole", "cwd", "message", "ask", "unless_clean", "people_only"}
FLAGS = ("ask", "unless_clean", "people_only")


class DenyFileError(ValueError):
    """A deny file that cannot be used; the message names the fix."""


class BrokenRecord(DenyFileError):
    """A deny file that must apply but does not load (the recorded one, gone or broken, or the job's): every call is
    refused but a plain read and the edit of it or of projects.json."""

    def __init__(self, message: str, path: Path):
        super().__init__(message)
        self.path = path


class Rule(NamedTuple):
    id: str
    tools: Tuple[str, ...]
    match: "re.Pattern[str]"
    message: str
    unless: Optional["re.Pattern[str]"] = None
    cwd: Optional["re.Pattern[str]"] = None
    unless_clean: bool = False
    people_only: bool = False
    unless_whole: Optional["re.Pattern[str]"] = None


def _regex(value, where: str, key: str) -> "re.Pattern[str]":
    if not isinstance(value, str) or not value:
        raise DenyFileError(f"{where}: {key} takes a regular expression")
    try:
        return re.compile(value, re.M)
    except Exception as exc:  # trap: a pattern can raise OverflowError or RecursionError as well as re.error, and a crashed load refuses the fix too
        raise DenyFileError(f"{where}: {key} is not a regular expression ({type(exc).__name__}: {exc}); fix it") from None


def _rule(raw, index: int, seen: set) -> Rule:
    where = f"rule {index + 1}"
    if not isinstance(raw, dict) or set(raw) - FIELDS or not {"id", "tools", "match", "message"} <= set(raw):
        raise DenyFileError(f"{where}: takes id, tools, match and message, and optional unless, unless_whole, cwd, "
                            "unless_clean and people_only")
    name = raw["id"]
    if not isinstance(name, str) or not name.strip() or name in seen:
        raise DenyFileError(f"{where}: id takes a name no other rule has")
    seen.add(name)
    where = f"rule {name!r}"
    tools = raw["tools"]
    if not isinstance(tools, list) or not tools or any(not isinstance(t, str) or t not in GROUPS for t in tools):
        raise DenyFileError(f"{where}: tools takes a list of \"shell\" (Bash, PowerShell) and \"edit\" "
                            "(Edit, Write, NotebookEdit, MultiEdit)")
    if not isinstance(raw["message"], str) or not raw["message"].strip():
        raise DenyFileError(f"{where}: message takes the fix, in one sentence, shown with the refusal")
    if any(not isinstance(raw.get(k, False), bool) for k in FLAGS):
        raise DenyFileError(f"{where}: ask, unless_clean and people_only take true or false")
    optional = {k: _regex(raw[k], where, k) for k in ("unless", "unless_whole", "cwd") if k in raw}
    return Rule(name, tuple(dict.fromkeys(t for g in tools for t in GROUPS[g])), _regex(raw["match"], where, "match"),
                raw["message"].strip(), unless_clean=raw.get("unless_clean", False),
                people_only=raw.get("people_only", False), **optional)


def load_rules(path: Path) -> List[Rule]:
    """The rules of a deny file; raises DenyFileError naming the fix. In a runtime snapshot that holds a copy of it, the
    rules of the live file and the copy both apply, and the copy's alone, with a line on stderr, when the live one is JSON
    of a newer format; a live one missing, unreadable or not JSON raises, as outside a snapshot (tasks/profile_pin.py)."""
    live, *pinned = profile_pin.deny_versions(path)
    if not pinned:
        return _file_rules(live)
    try:
        kept = _file_rules(pinned[0])
    except DenyFileError:
        return _file_rules(live)
    try:
        return list(dict.fromkeys(_file_rules(live) + kept))
    except NewerFormat as exc:
        print(f"deny: the live deny file {live} is of a format this code does not read ({exc}), so its snapshot copy's "
              "rules apply", file=sys.stderr)
        return kept


class NewerFormat(DenyFileError):
    """A deny file that is JSON but whose shape or rules this code rejects, as a newer format may be."""


def _file_rules(path: Path) -> List[Rule]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise DenyFileError(f"{path} does not exist: copy plugin/hooks/deny.example.json there and edit it") from None
    except Exception as exc:  # trap: JSON nested deep enough raises RecursionError, and a crashed load refuses the fix too
        raise DenyFileError(f"cannot read {path}: {type(exc).__name__}: {exc}; fix the JSON") from None
    raw = data.get("rules") if isinstance(data, dict) else None
    if not isinstance(raw, list):
        raise NewerFormat(f"{path} takes {{\"rules\": [...]}}; see plugin/hooks/deny.example.json")
    seen: set = set()
    try:
        return [_rule(r, i, seen) for i, r in enumerate(raw)]
    except Exception as exc:  # trap: any rule the checks above miss is a deny file error, so its fix goes through
        raise NewerFormat(f"{path}: {exc}") from None


def _merged_rules(path: Path) -> List[Rule]:
    """A snapshot job's merged deny file, written at its start: each rule this code reads, and a stderr line for each it
    does not, a live dispatch.deny_file rule of a newer format, which applies as its snapshot copy through job_rules."""
    try:
        return _file_rules(path)
    except NewerFormat as exc:
        data, why = json.loads(path.read_text(encoding="utf-8")), exc
    raw = data.get("rules") if isinstance(data, dict) else None
    if not isinstance(raw, list):
        raise why
    rules: List[Rule] = []
    for i, r in enumerate(raw):
        try:
            rules.append(_rule(r, i, set()))
        except Exception as exc:  # trap: a rule of a newer format is left out here; its snapshot copy still applies
            print(f"deny: {path} rule {i + 1} is of a format this code does not read ({exc}), so it is left out",
                  file=sys.stderr)
    return rules


def job_rules(ns=None) -> List[Rule]:
    """The extra rules of a dispatcher job: the deny file its runner names in LLMORCH_JOB_DENY_FILE, written at its start,
    and the project's dispatch.deny_file read again on each call, as the live projects file and its snapshot copy name it,
    so a rule added since the start applies; none outside a job."""
    named = os.environ.get(JOB_ENV, "").strip()
    if not named:
        return []
    try:
        project = [] if ns is None else profile_pin.deny_names(common.projects_file(ns), ns.project, "dispatch")
    except profile_pin.LiveFileError as exc:
        raise ProjectError(str(exc)) from None
    rules: List[Rule] = []
    for path in [Path(named), *project]:
        try:
            rules.extend(_merged_rules(path) if path == Path(named) and profile_pin.in_snapshot() else load_rules(path))
        except DenyFileError as exc:
            raise BrokenRecord(f"{exc}; it is a deny file of the job ({JOB_ENV} or dispatch.deny_file), so fix it",
                               path) from None
    return list(dict.fromkeys(rules))


def subject(tool: str, tool_input: dict) -> str:
    if tool in SHELL_TOOLS:
        return common.text(tool_input.get("command"))
    return common.text(tool_input.get("file_path") or tool_input.get("notebook_path")).replace("\\", "/")


SEPARATED = re.compile(r"(&&|\|\||(?<![<>])&(?!>)|[;|\n])")
VALUE_OPTIONS = {"-s", "--source", "--pathspec-from-file"}
REDIRECTING = ("--git-dir", "--work-tree", "--config-env")
UNMERGED = {"DD", "AU", "UD", "UA", "DU", "AA", "UU"}
GIT_VALUE_OPTIONS = {"-c", "--git-dir", "--work-tree", "--namespace", "--exec-path"}
WORKTREE_VALUE_OPTIONS = {"-b", "-B", "--reason"}
KEEPS_FRESH = {"checkout", "restore", "status", "log", "diff", "show"}
MOVES = {"cd", "pushd", "popd"}
MOVE_WORD = re.compile(r"(?<![\w./-])(?:cd|pushd|popd)(?![\w./-])")
GIT_VARIABLE = re.compile(r"GIT_\w*=")
GIT_WORD = re.compile(r"(?<![\w.-])git(?![\w.-])")
OTHER_MOVE = re.compile(r"(?i)(?<![\w./-])(?:set-location|sl|chdir|push-location|pop-location)(?![\w./-])")


def _full(base: str, directory: str) -> Optional[str]:
    if not directory or directory.startswith("~") or "$" in directory:
        return None
    return os.path.normpath(os.path.join(base, directory))


def _git_word(word: str) -> str:
    """A word that runs git, path-qualified or as git.exe in any case, read as git."""
    return "git" if re.fullmatch(r"(?i)(?:.*[\\/])?git(?:\.exe)?", word) else word


def _expands(path: str) -> bool:
    """A path the shell rewrites before git sees it (a variable or a ~), which git status would read as written."""
    return path.startswith("~") or "$" in path


def _fresh(path: str, fresh: Set[str]) -> bool:
    """Whether the path is in a tree a git worktree add earlier in the command makes."""
    key = os.path.normcase(path)
    return any(key == f or key.startswith(f.rstrip(os.sep) + os.sep) for f in fresh)


def _in(base: str, directory: str, fresh: Set[str]) -> Optional[str]:
    full = _full(base, directory)
    return full if full is not None and (os.path.isdir(full) or _fresh(full, fresh)) else None


def _git_at(words: List[str], base: str, fresh: Set[str]) -> Optional[Tuple[str, int]]:
    """The directory a git command runs in and the index of its subcommand; None when an option moves its repository."""
    where, i = base, 1
    while i < len(words) and words[i].startswith("-"):
        if words[i] == "-C":
            if i + 1 >= len(words):
                return None
            where = _in(where, words[i + 1], fresh)
            if where is None:
                return None
            i += 2
        elif words[i] in REDIRECTING or words[i].startswith(tuple(o + "=" for o in REDIRECTING)):
            return None
        elif words[i] == "-c" and words[i + 1:i + 2] and words[i + 1].lower().startswith("core.worktree"):
            return None
        elif words[i] in GIT_VALUE_OPTIONS:
            i += 2
        else:
            i += 1
    return where, i


def _added(words: List[str], base: str, fresh: Set[str]) -> Optional[str]:
    """The tree a git worktree add makes, when nothing is at its path yet; None for any other command."""
    at = _git_at(words, base, fresh)
    if at is None or words[at[1]:at[1] + 2] != ["worktree", "add"]:
        return None
    rest, skip = words[at[1] + 2:], False
    for k, w in enumerate(rest):
        if skip:
            skip = False
        elif w in WORKTREE_VALUE_OPTIONS:
            skip = True
        elif w == "--" or not w.startswith("-"):
            path = rest[k + 1] if w == "--" and k + 1 < len(rest) else w
            full = _full(at[0], path) if path != "--" else None
            return os.path.normcase(full) if full is not None and not os.path.lexists(full) else None
    return None


def _restored(words: List[str], base: str, fresh: Set[str]) -> Optional[Tuple[str, List[str]]]:
    at = _git_at(words, base, fresh)
    if at is None:
        return None
    where, i = at
    if i >= len(words) or words[i] not in ("checkout", "restore"):
        return None
    rest = words[i + 1:]
    if "--" in rest:
        return where, rest[rest.index("--") + 1:]
    if words[i] == "checkout":
        return where, []
    paths, skip = [], False
    for w in rest:
        if skip:
            skip = False
        elif w in VALUE_OPTIONS:
            skip = True
        elif not w.startswith("-"):
            paths.append(w)
    return where, paths


def _unfollowed(words: List[str]) -> bool:
    """A command whose directory or repository the check cannot follow: a cd that does not open it, a group, subshell,
    substitution or compound body, a GIT_ variable set, git inside a quoted string, or any word ahead of git."""
    if MOVES & set(words[1:]) or any(c in w for w in words for c in "(){}`") or any(GIT_VARIABLE.match(w) for w in words):
        return True
    if any(w != "git" and any(c.isspace() for c in w) and GIT_WORD.search(w) for w in words):
        return True
    return "git" in words and words.index("git") != 0 and words[0] not in MOVES


def _split(command: str) -> Optional[List[str]]:
    """The command's parts and the separators between them, as SEPARATED.split gives them, but read the way the shell
    reads them: a separator inside quotes or after an escape does not split, and a comment is dropped to its line's end.
    None for a quote left open, a substitution or a heredoc, whose text the split cannot follow."""
    if "$(" in command or "`" in command or "<<" in command:
        return None
    parts: List[str] = []
    current: List[str] = []
    i, word_start = 0, True
    while i < len(command):
        c = command[i]
        found = None if c in "\\'\"#" else SEPARATED.match(command, i)
        if c == "\\":
            current.append(command[i:i + 2])
            i, word_start = i + 2, False
        elif c in "'\"":
            end = i + 1
            while end < len(command) and command[end] != c:
                end += 2 if c == '"' and command[end] == "\\" else 1
            if end >= len(command):
                return None
            current.append(command[i:end + 1])
            i, word_start = end + 1, False
        elif c == "#" and word_start:
            end = command.find("\n", i)
            i = len(command) if end < 0 else end
        elif found:
            parts += ["".join(current), found.group()]
            current, i, word_start = [], found.end(), True
        else:
            current.append(c)
            i, word_start = i + 1, c.isspace()
    return parts + ["".join(current)]


def _steps(command: str) -> Optional[List[Tuple[str, bool]]]:
    """The commands of a line, each with whether it surely runs before the next and only && follows it, so that none after
    it runs if it fails or was skipped; None when a cd may not hold for a command after it: a line with a cd and a pipe,
    a background job or an ||, a cd an && makes depend on a command before it with a command after it that runs either
    way, or a PowerShell location command; or when the line cannot be split as the shell splits it."""
    if OTHER_MOVE.search(command):
        return None
    parts = _split(command.strip())
    if parts is None:
        return None
    if MOVE_WORD.search(command) and any(s in ("|", "||", "&") for s in parts[1::2]):
        return None
    steps: List[Tuple[str, bool]] = []
    between: List[str] = []
    last_move = ored = False
    for k, part in enumerate(parts):
        if k % 2:
            between.append(part)
            ored = part == "||" or ored and part not in (";", "\n", "&")
            continue
        if not part.strip():
            continue
        anded = not ored and all(s == "&&" for s in parts[k + 1::2])
        move = part.split()[0] in MOVES
        if move and "&&" in between and not last_move and not anded:
            return None
        steps.append((part, anded))
        between, last_move = [], move
    return steps


def _keeps_fresh(git: List[str], here: str, fresh: Set[str], segment: str) -> bool:
    """Whether a git command can leave no uncommitted work in a fresh tree: a checkout, restore or read with no redirect."""
    at = _git_at(git, here, fresh)
    return (at is not None and at[1] < len(git) and git[at[1]] in KEEPS_FRESH
            and not WRITES.search(QUIET_REDIRECT.sub(" ", segment)))


def paths_clean(command: str, cwd: str) -> bool:
    """Whether no git checkout or restore in the command can lose uncommitted work: each lands in a tree a git worktree
    add made earlier in the command, at a path that is empty now, joined to it by && alone and with only checkouts,
    restores, reads and cds between; or every path it names, or its whole tree when it names none it can tell, has no
    uncommitted change to a tracked file, read where it runs. An untracked file does not count, nor does a path a
    merge, rebase or cherry-pick left unmerged."""
    here: Optional[str] = cwd if cwd and os.path.isdir(cwd) else None
    checks: List[Tuple[str, List[str]]] = []
    fresh: Set[str] = set()
    restores = 0
    steps = _steps(command)
    if steps is None:
        return False
    for segment, anded in steps:
        if "git" not in segment.lower() and not MOVE_WORD.search(segment) and not re.search(r"[(){}`]|GIT_", segment):
            fresh.clear()
            continue
        if "\\" in segment:
            return False
        try:
            words = [_git_word(w) for w in shlex.split(segment)]
        except ValueError:
            return False
        if not words:
            continue
        if _unfollowed(words):
            return False
        if words[0] in MOVES:
            if words[0] == "popd" or len(words) != 2 or here is None:
                return False
            here = _in(here, words[1], fresh)
            if here is None:
                return False
        elif "git" in words:
            if here is None:
                return False
            git = words[words.index("git"):]
            made = _added(git, here, fresh)
            if made is not None:
                fresh.update([made] if anded else [])
                continue
            if not _keeps_fresh(git, here, fresh, segment):
                fresh.clear()
            if not {"checkout", "restore"} & set(git):
                continue
            found = _restored(git, here, fresh)
            if found is None or any(_expands(p) for p in found[1]):
                return False
            restores += 1
            if not _fresh(found[0], fresh):
                checks.append(found)
        else:
            fresh.clear()
    if not restores:
        return False
    for where, paths in checks:
        try:
            done = subprocess.run(["git", "-C", where, "status", "--porcelain", "--untracked-files=no", "--", *paths],
                                  capture_output=True, text=True, timeout=10)
        except (OSError, subprocess.SubprocessError):
            return False
        if done.returncode != 0 or any(line[:2] not in UNMERGED for line in done.stdout.splitlines() if line.strip()):
            return False
    return True


UNREAD = Rule("shell-text-open", SHELL_TOOLS, re.compile(r"(?!)"),
              "this command leaves a quote, here-string, block comment or substitution open, so the deny rules cannot read "
              "it as the shell would: close it, or write the text to a file and pass the file")


def _hit(rule: Rule, texts: Tuple[str, ...], given: str) -> bool:
    """Whether a text matches the rule and its unless does not clear it, and its unless_whole does not match the whole
    command as written, read by no shell reading."""
    if rule.unless_whole is not None and rule.unless_whole.fullmatch(given):
        return False
    return any(rule.match.search(t) and not (rule.unless and rule.unless.search(t)) for t in texts)


def hits(rules: List[Rule], data: dict) -> List[Rule]:
    """The rules a call hits; a shell command is matched as written and as the shell reads its escapes, a hit in either
    counting, and one left open hits UNREAD when any rule reads its tool."""
    tool = data.get("tool_name", "")
    given = subject(tool, common.tool_input(data))
    reading = shell_text.read(given, tool == "PowerShell") if tool in SHELL_TOOLS else shell_text.Reading((given,), True)
    here = common.text(data.get("cwd")).replace("\\", "/")
    job = bool(os.environ.get(JOB_ENV, "").strip())
    live = [r for r in rules if tool in r.tools and not (job and r.people_only)]
    found = [r for r in live if _hit(r, reading.texts, given) and (r.cwd is None or r.cwd.search(here))]
    if live and not reading.closed:
        found.append(UNREAD)
    return [r for r in found if not (r.unless_clean and paths_clean(given, common.text(data.get("cwd"))))]


def answer(found: List[Rule], note: str = "") -> int:
    """Refuses at once with every hit rule's message (a rule marked ask in an older deny file refuses the same way); a
    note (the rules come from the last config that loaded) is said with every answer."""
    tail = f" [{note}]" if note else ""
    if found:
        print("denied: " + "; ".join(r.message for r in found) + tail, file=sys.stderr)
        return 2
    if note:
        print(json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", "additionalContext": note}}))
    return 0


def _fixing(data: dict, files: List[Path]) -> bool:
    """Whether the call edits one of the config files, which a broken config must still let through."""
    path = subject(data.get("tool_name", ""), common.tool_input(data))
    return data.get("tool_name") in EDIT_TOOLS and any(path and Path(path).resolve() == f.resolve() for f in files)


WRITES = re.compile(r"[<>]|--output|--ext-diff|--textconv|--open-files-in-pager")
QUIET_REDIRECT = re.compile(r"\d?>&\d|\d?>>?\s*/dev/null")


def _reading(data: dict) -> bool:
    tool = data.get("tool_name")
    return tool in SHELL_TOOLS and plain_read(subject(tool, common.tool_input(data)), tool == "PowerShell")


def _named_now(ns) -> Optional[Path]:
    """The deny file a projects.json that does not load still names, read as plain JSON (the project's
    coordination.deny_file, resolved as the loader resolves it), or None when the file does not parse or names none."""
    try:
        path = common.projects_file(ns)
        named = json.loads(profile_pin.read_path(path).read_text(encoding="utf-8"))["projects"][ns.project]["coordination"]["deny_file"]
        return (path.parent / Path(named).expanduser()).resolve() if isinstance(named, str) and named.strip() else None
    except Exception:  # trap: any shape of a broken file only means it names no deny file the hook can read
        return None


def _usable(paths: List[Path], recorded: Optional[Path], note: str) -> Tuple[List[Rule], str]:
    """The rules of each of the fallback's deny files that loads, with the note naming each other one: a file only the
    broken config names adds no rule when it does not load. Raises BrokenRecord when the recorded file does not load,
    there or gone, and DenyFileError when none of them loads."""
    rules: List[Rule] = []
    failed: List[str] = []
    for path in paths:
        try:
            rules.extend(load_rules(path))
        except DenyFileError as exc:
            if path == recorded:
                raise BrokenRecord(f"{exc}; it is the deny file the last config that loaded named, so restore or fix it",
                                   path) from None
            failed.append(str(exc))
    if paths and len(failed) == len(paths):
        raise DenyFileError("; ".join(failed))
    return list(dict.fromkeys(rules)), note + "".join(f"; {why}, so it adds no rule" for why in failed)


class Found(NamedTuple):
    paths: List[Path]
    note: str = ""
    recorded: Optional[Path] = None
    fallback: bool = False


def _dropped(ns, name: str) -> Optional[Found]:
    """A config that loads but names no deny file, while the record names one: its rules stay, with a note, and the record
    is kept, so deleting the key never drops the rules; raises BrokenRecord when that file is gone."""
    kept = last_good.recall(ns)
    if kept is None or kept.deny_file is None:
        return None
    if not os.path.lexists(kept.deny_file):
        raise BrokenRecord(f"{name} names no coordination.deny_file and {kept.deny_file}, the deny file the last config "
                           f"that named one named, is gone: put the key back in {name}, restore that file, or delete "
                           f"{last_good.path_for(ns)} in a terminal outside the agent to drop its rules", kept.deny_file)
    return Found([kept.deny_file], (f"{name} names no coordination.deny_file, but the last config that named one named "
                                    f"{kept.deny_file}, so its rules apply: put the key back, or delete "
                                    f"{last_good.path_for(ns)} to drop them"), kept.deny_file)


def _deny_files(ns) -> Found:
    """The project's deny files, a note for the answer, the recorded file and whether they are the fallback. A config that
    loads is recorded beside projects.json; one that does not (an edit broke it, or a key only a change not yet pulled
    knows) gives the deny file of the last one that did and the one the broken file still names, for the deny rules
    alone, so the fallback never has fewer rules than either config and the other hooks keep their own answers. Raises
    ProjectError, naming projects.json as the fault, when neither is known."""
    name = common.projects_file(ns).name
    try:
        rule = common.load(ns)
    except Exception as exc:  # trap: a malformed value can raise more than ProjectError, and a crashed hook lets the call through unread
        kept, named = last_good.recall(ns), _named_now(ns)
        why = str(exc) if isinstance(exc, ProjectError) else f"{type(exc).__name__}: {exc}"
        if kept is None and named is None:
            raise ProjectError(f"{why} [{name} does not load, names no deny file and no config that loaded is on "
                               f"record, so run agent_tools config-check and fix {name}]") from None
        recorded = kept.deny_file if kept is not None else None
        found = [p for p in dict.fromkeys((recorded, named)) if p is not None]
        return Found(found, (f"{name} does not load ({why}); these deny rules come from the deny files the last config "
                             f"that loaded and the broken one name, so run agent_tools config-check and fix {name}"),
                     recorded, True)
    try:
        live = profile_pin.live_deny_name(common.projects_file(ns), ns.project, "coordination")
    except profile_pin.LiveFileError as exc:
        raise ProjectError(str(exc)) from None
    if rule.deny_file is None and live is None:
        dropped = _dropped(ns, name)
        if dropped is not None:
            return dropped
    if not profile_pin.in_snapshot():
        last_good.remember(ns, rule.deny_file)
    return Found([p for p in dict.fromkeys((rule.deny_file, live)) if p is not None])


def _decide(ns, data: dict) -> int:
    files = [common.projects_file(ns)]
    note = ""
    try:
        found = _deny_files(ns)
        files.extend(found.paths)
        note = found.note
        if found.fallback or found.recorded is not None:
            rules, note = _usable(found.paths, found.recorded, note)
        else:
            rules = [r for path in found.paths for r in load_rules(path)]
        return answer(hits(rules + job_rules(ns), data), note)
    except (ProjectError, DenyFileError) as exc:
        fixes = [files[0], exc.path] if isinstance(exc, BrokenRecord) else files
        if _fixing(data, fixes) or _reading(data):
            return 0
        tail = f" [{note}]" if note else ""
        print(f"denied: the deny hook cannot read its rules, so nothing runs until they are fixed: {exc}{tail}", file=sys.stderr)
        return 2


def main(argv=None) -> int:
    ns = common.parse(argv)
    try:
        data = common.stdin_call()
    except Exception as exc:  # trap: a call nested deep enough raises RecursionError, and a crashed hook lets the call through unread
        print(f"denied: the deny hook cannot read the call on stdin ({type(exc).__name__}: {exc}), so it refuses it",
              file=sys.stderr)
        return 2
    if data.get("tool_name") not in SHELL_TOOLS + EDIT_TOOLS:
        return 0
    try:
        return _decide(ns, data)
    except Exception as exc:  # trap: a hook that crashes exits 1 and the call runs unread, so an unexpected error refuses it
        print(f"denied: the deny hook failed ({type(exc).__name__}: {exc}), so nothing runs until it is fixed", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
