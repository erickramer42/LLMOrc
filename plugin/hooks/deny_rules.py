"""The deny hook's rules on shell and edit tools: refuses at once what the project's deny file lists, naming the safe way."""

import json
import os
import re
import shlex
import subprocess
import sys
from pathlib import Path
from typing import Callable, Dict, List, NamedTuple, Optional, Set, Tuple

from plugin.hooks import common, dispatch_live, last_good, pr_text_ok, shell_commands, shell_text, web_mark
from plugin.hooks.deny_hook import plain_read
from tasks import profile_pin
from tasks.projects import ProjectError

SHELL_TOOLS = ("Bash", "PowerShell")
EDIT_TOOLS = ("Edit", "Write", "NotebookEdit", "MultiEdit")
READ_TOOLS = ("Read", "Glob", "Grep")
GROUPS = {"shell": SHELL_TOOLS, "edit": EDIT_TOOLS, "read": READ_TOOLS}
JOB_ENV = "LLMORCH_JOB_DENY_FILE"
FIELDS = {"id", "tools", "match", "unless", "unless_whole", "cwd", "message", "ask", "unless_clean", "people_only", "live_branch",
          "outside_cwd", "unless_pr_text", "after_web"}
FLAGS = ("ask", "unless_clean", "people_only", "live_branch", "outside_cwd", "unless_pr_text", "after_web")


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
    live_branch: bool = False
    outside_cwd: bool = False
    unless_pr_text: bool = False
    after_web: bool = False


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
                            "unless_clean, people_only, live_branch, outside_cwd, unless_pr_text and after_web")
    name = raw["id"]
    if not isinstance(name, str) or not name.strip() or name in seen:
        raise DenyFileError(f"{where}: id takes a name no other rule has")
    seen.add(name)
    where = f"rule {name!r}"
    tools = raw["tools"]
    if not isinstance(tools, list) or not tools or any(not isinstance(t, str) or t not in GROUPS for t in tools):
        raise DenyFileError(f"{where}: tools takes a list of \"shell\" (Bash, PowerShell), \"edit\" "
                            "(Edit, Write, NotebookEdit, MultiEdit) and \"read\" (Read, Glob, Grep)")
    if not isinstance(raw["message"], str) or not raw["message"].strip():
        raise DenyFileError(f"{where}: message takes the fix, in one sentence, shown with the refusal")
    if any(not isinstance(raw.get(k, False), bool) for k in FLAGS):
        raise DenyFileError(f"{where}: ask, unless_clean, outside_cwd, unless_pr_text, people_only, live_branch and after_web "
                            "take true or false")
    optional = {k: _regex(raw[k], where, k) for k in ("unless", "unless_whole", "cwd") if k in raw}
    return Rule(name, tuple(dict.fromkeys(t for g in tools for t in GROUPS[g])), _regex(raw["match"], where, "match"),
                raw["message"].strip(), unless_clean=raw.get("unless_clean", False),
                people_only=raw.get("people_only", False), live_branch=raw.get("live_branch", False),
                outside_cwd=raw.get("outside_cwd", False), unless_pr_text=raw.get("unless_pr_text", False),
                after_web=raw.get("after_web", False), **optional)


def load_rules(path: Path) -> List[Rule]:
    """The rules of a deny file; raises DenyFileError naming the fix. In a runtime snapshot each rule of the live file
    that this code reads applies, with the rules of its snapshot copy when there is one, and a live rule of a newer format
    (its known fields pass and it carries a key this code does not know) is left out with a stderr line; any other fault
    of the live file raises, as outside a snapshot (tasks/profile_pin.py)."""
    live, *pinned = profile_pin.deny_versions(path)
    rules = _file_rules(live, profile_pin.in_snapshot())
    for copy in pinned:
        try:
            rules += _file_rules(copy)
        except DenyFileError:
            continue
    return list(dict.fromkeys(rules))


def _file_rules(path: Path, newer_ok: bool = False) -> List[Rule]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise DenyFileError(f"{path} does not exist: copy plugin/hooks/deny.example.json there and edit it") from None
    except Exception as exc:  # trap: JSON nested deep enough raises RecursionError, and a crashed load refuses the fix too
        raise DenyFileError(f"cannot read {path}: {type(exc).__name__}: {exc}; fix the JSON") from None
    raw = data.get("rules") if isinstance(data, dict) else None
    if not isinstance(raw, list):
        raise DenyFileError(f"{path} takes {{\"rules\": [...]}}; see plugin/hooks/deny.example.json")
    seen: set = set()
    rules: List[Rule] = []
    for i, r in enumerate(raw):
        try:
            rules.append(_rule(r, i, seen))
        except Exception as exc:  # trap: any rule the checks above miss is a deny file error, so its fix goes through
            typo = typo_of(r)
            if typo is not None:
                raise DenyFileError(f"{path}: rule {i + 1}: {typo[0]!r} is no rule key; fix it to {typo[1]!r}") from None
            if not (newer_ok and _newer(r, i, seen)):
                raise DenyFileError(f"{path}: {exc}") from None
            print(f"deny: {path} rule {i + 1} has a key this code does not know ({exc}), so it is left out", file=sys.stderr)
    return rules


TYPO_DISTANCE = 2


def _distance(a: str, b: str) -> int:
    """The edit distance between two keys: insertions, deletions and substitutions, each counted once."""
    row = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        prev, row[0] = row[0], i
        for j, cb in enumerate(b, 1):
            prev, row[j] = row[j], min(row[j] + 1, row[j - 1] + 1, prev + (ca != cb))
    return row[-1]


def typo_of(raw) -> Optional[Tuple[str, str]]:
    """A key of a rule this code does not know that is within TYPO_DISTANCE edits of one it does (unles for unless,
    cwdd for cwd), with that known key; None when it has none. A typo is a fault of the file, never a newer key, so a
    snapshot refuses it rather than leave the rule out."""
    if not isinstance(raw, dict):
        return None
    for key in raw:
        if not isinstance(key, str) or key in FIELDS:
            continue
        near = min(FIELDS, key=lambda k: (_distance(key.lower(), k), k))
        if _distance(key.lower(), near) <= TYPO_DISTANCE:
            return key, near
    return None


def _newer(raw, index: int, seen: set) -> bool:
    """Whether a rejected rule is of a newer format: an object with a key this code does not know, whose known fields
    pass as a rule; its id stays taken."""
    if not isinstance(raw, dict) or not set(raw) - FIELDS:
        return False
    try:
        _rule({k: v for k, v in raw.items() if k in FIELDS}, index, seen)
    except Exception:  # trap: a known field that fails is a fault of the file, not a newer format
        return False
    return True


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
            rules.extend(load_rules(path))
        except DenyFileError as exc:
            raise BrokenRecord(f"{exc}; it is a deny file of the job ({JOB_ENV} or dispatch.deny_file), so fix it",
                               path) from None
    return list(dict.fromkeys(rules))


def subject(tool: str, tool_input: dict) -> str:
    if tool in SHELL_TOOLS:
        return common.text(tool_input.get("command"))
    if tool in ("Glob", "Grep"):
        return common.text(tool_input.get("path") or ".").replace("\\", "/")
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
GIT_VARIABLE = re.compile(r"(?i:GIT_\w*\+?=)|GIT_\w")
ENV_GIT = re.compile(r"(?i)env:GIT_")
ASSIGNMENT_WORD = re.compile(r"[A-Za-z_]\w*\+?=")
OPAQUE = {"source", ".", "eval", "alias"}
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


def _forced(rest: List[str]) -> bool:
    return any(w == "--force" or re.fullmatch(r"-[a-zA-Z]*f[a-zA-Z]*", w) for w in rest)


class Discard(NamedTuple):
    """A git subcommand that can discard uncommitted work: when tells from the words after it whether this call does,
    and reads what the dirty-tree check reads: paths (the paths it names, its whole tree when it names none it can tell),
    tree (its whole tree), untracked (the paths it names, untracked files counting, ignored ones too with -x or -X) or
    never (no tree to check: it discards stashed work, so it is never clean)."""
    when: Callable[[List[str]], bool]
    reads: str


DISCARDS = {
    "checkout": Discard(lambda rest: True, "paths"),
    "restore": Discard(lambda rest: True, "paths"),
    "reset": Discard(lambda rest: "--hard" in rest, "tree"),
    "switch": Discard(lambda rest: _forced(rest) or "--discard-changes" in rest, "tree"),
    "clean": Discard(_forced, "untracked"),
    "stash": Discard(lambda rest: rest[:1] in (["drop"], ["clear"]), "never"),
}
CHECKOUT_VALUES = {"-b", "-B", "--orphan", "--conflict"}
CLEAN_VALUES = {"-e", "--exclude"}


class Check(NamedTuple):
    """One dirty-tree check: where, the paths (the whole tree when empty) and whether untracked or ignored files count."""
    where: str
    paths: List[str]
    untracked: bool = False
    ignored: bool = False
    scratch: bool = False


def _operands(rest: List[str], values: Set[str]) -> List[str]:
    paths, skip = [], False
    for w in rest:
        if skip:
            skip = False
        elif w in values:
            skip = True
        elif not w.startswith("-"):
            paths.append(w)
    return paths


def _toplevel(path: str) -> str:
    """The top of the working tree git finds at path, real and case-folded; empty when git finds none or is slow."""
    try:
        done = subprocess.run(["git", "--no-optional-locks", "-C", path, "rev-parse", "--show-toplevel"], capture_output=True,
                              text=True, timeout=2)
    except (OSError, subprocess.SubprocessError):
        return ""
    return os.path.normcase(os.path.realpath(done.stdout.strip())) if done.returncode == 0 and done.stdout.strip() else ""


def _scratch(where: str, job: str) -> bool:
    """Whether a git command runs in the top of a worktree under this job's own scratch folder (<parent of the job's tree>/
    .scratch/<the job's tree name>/<tree>), a copy the job made to check a test against the parent and removes again: a
    restore there loses nothing of the job's own work. A tree outside the folder, a path that climbs out of it, a plain
    folder, another job's folder and the job's own tree are not one."""
    if not job or ".." in os.path.normpath(where).replace("\\", "/").split("/"):
        return False
    tree = _toplevel(job)
    if not tree:
        return False
    folder = os.path.join(os.path.dirname(tree), os.path.normcase(".scratch"), os.path.basename(tree))
    found = _toplevel(where)
    return bool(found) and found != tree and os.path.dirname(found) == os.path.normcase(os.path.normpath(folder)) \
        and os.path.normcase(os.path.realpath(where)) == found


def _discarded(words: List[str], base: str, fresh: Set[str], job: str = "") -> Optional[Check]:
    """The check a git command that discards uncommitted work needs, by DISCARDS; a check of no paths in no tree for a
    git command that discards nothing, and None when the command cannot be followed or is never clean."""
    at = _git_at(words, base, fresh)
    if at is None:
        return None
    where, i = at
    form = DISCARDS.get(words[i]) if i < len(words) else None
    rest = words[i + 1:]
    if form is None or not form.when(rest):
        return Check("", [])
    if form.reads == "never":
        return None
    if _scratch(where, job):
        return Check(where, [], scratch=True)
    if form.reads == "tree":
        return Check(where, [])
    if form.reads == "untracked":
        paths = rest[rest.index("--") + 1:] if "--" in rest else _operands(rest, CLEAN_VALUES)
        return Check(where, paths, True, any(re.fullmatch(r"-[a-zA-Z]*[xX][a-zA-Z]*", w) for w in rest))
    if "--" in rest:
        return Check(where, rest[rest.index("--") + 1:])
    if words[i] == "checkout":
        operands = _operands(rest, CHECKOUT_VALUES)
        named = not _forced(rest) and (len(operands) > 1 or operands == ["."])
        return Check(where, operands if named else [])
    return Check(where, _operands(rest, VALUE_OPTIONS))


def _unfollowed(words: List[str]) -> bool:
    """A command whose directory or repository the check cannot follow: a cd that does not open it, a group, subshell,
    substitution or compound body, a GIT_ variable set or named, git inside a quoted string, or any word ahead of git."""
    if MOVES & set(words[1:]) or any(c in w for w in words for c in "(){}`") or any(GIT_VARIABLE.match(w) for w in words):
        return True
    if any(w != "git" and any(c.isspace() for c in w) and GIT_WORD.search(w) for w in words):
        return True
    return "git" in words and words.index("git") != 0 and words[0] not in MOVES


def _opaque(words: List[str], powershell: bool) -> bool:
    """A command whose effect the check cannot read from its words: a sourced script, eval or alias, or a command word built
    from a variable (a PowerShell $name = value assignment aside)."""
    if powershell:
        return words[0] == "." or "$" in words[0] and not ("=" in words[0] or len(words) > 1 and words[1].endswith("="))
    command = next((w for w in words if not ASSIGNMENT_WORD.match(w)), "")
    return command in OPAQUE or "$" in command


def _inner(words: List[str]) -> Optional[List[str]]:
    """The words, with the words of each one that holds whitespace (a string a shell -c may run) added, read as git;
    None when such a string leaves a quote open."""
    found = list(words)
    for word in words:
        if any(c.isspace() for c in word):
            try:
                found += [_git_word(w) for w in shlex.split(word)]
            except ValueError:
                return None
    return found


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


class Step(NamedTuple):
    """One command of a line: only && joins it to the one before (it runs only when that one succeeded), no || before
    it in its list leaves it in doubt (sure), it starts a list (after nothing, a ; or a newline) and no pipe or
    background job takes it out of this shell (local)."""
    text: str
    joined: bool
    sure: bool
    starts: bool
    local: bool


def _steps(command: str) -> Optional[List[Step]]:
    """The commands of a line, as Steps; None when a cd may not hold for a command after it: a line with a cd and a pipe,
    a background job or an ||, a cd an && makes depend on a command before it with a command after it that runs either
    way, or a PowerShell location command; or when the line cannot be split as the shell splits it."""
    if OTHER_MOVE.search(command):
        return None
    parts = _split(command.strip())
    if parts is None:
        return None
    if MOVE_WORD.search(command) and any(s in ("|", "||", "&") for s in parts[1::2]):
        return None
    steps: List[Step] = []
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
        after = parts[k + 1] if k + 1 < len(parts) else ""
        steps.append(Step(part, between == ["&&"], not ored, set(between) <= {";", "\n"}, after not in ("|", "&")))
        between, last_move = [], move
    return steps


def _keeps_fresh(git: List[str], here: str, fresh: Set[str], segment: str) -> bool:
    """Whether a git command can leave no uncommitted work in a fresh tree: a checkout, restore or read with no redirect."""
    at = _git_at(git, here, fresh)
    return (at is not None and at[1] < len(git) and git[at[1]] in KEEPS_FRESH
            and not WRITES.search(QUIET_REDIRECT.sub(" ", segment)))


ASSIGNMENT = re.compile(r"([A-Za-z_][A-Za-z0-9_]*)=([\w./:@+,-]*)")
EXPANSION = re.compile(r"\$(?:\{([A-Za-z_][A-Za-z0-9_]*)\}|([A-Za-z_][A-Za-z0-9_]*))")
SHELL_OWNED = frozenset([
    "PWD", "OLDPWD", "_", "IFS", "CDPATH", "HOME", "RANDOM", "SRANDOM", "SECONDS", "LINENO", "BASHPID", "BASH_COMMAND",
    "BASH_SUBSHELL", "BASH_ARGV0", "BASH_LINENO", "BASH_SOURCE", "BASH_REMATCH", "EPOCHSECONDS", "EPOCHREALTIME",
    "HISTCMD", "FUNCNAME", "GROUPS", "DIRSTACK", "PIPESTATUS", "PPID", "UID", "EUID", "SHELLOPTS", "BASHOPTS",
    "COMP_WORDBREAKS", "OPTIND", "OPTARG", "REPLY"])
IFS_SET = re.compile(r"(?<![\w$])IFS\+?=")
CDPATH_SET = re.compile(r"(?<![\w$])CDPATH\+?=")
LOCAL_DIRECTORY = re.compile(r"\.\.?(?:[/\\]|$)|[/\\]|[A-Za-z]:")
STATUS_READING: List[str] = []


def _assigned(segment: str) -> Optional[Dict[str, str]]:
    """The variables a command of plain assignments alone sets, each to a value the shell does not expand (no $, ~,
    quote-held space, glob or separator); None for any other command and for one that sets a GIT_ variable."""
    if any(c in segment for c in "$`\\(){}"):
        return None
    try:
        words = shlex.split(segment)
    except ValueError:
        return None
    found = [ASSIGNMENT.fullmatch(w) for w in words]
    if not words or not all(found) or any(m.group(1).upper().startswith("GIT_") for m in found):
        return None
    return {m.group(1): m.group(2) for m in found}


def _expanded(segment: str, values: Dict[str, str]) -> str:
    """The command with each $NAME or ${NAME} of a variable the line set earlier written as its value, outside single
    quotes, where the shell leaves it as written."""
    parts, i, single, double = [], 0, False, False
    while i < len(segment):
        found = None if single else EXPANSION.match(segment, i)
        name = found and (found.group(1) or found.group(2))
        if found and name in values:
            parts.append(values[name])
            i = found.end()
            continue
        c = segment[i]
        single = not single if c == "'" and not double else single
        double = not double if c == '"' and not single else double
        parts.append(c)
        i += 1
    return "".join(parts)


class _Walk:
    """What paths_clean carries along a line: where it runs, the trees a git worktree add made, the variables the line
    set (kept: set at the start of a list; chained: set behind an &&, which hold only while && joins what follows), and
    the restores it found with the trees to check. A PowerShell line follows no variable, and a CDPATH set in the line
    or the hook's environment leaves a cd to a bare name unfollowed, since the shell may find it in another directory."""

    def __init__(self, cwd: str, powershell: bool = False, cdpath: bool = False):
        self.powershell, self.cdpath = powershell, cdpath
        self.here: Optional[str] = cwd if cwd and os.path.isdir(cwd) else None
        self.job = self.here or ""
        self.checks: List[Tuple[str, List[str]]] = []
        self.fresh: Set[str] = set()
        self.kept: Dict[str, str] = {}
        self.chained: Dict[str, str] = {}
        self.restores = 0

    def forget(self) -> None:
        """Another command, which may write a tree or set a variable."""
        self.fresh.clear()
        self.kept.clear()
        self.chained.clear()

    def assign(self, step: Step, found: Dict[str, str]) -> None:
        for name, value in found.items():
            self.kept.pop(name, None)
            self.chained.pop(name, None)
            if step.local and step.sure and (step.starts or step.joined) and name not in SHELL_OWNED:
                (self.kept if step.starts else self.chained)[name] = value

    def step(self, step: Step) -> bool:
        """Reads one command, by the words the shell reads from it (quotes taken out, so c''d is cd and g''it is git);
        False when the check cannot follow it: a bash backslash, a PowerShell env:GIT_ variable, a command word built
        from a variable, a sourced script, eval or alias, or a cd spelled with quotes."""
        segment = step.text
        if not step.joined:
            self.fresh.clear()
            self.chained.clear()
        found = None if self.powershell else _assigned(segment)
        if found is not None:
            self.assign(step, found)
            return True
        if not self.powershell and "\\" in segment or self.powershell and ENV_GIT.search(segment):
            return False
        try:
            words = [_git_word(w) for w in shlex.split(_expanded(segment, {**self.kept, **self.chained}))]
        except ValueError:
            return False
        if any("${" in w for w in words):
            self.kept.clear()
            self.chained.clear()
        if not words:
            return True
        if _opaque(words, self.powershell):
            return False
        inner = _inner(words)
        if inner is None:
            return False
        if not ({"git"} | MOVES) & set(inner) and not any(GIT_WORD.search(w) or MOVE_WORD.search(w) for w in inner) \
                and not re.search(r"(?i)[(){}`]|GIT_", segment) and not any("GIT_" in w.upper() for w in inner):
            self.forget()
            return True
        if "\\" in segment or ({"git"} | MOVES) & set(inner[len(words):]):
            return False
        if _unfollowed(words):
            return False
        if words[0] in MOVES and segment.split()[0] != words[0]:
            return False
        if words[0] in MOVES:
            if words[0] == "popd" or len(words) != 2 or self.here is None:
                return False
            if self.cdpath and not LOCAL_DIRECTORY.match(words[1]):
                return False
            self.here = _in(self.here, words[1], self.fresh)
            return self.here is not None
        if "git" not in words:
            self.forget()
            return True
        return self.here is not None and self.git(words[words.index("git"):], segment, step.sure)

    def git(self, git: List[str], segment: str, sure: bool) -> bool:
        made = _added(git, self.here, self.fresh)
        if made is not None:
            self.fresh.update([made] if sure else [])
            return True
        if not _keeps_fresh(git, self.here, self.fresh, segment):
            self.fresh.clear()
        if not set(DISCARDS) & set(git):
            return True
        found = _discarded(git, self.here, self.fresh, self.job)
        if found is None or any(_expands(p) for p in found.paths):
            return False
        if not found.where:
            return True
        self.restores += 1
        if not found.scratch and not _fresh(found.where, self.fresh):
            self.checks.append(found)
        return True


def paths_clean(command: str, cwd: str, powershell: bool = False) -> bool:
    """Whether no git command in the command can lose uncommitted work, read by DISCARDS (checkout, restore, reset --hard,
    switch -f, clean -f; a stash drop or clear is never clean, and clean counts untracked files): each lands in a tree a
    git worktree add made earlier in the command, at a path that is empty now, joined to it by && alone and with only
    checkouts, restores, reads and cds between; or every path it names, or its whole tree when it names none it can
    tell, has no uncommitted change to a tracked file, read where it runs. A tree may be named by a variable a bash line
    set to a plain value, but not by one the shell owns (SHELL_OWNED), and a line that sets IFS is never clean. An
    untracked file does not count, nor does a path a merge, rebase or cherry-pick left unmerged."""
    steps = None if not powershell and IFS_SET.search(command) else _steps(command)
    if steps is None:
        return False
    walk = _Walk(cwd, powershell, bool(os.environ.get("CDPATH")) or bool(CDPATH_SET.search(command)))
    if not all(walk.step(step) for step in steps) or not walk.restores:
        return False
    for check in walk.checks:
        where = check.where
        STATUS_READING[:] = [where]
        shown = ["--untracked-files=all"] + (["--ignored"] if check.ignored else []) if check.untracked else ["--untracked-files=no"]
        try:
            done = subprocess.run(["git", "-C", where, "status", "--porcelain", *shown, "--", *check.paths],
                                  capture_output=True, text=True, timeout=10)
        except (OSError, subprocess.SubprocessError):
            STATUS_READING.clear()
            return False
        STATUS_READING.clear()
        if done.returncode != 0 or any(line[:2] not in UNMERGED for line in done.stdout.splitlines() if line.strip()):
            return False
    return True


NEVER = re.compile(r"(?!)")
UNREAD = Rule("shell-text-open", SHELL_TOOLS, NEVER,
              "this command leaves a quote, here-string, block comment or substitution open, so the deny rules cannot read "
              "it as the shell would: close it, or write the text to a file and pass the file")
MAX_COMMAND, MAX_SIMPLE, MAX_COMMANDS = 65536, 2000, 512
SPLIT = "more than the deny rules read in time: split it into smaller calls, or write the text to a file and pass the file"
DEEP = Rule("shell-text-deep", SHELL_TOOLS, NEVER,
            f"this command nests quotes, substitutions or arithmetic more than {shell_text.MAX_DEPTH} deep, {SPLIT}")
LONG = Rule("shell-text-long", SHELL_TOOLS, NEVER, f"this command is over {MAX_COMMAND:,} characters, {SPLIT}")
LONG_ONE = Rule("shell-text-long-command", SHELL_TOOLS, NEVER,
                f"one command in this call is over {MAX_SIMPLE:,} characters (a run of spaces counted once), {SPLIT}")
MANY = Rule("shell-text-many", SHELL_TOOLS, NEVER, f"this call holds over {MAX_COMMANDS} commands, {SPLIT}")
BUILT = Rule("git-word-expansion", SHELL_TOOLS, NEVER,
             "a git or gh subcommand or option built from an expansion ($, a backtick or a brace list) is known only when "
             "the shell runs it, so no rule can read it: write the word out; a quoted expansion in an argument "
             "(\"$B\", -m \"$(cat msg.txt)\") passes")
COMMAND_END = re.compile(r"[;&|\n]+")


def _built(texts: Tuple[str, ...], powershell: bool) -> bool:
    """Whether a git or gh command in the texts has a subcommand or option the shell builds at run time."""
    return any(shell_commands.expanded_slot(line, powershell)
               for line in shell_commands.lines(texts, powershell, ticks=True))
SPACES = re.compile(r"\s+")


def _over(texts: Tuple[str, ...]) -> Optional[Rule]:
    """The size limit a reading passes, which no rule is matched past: a command over MAX_SIMPLE characters, a run of
    whitespace counted once, or over MAX_COMMANDS commands."""
    if texts and len(COMMAND_END.findall(texts[0])) >= MAX_COMMANDS:
        return MANY
    if any(len(SPACES.sub(" ", part)) > MAX_SIMPLE for text in texts for part in COMMAND_END.split(text)):
        return LONG_ONE
    return None


def _hit(rule: Rule, texts: Tuple[str, ...], given: str, lines: Tuple[str, ...] = ()) -> bool:
    """Whether a text or a canonical line matches the rule and its unless does not clear it, and its unless_whole does
    not match the whole command as written, read by no shell reading. A line's hit is cleared by an unless that matches
    the line or any text, since the line has lost the prefix (an assignment such as `GH_TOKEN=...`) the unless may read."""
    if rule.unless_whole is not None and rule.unless_whole.fullmatch(given):
        return False
    if any(rule.match.search(t) and not (rule.unless and rule.unless.search(t)) for t in texts):
        return True
    hit = [t for t in lines if rule.match.search(t)]
    if not hit or rule.unless is None:
        return bool(hit)
    return not any(rule.unless.search(t) for t in texts) and any(not rule.unless.search(t) for t in hit)


def _outside(path: str, base: str) -> bool:
    """Whether a path (relative ones taken from the call's working folder, links resolved) is not inside that folder; true when
    either is empty or they cannot be compared, so an unreadable call is refused."""
    if not path or not base:
        return True
    try:
        root = os.path.normcase(os.path.realpath(base))
        target = os.path.normcase(os.path.realpath(os.path.join(base, path)))
        return os.path.commonpath([root, target]) != root
    except (ValueError, OSError):
        return True


LiveOn = Callable[[List[str]], Optional[str]]


def _live(rule: Rule, texts: Tuple[str, ...], live_on: Optional[LiveOn]) -> Optional[Rule]:
    """A live_branch rule's hit kept only while the dispatcher has a live job on a dispatch/ branch the push names, its message
    then naming that job; kept with a message naming the fault when the dispatcher's state cannot be read; any other rule as is."""
    if not rule.live_branch:
        return rule
    named = sorted({b for t in texts if rule.match.search(t) for b in dispatch_live.branches(t)})
    try:
        if live_on is None:
            raise dispatch_live.StateError("this call has no dispatcher to ask")
        if not named:
            raise dispatch_live.StateError("no dispatch/ branch name could be read from the push")
        job = live_on(named)
    except Exception as exc:  # trap: any fault reading the dispatcher's state refuses the push, never lets it through
        return rule._replace(message=f"{rule.message} (the dispatcher's job records cannot be read, so the push is refused: {exc})")
    return None if job is None else rule._replace(message=f"{rule.message} ({job})")


def hits(rules: List[Rule], data: dict, live_on: Optional[LiveOn] = None) -> List[Rule]:
    """The rules a call hits; a shell command is matched as written and as the shell reads its escapes, a hit in either
    counting, and one left open hits UNREAD (DEEP when nested too deep) when any rule reads its tool. Every rule is
    matched on the canonical line of each simple command too (shell_commands), so a keyword, assignment or wrapper before
    the command, or a command word in another case, path or alias (`GH`, `spps`), does not hide it; a git or gh command
    word the shell builds at run time hits BUILT. A shell command over a size limit hits that limit's rule alone, matched
    against no other. An after_web rule applies only once the job's web-use mark is there or cannot be read (web_mark)."""
    tool = data.get("tool_name", "")
    given = subject(tool, common.tool_input(data))
    job = bool(os.environ.get(JOB_ENV, "").strip())
    live = [r for r in rules if tool in r.tools and not (job and r.people_only)]
    if any(r.after_web for r in live) and not web_mark.used():
        live = [r for r in live if not r.after_web]
    shell = tool in SHELL_TOOLS and bool(live)
    if shell and len(given) > MAX_COMMAND:
        return [LONG]
    reading = shell_text.read(given, tool == "PowerShell") if tool in SHELL_TOOLS else shell_text.Reading((given,), True)
    over = _over(reading.texts) if shell else None
    if over is not None:
        return [DEEP if reading.deep else over]
    here = common.text(data.get("cwd")).replace("\\", "/")
    powershell = tool == "PowerShell"
    lines = shell_commands.lines(reading.texts, powershell) if shell else ()
    texts = reading.texts + lines
    found = [r for r in live if _hit(r, reading.texts, given, lines) and (r.cwd is None or r.cwd.search(here))
             and (not r.outside_cwd or _outside(given, here))]
    found = [r for r in (_live(f, texts, live_on) for f in found) if r is not None]
    if shell and _built(reading.texts, powershell):
        found.append(BUILT)
    if live and not reading.closed:
        found.append(DEEP if reading.deep else UNREAD)
    found = [r for r in found if not (r.unless_pr_text and pr_text_ok.passes(given, common.text(data.get("cwd"))))]
    found = [r for r in found if not (r.unless_clean and paths_clean(given, common.text(data.get("cwd")), tool == "PowerShell"))]
    if not (shell and found):
        return found
    from plugin.hooks import deny_narrow
    return [r for r in found if not deny_narrow.clears(r.id, given, lines, powershell, common.text(data.get("cwd")))]


def answer(found: List[Rule], note: str = "", data: Optional[dict] = None) -> int:
    """Refuses at once with every hit rule's message (a rule marked ask in an older deny file refuses the same way); a
    note (the rules come from the last config that loaded) is said with every answer. Under a dispatcher job the refusal
    ends with the hit rules' ids, `(rule <id>, <id>)`, which the job's record keeps (tasks/dispatch_job.py), and a rule with
    a working form (plugin/hooks/job_hints.py) adds it, the call rewritten with the job's own scratch folder filled in."""
    tail = f" [{note}]" if note else ""
    if found:
        from plugin.hooks import job_hints
        ids = f" (rule {', '.join(dict.fromkeys(r.id for r in found))})" if os.environ.get(JOB_ENV, "").strip() else ""
        told = [h for h in dict.fromkeys(job_hints.hint(r.id, data or {}) for r in found) if h]
        print("denied: " + "; ".join([r.message for r in found] + told) + ids + tail, file=sys.stderr)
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
    ProjectError, naming projects.json as the fault, when neither is known. In a runtime snapshot the live file is read
    first and raises ProjectError when it is missing, unreadable or misshapen, so a deleted live file never falls back to
    the deny file its copy names (tasks/profile_pin.py)."""
    name = common.projects_file(ns).name
    try:
        live = profile_pin.live_deny_name(common.projects_file(ns), ns.project, "coordination")
    except profile_pin.LiveFileError as exc:
        raise ProjectError(str(exc)) from None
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
        return answer(hits(rules + job_rules(ns), data, lambda named: dispatch_live.live_on(ns, named)), note, data)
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
    if data.get("tool_name") in web_mark.WEB_TOOLS:
        return web_mark.mark(data)
    if data.get("tool_name") not in SHELL_TOOLS + EDIT_TOOLS + READ_TOOLS:
        return 0
    try:
        return _decide(ns, data)
    except Exception as exc:  # trap: a hook that crashes exits 1 and the call runs unread, so an unexpected error refuses it
        print(f"denied: the deny hook failed ({type(exc).__name__}: {exc}), so nothing runs until it is fixed", file=sys.stderr)
        return 2
