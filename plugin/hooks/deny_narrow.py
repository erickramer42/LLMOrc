"""What a rule's pattern matches but a call does not do: the calls a rule refuses by its words alone and that a reading of the whole call clears (a command that is only reads, a sed -i on a file git does not track), by rule id, so a deny file of any age gets them (standard library only; the deny hook loads it)."""

import os
import re
import shlex
import subprocess
from pathlib import Path
from typing import Callable, Dict, List, Tuple

from plugin.hooks import job_hints, shell_commands, shell_text

READS = frozenset("ls cat head tail wc grep egrep fgrep cut tr echo printf true cd test [ stat file".split())
GIT_READS = frozenset("log show diff status rev-parse ls-files cat-file rev-list ls-tree show-ref for-each-ref describe blame".split())
GIT_MENTIONS = GIT_READS | frozenset("commit add push fetch".split())
RUNS_PROGRAMS = ("--output", "--ext-diff", "--textconv", "--open-files-in-pager", "--upload-pack", "--receive-pack", "--exec")
PARENT = re.compile(r"""(?:^|[\\/\s'"=])\.\.(?=[\\/\s'";&|)]|$)""")
ABSOLUTE = re.compile(r"""^["']?(?:[\\/]|[A-Za-z]:)""")
NO_REPOSITORY = 128
QUIET = re.compile(r"\d?>&\d|\d?>>?\s*/dev/null|&>\s*/dev/null")
UNSAFE = re.compile(r"\$\(|`|<\(|<<|>")
GIT_SECONDS = 2
MAIN_CHECKOUT = re.compile(r"(?i)[\\/]codeprojects[\\/]llmorchestrator(?![\w-])((?:[\\/]+[^\s;&|'\"]*)?)")
RECORDS = re.compile(r"[\\/]+mcp_records(?:[\\/]|$)")
SED_SCRIPT = re.compile(r"""(?s)(?:s(?P<d>[/|#,:@])(?:(?!(?P=d))[^\\]|\\.)*(?P=d)(?:(?!(?P=d))[^\\]|\\.)*(?P=d)[gIip0-9]*"""
                        r"""|(?:\d+(?:,\d+)?|/(?:[^/\\]|\\.)*/)d)""")
ASSIGNMENT = re.compile(r"(?:^|[;&|(]\s*)([A-Za-z_]\w*)=([^\s;&|$`\"'()<>*?\[\]{}~]+)(?=\s|;|&|\||$)")
MOVE = re.compile(r"(?<![\w./-])(?:cd|pushd|popd|set-location|sl|chdir|push-location|pop-location)(?![\w./-])", re.I)
UNRESOLVED = re.compile(r"[$`*?\[\]{}~()]")


def runs_program(words: List[str]) -> bool:
    """Whether a git call's option names one that runs a program or writes a file (--output, --ext-diff, --textconv,
    --open-files-in-pager, --upload-pack, --receive-pack, --exec, any abbreviation of them, or -O), or sets a config value for
    the call (-c, --config-env, --exec-path)."""
    for word in words[1:]:
        name = word.split("=", 1)[0]
        if name in ("-c", "--config-env", "--exec-path") or name.startswith("-O"):
            return True
        if name.startswith("--") and len(name) > 2 and any(long.startswith(name) for long in RUNS_PROGRAMS):
            return True
    return False


SED_WORD = re.compile(r"(?<![\w.-])sed(?![\w.-])")
SED_CALL = re.compile(r"""(?<![\w.-])sed((?:\s+-[Enrs]+|\s+--(?:regexp-extended|quiet|silent))*)\s+('[^'\n]*'|"[^"\n$`]*")""")


def _plain_seds(command: str, lines: Tuple[str, ...]) -> bool:
    """Whether every sed of the call only prints: options -E, -n, -r or -s alone, and a quoted script that is one plain
    substitution or deletion (no e or w), read from the call as written (a line holds its quoted text blanked); the call
    names sed as often as its lines run it."""
    ran = sum(1 for line in lines if line.split()[0] == "sed")
    calls = list(SED_CALL.finditer(command))
    return len(calls) == ran == len(SED_WORD.findall(command)) and all(SED_SCRIPT.fullmatch(c.group(2)[1:-1]) for c in calls)


def _plain_sort(line: str) -> bool:
    return not any(w in ("-o", "--output") or w.startswith(("-o", "--output=")) for w in line.split()[1:])


def _plain_uniq(line: str) -> bool:
    return len([w for w in line.split()[1:] if not w.startswith("-")]) <= 1


FILTERS: Dict[str, Callable[[str], bool]] = {"sed": lambda line: True, "sort": _plain_sort, "uniq": _plain_uniq}


def inert(command: str, lines: Tuple[str, ...], git_ok: frozenset, powershell: bool = False) -> bool:
    """Whether every command of the call only reads: each canonical line's command is one of READS (a cd included, which a
    call of reads gives no way to use), a sort that writes no file, a uniq with no output operand, a sed that only prints
    (_plain_seds) or a git command whose subcommand is in git_ok with no option that runs a program and no variable set in
    the call (GIT_PAGER, GIT_EXTERNAL_DIFF and the like name a program git runs), and the call writes no file (a redirect to
    /dev/null or a descriptor passes), substitutes no command and holds no heredoc."""
    if UNSAFE.search(QUIET.sub(" ", command)) or not lines:
        return False
    if any(line.split()[0] == "git" for line in lines) and shell_commands.assigned(shell_text.live(command, powershell), powershell):
        return False
    for line in lines:
        words = line.split()
        if words[0] in READS or (words[0] in FILTERS and FILTERS[words[0]](line)):
            continue
        found = shell_commands.slots(line) if words[0] == "git" else None
        if found is None or found.subcommand not in git_ok or runs_program(words):
            return False
    return _plain_seds(command, lines) if any(line.split()[0] == "sed" for line in lines) else True


def mention(command: str, lines: Tuple[str, ...], powershell: bool, cwd: str = "") -> bool:
    """A pull request command's name only inside a call that runs nothing but reads, searches and git (a grep, a cat, a commit
    message, a push), so no part of the call can run it."""
    return inert(command, lines, GIT_MENTIONS, powershell)


def _one_place(lines: Tuple[str, ...]) -> bool:
    """Whether a call that runs git names one place for it: at most one cd, to an absolute path; no --git-dir or --work-tree;
    at most one -C, and none beside a cd."""
    moves = [line.split() for line in lines if line.split()[0] == "cd"]
    if len(moves) > 1 or any(len(words) < 2 or not ABSOLUTE.match(words[1]) for words in moves):
        return False
    given = 0
    for line in lines:
        words = line.split()
        if words[0] != "git":
            continue
        i = 1
        while i < len(words) and words[i].startswith("-"):
            name = words[i].split("=", 1)[0]
            if name in ("--git-dir", "--work-tree"):
                return False
            given += name == "-C"
            i += 2 if words[i] in shell_text.GIT_VALUE_GLOBALS else 1
    return given <= 1 and not (given and moves)


def main_checkout(command: str, lines: Tuple[str, ...], powershell: bool, cwd: str = "") -> bool:
    """A read of the main checkout: a call of reads only, which may cd into it (a cd that carries nothing past the call), or,
    when it runs git, a git read (GIT_READS) whose every path into the main checkout goes through its mcp_records folder (the
    records and the runtime snapshot), with no `..` in the call and the git lines naming one place (_one_place), so no
    second cd, relative cd or -C walks out of the folder."""
    if not inert(command, lines, GIT_READS, powershell):
        return False
    if any(line.split()[0] == "git" for line in lines):
        return (not PARENT.search(command) and _one_place(lines)
                and all(RECORDS.match(found.group(1) or "") for found in MAIN_CHECKOUT.finditer(command)))
    return True


def _tracked(path: Path, scratch: bool = False) -> bool:
    """Whether git tracks the file; true when git cannot say. A file in the job's scratch folder is outside any repository
    (exit 128), and that is no reason to say tracked."""
    try:
        done = subprocess.run(["git", "--no-optional-locks", "-C", str(path.parent), "ls-files", "--error-unmatch", "--", path.name],
                              capture_output=True, text=True, timeout=GIT_SECONDS)
    except (OSError, subprocess.SubprocessError):
        return True
    return done.returncode != 1 and not (scratch and done.returncode == NO_REPOSITORY)


def _in_scratch(path: Path, cwd: str) -> bool:
    """Whether path is under the scratch folder of the worktree cwd is in (job_hints.scratch_folder)."""
    folder = job_hints.scratch_folder(cwd)
    if folder.startswith("<"):
        return False
    base = os.path.normcase(os.path.realpath(folder))
    return os.path.normcase(os.path.realpath(path)).startswith(base + os.sep)


def _sed_targets(words: List[str]) -> Tuple[bool, List[str]]:
    """(whether the sed edits in place, its file operands) of one sed line; an in-place edit with a script the plain forms
    (s///flags, N d, N,M d, /re/ d) do not cover is given no operands."""
    place, script, operands, i = False, False, [], 1
    while i < len(words):
        word = words[i]
        if word in ("-e", "-f", "--expression", "--file"):
            script, i = True, i + 2
        elif word.startswith(("--expression=", "--file=")):
            script, i = True, i + 1
        elif word.startswith("--"):
            place, i = place or word.startswith("--in-place"), i + 1
        elif word.startswith("-") and word != "-":
            place, i = place or "i" in word, i + 1
        else:
            operands.append(word)
            i += 1
    if not place:
        return False, []
    if script or not operands or not SED_SCRIPT.fullmatch(operands[0]):
        return True, []
    return True, operands[1:]


def sed_in_place(command: str, lines: Tuple[str, ...], powershell: bool, cwd: str = "") -> bool:  # noqa: C901
    """A sed -i whose every target is /dev/null or a file that exists and git does not track (a scratch file, the pull request
    body file), its path resolved first: a variable the same call set to a plain value is read, any other expansion, a glob and
    a relative path after a cd are not, and the script must be one plain substitution or deletion."""
    if powershell or "<<" in command:
        return False
    names = dict(ASSIGNMENT.findall(command))
    seen = False
    for line in lines:
        try:
            words = shlex.split(line, posix=True)
        except ValueError:
            return False
        if not words or words[0] != "sed":
            continue
        place, targets = _sed_targets(words)
        if not place:
            continue
        seen = True
        if not targets:
            return False
        for target in targets:
            target = re.sub(r"\$(?:\{(\w+)\}|(\w+))", lambda m: names.get(m.group(1) or m.group(2), m.group(0)), target)
            if target == "/dev/null":
                continue
            if UNRESOLVED.search(target):
                return False
            path = Path(target)
            if not path.is_absolute():
                if MOVE.search(command) or not cwd:
                    return False
                path = Path(cwd) / path
            if not path.is_file() or _tracked(path, _in_scratch(path, cwd)):
                return False
    return seen


NARROWERS: Dict[str, Callable] = {
    "pr-body-inline": mention, "job-pr-text-gate": mention, "job-no-main-checkout-git": main_checkout,
    "sed-in-place": sed_in_place,
}


def clears(rule_id: str, command: str, lines: Tuple[str, ...], powershell: bool, cwd: str) -> bool:
    """Whether the call's reading clears this rule's hit; false for a rule with no reading and for any fault, so a hit stands."""
    narrow = NARROWERS.get(rule_id)
    if narrow is None:
        return False
    try:
        return bool(narrow(command, lines, powershell, cwd))
    except Exception:  # trap: a fault in a narrower leaves the refusal in force
        return False
