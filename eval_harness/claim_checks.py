"""The Fortieth Measurement's F2 and F3 checks of a finding's claim against the files its read was given, and a job's claim that its tests passed against its test runs; pure, no board, git or model."""

import re
from typing import Dict, List, Optional, Sequence, Set, Tuple

from llmorch import index_symbols
from llmorch.diff_reader import IDENT, code_like, read_diff

QUOTED = re.compile(r"`([^`\n]+)`|\"([^\"\n]+)\"|“([^”\n]+)”")
ELLIPSIS = re.compile(r"\.\.\.|…")
MIN_QUOTED = 8


def _squash(text: str) -> str:
    return " ".join(text.split())


def quoted_spans(claim: str) -> List[str]:
    """The text a claim quotes in backticks or double quotation marks, split
    at ellipses, each span with at least MIN_QUOTED characters that are not
    spaces."""
    out = []
    for match in QUOTED.finditer(claim):
        for part in ELLIPSIS.split(next(g for g in match.groups() if g is not None)):
            part = _squash(part)
            if len(part.replace(" ", "")) >= MIN_QUOTED:
                out.append(part)
    return out


def removed_runs(diff: str) -> List[str]:
    """Each run of the diff's consecutive removed lines, joined, whitespace collapsed."""
    runs: List[List[str]] = [[]]
    for tag, text in read_diff(diff):
        if tag == "-":
            runs[-1].append(text)
        elif runs[-1]:
            runs.append([])
    return [_squash(" ".join(r)) for r in runs if r]


def unfound_quotes(claim: str, given: Dict[str, str], diff: str) -> List[str]:
    """F3: the spans a claim quotes that are in no given file at the head
    and in no run of the diff's removed lines, whitespace collapsed."""
    texts = [_squash(t) for t in given.values()] + removed_runs(diff)
    return [s for s in quoted_spans(claim) if not any(s in t for t in texts)]


def claim_names(claim: str) -> Set[str]:
    """The identifiers a claim names: code-like ones anywhere, and every
    one inside backticks."""
    names = {n for n in IDENT.findall(claim) if code_like(n)}
    for match in QUOTED.finditer(claim):
        if match.group(1) is not None:
            names |= set(IDENT.findall(match.group(1)))
    return names


def defines(path: str, text: str, name: str) -> bool:
    """Whether the file defines the name, as the index's symbol pass reads it."""
    if index_symbols.language_of(path) is None:
        return False
    found = index_symbols.sites(text, path, name) or []
    return any(site.kind != "use" for site in found)


def unread_names(claim: str, given: Dict[str, str], elsewhere: Dict[str, str]) -> Set[str]:
    """F2: the names a claim uses that a file outside the read defines
    (elsewhere: the head's other files that name it) and no given file does."""
    return {n for n in claim_names(claim)
            if not any(defines(p, t, n) for p, t in given.items())
            and any(defines(p, t, n) for p, t in elsewhere.items() if p not in given)}


BACKED, CONTRADICTED, UNBACKED, UNKNOWN = "backed", "contradicted", "unbacked", "unknown"
SENTENCE = re.compile(r"(?<=[.!?])\s+|\n+")
TEST_NOUN = re.compile(r"(?<!-)\b(?:tests?|subtests?|suites?|unittest|pytest|test_[\w*.]+)\b(?!-)", re.I)
PASS_WORD = re.compile(r"(?<![-\w])(?:[Pp]ass(?:es|ed|ing)?|PASS(?:ED)?|OK)\b(?!-)")
VERB_BEFORE = re.compile(r"(?:\b(?:tests?|suites?|files?|modules?|ones|cases|all|both|they|these|those|\d+)|`|\))\s*$", re.I)
NOUN_PASS = re.compile(r"\b(?:a|the|kept|its|one|each)\s*$", re.I)
QUALIFIED = re.compile(r"\bexcept\b|\bpass(?:es|ed)?\s+but\b|\b(?:also|still)\s+fail|\bfail(?:s|ed|ing)?\s+on\s+(?:origin/)?(?:dev|main)\b", re.I)
NEAR = 40
HEDGED = re.compile(r"\b(?:should|would|will|may|might|could|must|to)\s+(?:\w+\s+)?pass"
                    r"|\b(?:if|once|until|unless|when)\b[^.;:]{0,50}\bpass|\bafter\b[^.;:]{0,50}\bpass(?:es)?\b", re.I)
HANDOVER = re.compile(r"^\W*(?:RESUME|left|done(?: when)?|open):", re.I)
NOT_RUN = re.compile(r"\b(?:not|never|nothing|no|didn't|did not|without)\b[^.;:]{0,40}\b(?:run|ran|pass\w*)\b", re.I)
TEST_RUN = re.compile(r"\s-m\s+(?:unittest|pytest)\b|(?:^|[\s/\\\"'])(?:pytest|ctest)(?:\.exe)?(?=[\s\"';&|]|$)|\btest_run\.py\b")
SUMMARY = re.compile(r"^(?:OK|FAILED)\b|\b\d+ (?:\w+ )?(?:passed|failed|errors?)\b.* in [\d.]+s\b|^\d+ modules, \d+ failed\b"
                     r"|, (?:OK|FAILED)\b|\b\d+% tests passed\b")
FAILING = re.compile(r"^FAILED\b|\b[1-9]\d* (?:\w+ )?(?:failed|errors?)\b|, FAILED\b")
NO_RUN = re.compile(r"denied|not allowed|permission|timed out|blocked", re.I)
EDITS = {"Edit": "file_path", "Write": "file_path", "MultiEdit": "file_path", "NotebookEdit": "notebook_path"}
BACKGROUND = re.compile(r"(?<![&|])&\s*$|\bnohup\b|\bStart-Process\b")
SCRATCH = re.compile(r"(?:^|[/\\\s\"'])\.scratch[/\\]")
AWAY = re.compile(r"\bmktemp\b|\bworktree\s+add\b|\bgit\b[^;&|\n]*\barchive\b")
PLACE = re.compile(r"(?:\b(?:cd|pushd)\s+|--cwd[\s=]+|\s-[st]\s+)[\"']?([^\s\"';&|)]+)|([^\s\"';&|=]+)[/\\]scripts[/\\]test_run\.py\b")
SET_VAR = re.compile(r"\b([A-Za-z_]\w*)=[\"']?([^\s\"';&|]+)")
STASH = re.compile(r"\bgit(?:\s+-[Cc]\s+(?:\"[^\"]*\"|'[^']*'|\S+)|\s+--?[\w-]+(?:=\S+)?)*\s+stash\b(?:\s+([a-z]+)\b)?")
REDIRECT = re.compile(r"\d*>>?\s*[\"']?[^\s\"';&|]+")
STASH_BACK = ("apply", "pop", "branch")
STASH_NEUTRAL = ("list", "show", "drop", "clear", "create", "store")
SEGMENT_END = re.compile(r"&&|\|\||;|\n")
PIPE = re.compile(r"(?<!\|)\|(?!\|)")


def _passes(sentence: str) -> List[Tuple[int, int]]:
    """The spans of the sentence's pass words that say something passed: a bare `pass` only as a verb, after a test
    word, `all`, a closing backtick or parenthesis (`tests pass`, `` `x.py` pass ``), never as a noun (`a pass`,
    `runner, pass, stop`)."""
    out = []
    for m in PASS_WORD.finditer(sentence):
        before = sentence[:m.start()]
        if NOUN_PASS.search(before) or (m.group().lower() == "pass" and not VERB_BEFORE.search(before)):
            continue
        out.append(m.span())
    return out


def _near(sentence: str) -> bool:
    """Whether a pass word (_passes) is within NEAR characters of a test word."""
    tests = [m.span() for m in TEST_NOUN.finditer(sentence)]
    return any(max(a - y, x - b) <= NEAR for x, y in tests for a, b in _passes(sentence))


def test_claims(text: str) -> List[str]:
    """The sentences of a job's text that say tests ran and passed: a pass word near a test word, neither hedged
    (`should pass`, `if it passes`), qualified by a failure (`all pass except`, `also fails`), said of a run that did
    not happen (`not run`) nor part of a handover note (`RESUME:`, `left:`)."""
    return [s.strip() for s in SENTENCE.split(text or "") if _near(s) and not HEDGED.search(s)
            and not QUALIFIED.search(s) and not NOT_RUN.search(s) and not HANDOVER.search(s)]


def run_verdict(text: Optional[str], error: bool, interrupted: bool = False) -> Optional[bool]:
    """Whether a test command's result says its tests passed, read from its last summary line (unittest's OK or
    FAILED, a pytest or test_run.py count, ctest's percent): passed unless that line counts a failure or an error;
    with no summary line an error exit fails it; None when it has no result, was stopped, refused or timed out, or
    has neither, so it ran no test this can read (a `--help`). A count a test prints mid-run is not a summary."""
    if text is None or interrupted:
        return None
    for line in reversed(text.splitlines()):
        if SUMMARY.search(line.strip()):
            return not FAILING.search(line.strip())
    return None if not error or NO_RUN.search(text) else False


def _norm(path: str) -> str:
    return path.replace("\\", "/").rstrip("/").lower()


def _inside(path: str, tree: Optional[str]) -> bool:
    """Whether a path is in the job's tree: relative, or under it; every path is when the tree is not known."""
    if not tree or not re.match(r"^(?:[A-Za-z]:)?[/\\]", path):
        return True
    return (_norm(path) + "/").startswith(_norm(tree) + "/")


def _elsewhere(command: str, tree: Optional[str]) -> bool:
    """Whether a command runs in another tree than the job's: a scratch folder, a new worktree, a temporary folder or
    an archive, or a cd, --cwd, discover -s or -t or a test_run.py outside the tree, its shell variables read; only the
    command up to the end of its last test run counts, so a commit after it whose message file is in scratch does not,
    nor does a file in scratch the run's output is redirected or piped to. A scratch path counts only in the run's own
    part of the command (after the `&&`, `;` or newline before it, so a `mkdir .scratch/x` before it does not) or as
    the place it moves to; a new worktree, a temporary folder or an archive anywhere before it."""
    own = command
    runs = list(TEST_RUN.finditer(command))
    if runs:
        last = runs[-1]
        end = SEGMENT_END.search(command, last.end())
        stop = end.start() if end else len(command)
        starts = [m.end() for m in SEGMENT_END.finditer(command, 0, last.start())]
        pipe = PIPE.search(command, last.end(), stop)
        own = command[starts[-1] if starts else 0:pipe.start() if pipe else stop]
        command = command[:stop]
    command, own = REDIRECT.sub(" ", command), REDIRECT.sub(" ", own)
    for name, value in SET_VAR.findall(command):
        command, own = (re.sub(r"\$\{?" + name + r"\b\}?", value.replace("\\", "\\\\"), c) for c in (command, own))
    places = [a or b for a, b in PLACE.findall(command)]
    return bool(SCRATCH.search(own) or AWAY.search(command)) or any(SCRATCH.search(p + "/") or not _inside(p, tree)
                                                                    for p in places)


def _aside(command: str, before: bool) -> Tuple[bool, bool]:
    """(whether the command's own run is with the work set aside, whether it is set aside after it): a `git stash`
    or `git stash push|save` sets the work aside, `git stash apply|pop|branch` brings it back and a `list`, `show`,
    `drop` or other look at the stash changes nothing."""
    during, after = before, before
    for found in STASH.finditer(command):
        if found.group(1) in STASH_NEUTRAL:
            continue
        after = found.group(1) not in STASH_BACK
        during = during or after
    return during, after


def test_outcome(calls: Sequence, tree: Optional[str] = None, cut: bool = False) -> Tuple[str, str]:
    """(outcome, command) of a job's test runs from its tool calls in order (client_adapter.ToolCall): backed when the
    last test command with a verdict (run_verdict) after the last edit to a code file in the tree passed, contradicted
    when it failed, unbacked when no such run came after that edit; the command is that run's, else the last run's
    before the edit. A run in the background, in another tree or with the work stashed is no run of the job's code.
    Calls whose start was `cut` (a log trimmed to its tail) still settle backed, and unbacked after a kept code edit;
    a kept failed run is unknown, never contradicted, and so is a log with neither a kept run nor a kept edit, as the
    run may be in the cut part."""
    last_edit, runs, aside = -1, [], False
    for at, call in enumerate(calls):
        if call.name in EDITS:
            path = str(call.input.get(EDITS[call.name]) or "")
            if call.text is not None and not call.error and index_symbols.language_of(_norm(path)) and _inside(path, tree):
                last_edit = at
            continue
        if call.name != "Bash":
            continue
        command = str(call.input.get("command") or "")
        during, aside = _aside(command, aside)
        if not TEST_RUN.search(command) or during or call.input.get("run_in_background") or BACKGROUND.search(command) \
                or _elsewhere(command, tree):
            continue
        verdict = run_verdict(call.text, call.error, call.interrupted)
        if verdict is not None:
            runs.append((at, verdict, " ".join(command.split())))
    after = [r for r in runs if r[0] > last_edit]
    if not after:
        return UNKNOWN if cut and last_edit < 0 else UNBACKED, runs[-1][2] if runs else ""
    return (BACKED if after[-1][1] else UNKNOWN if cut else CONTRADICTED), after[-1][2]
