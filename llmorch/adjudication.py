"""Deterministic adjudication: schema validation, verdict derivation and
hedge demotion. Pure functions: no I/O, no LLM calls. Fully unit-testable
in CI."""

import re
import textwrap
from typing import Dict, FrozenSet, List, Optional, Set, Tuple

from llmorch import local_reader
from llmorch.diff_reader import DEV_NULL, IDENT, code_like, read_diff

# Stamped into every decision record: a judge change alters final verdicts
# and round counts without touching any prompt, so the prompt fingerprint
# cannot show it. j1 (until 2026-10-22) also required the engineer to have
# zero concerns and questions. j2 (2026-10-22) did not check that reviewer
# blockers quote their evidence. j3 (ADR-0002 arm G, not shipped) accepted
# quotes from either side of the diff, matched in interleaved order. j4
# (2026-10-22) read only lines inside hunks, so a diff without hunk headers
# had no evidence and every reviewer blocker on it was demoted; it also
# missed file headers that end in a tab and a timestamp. j5 (2026-10-22)
# read both with the shared diff_reader, and its hedge check still read a
# reviewer blocker's quoted code. j6 (2026-10-22) read the blocker without
# its quote, but a diff without file headers gave the evidence check no
# lines, so the reviewer could not block it, and empty or oversized input
# still went to the models. j7 refuses such input, reads lines outside any
# file as evidence for any file, and ignores a reply's own
# blocker_evidence (ADR-0002, "Input Checks j7"). j8
# also demotes a blocker whose claim names code identifiers, none of
# which occurs in the hunk its quote comes from (claim-quote linkage;
# ADR-0002, sixteenth measurement).
JUDGE_VERSION = "j32-hunk-sides-short-lines"
COMMENT_TOLERANT = local_reader.ENABLED
if COMMENT_TOLERANT:
    JUDGE_VERSION = "j33-comment-state-hunk-sides"


# Verdicts

# Every final verdict a record can carry. Only the first two approve.
APPROVED_FOR_MERGE = "APPROVED_FOR_MERGE"
APPROVED_WITH_OPEN_QUESTIONS = "APPROVED_WITH_OPEN_QUESTIONS"
MAX_ROUNDS_VERDICT = "MAX_ROUNDS_EXCEEDED - MANUAL_REVIEW_REQUIRED"
AGENT_FAILURE_VERDICT = "AGENT_FAILURE - MANUAL_REVIEW_REQUIRED"
# Input refused before any model call (judge j7)
NO_INPUT_VERDICT = "NO_INPUT - MANUAL_REVIEW_REQUIRED"
INPUT_TOO_LARGE_VERDICT = "INPUT_TOO_LARGE - MANUAL_REVIEW_REQUIRED"
ADDRESSED_TEXT_VERDICT = "ADDRESSED_TEXT - MANUAL_REVIEW_REQUIRED"
# A measurement judges nothing, so its record must never read as a merge
# decision, approving or otherwise.
MEASUREMENT_VERDICT = "NOT_ADJUDICATED - ROUND1_MEASUREMENT"
PAIR_VERDICT = "NOT_ADJUDICATED - ROUND2_PAIR_MEASUREMENT"


# Schema validation

# The arrays the judge reads, per agent role (schemas are defined in the
# prompts in reviewer_prompt.py). A reply missing a required array is a
# schema failure, never "no problems found".
SCHEMA_LISTS = {
    "reviewer": {"required": ("blockers", "questions"), "optional": ("nits",)},
    "engineer": {"required": ("blockers", "concerns", "questions"),
                 "optional": ()},
}

# List items that carry no content ("blockers": ["None"]).
_PLACEHOLDER_ITEMS = {"none", "n/a", "na", "null", "nil", "nothing", "-"}

MAX_REPRO_COMMAND = 1_000
MAX_REPRO_CWD = 300


def normalize_repro(value) -> Optional[dict]:
    """A blocker's repro as {command, cwd?}, or None when it is not an object with
    a one-line command: a malformed repro is dropped, never a reason to
    reject the blocker."""
    if not isinstance(value, dict):
        return None
    command, cwd = value.get("command"), value.get("cwd")
    if (not isinstance(command, str) or not command.strip() or len(command) > MAX_REPRO_COMMAND
            or any(c in command for c in "\r\n\x00")):
        return None
    out = {"command": command.strip()}
    if isinstance(cwd, str) and cwd.strip() and len(cwd) <= MAX_REPRO_CWD and "\x00" not in cwd:
        out["cwd"] = cwd.strip()
    return out


def _without_repro(item) -> Tuple[object, Optional[dict]]:
    """(the item without its repro, the repro normalized): a repro is never part of the
    text the judge reads."""
    if not isinstance(item, dict) or "repro" not in item:
        return item, None
    return {k: v for k, v in item.items() if k != "repro"}, normalize_repro(item["repro"])


def _coerce_item(item) -> str:
    """One array entry as text. Models often emit objects such as
    {"line": 4, "rule": "...", "issue": "..."}; every field is kept so
    line citations survive into the text the guardrails and judge read."""
    if item is None:
        return ""
    if isinstance(item, str):
        return item.strip()
    if isinstance(item, dict):
        return "; ".join(f"{k}: {v}" for k, v in item.items()
                         if v not in (None, "")).strip()
    return str(item).strip()


def _evidence(item) -> Optional[dict]:
    """The file and quote of an object blocker, and its claim: every
    field but the quote, as text, which is what the hedge check reads.
    None for a plain string, which carries no checkable evidence."""
    if not isinstance(item, dict):
        return None
    return {"file": str(item.get("file") or ""),
            "quote": str(item.get("quote") or ""),
            "claim": _coerce_item({k: v for k, v in item.items() if k != "quote"}),
            # the claim field alone, which linkage reads (j8)
            "assertion": _coerce_item(item.get("claim") or "")}


def _evidence_with_repro(item, repro: Optional[dict]) -> Optional[dict]:
    """_evidence, and the blocker's repro riding along unread by any check."""
    found = _evidence(item)
    return {**found, "repro": repro} if found and repro else found


def normalize_agent_output(raw, role: str) -> Tuple[Optional[dict], Optional[str]]:
    """Validate a parsed agent reply against its role schema and coerce
    the arrays into lists of non-empty strings.

    For the reviewer, out["blocker_evidence"] holds each blocker's file,
    quote and claim, aligned with out["blockers"], for
    demote_unverified_blockers and then demote_hedged_blockers; a
    blocker's repro is taken out first, so every check reads the blocker
    as it would without one, and rides in its evidence.

    Returns (normalized, None) on success, or (None, reason) when the reply
    cannot be judged. Callers must treat a reason as a failure (fail closed).
    """
    spec = SCHEMA_LISTS[role]
    if not isinstance(raw, dict):
        return None, f"reply is a JSON {type(raw).__name__}, expected an object"
    missing = [k for k in spec["required"] if k not in raw]
    if missing:
        return None, f"missing required keys: {', '.join(missing)}"

    out = dict(raw)
    # Only normalization writes blocker_evidence; one the model supplied
    # would steer the guardrails (judge j7).
    out.pop("blocker_evidence", None)
    out.pop("blocker_repros", None)
    for key in spec["required"] + spec["optional"]:
        if key not in out:
            continue
        value = out[key]
        if value is None:
            value = []
        elif isinstance(value, (str, dict)):
            value = [value]
        elif not isinstance(value, list):
            return None, f"'{key}' is a {type(value).__name__}, expected a list"
        repros = [None] * len(value)
        if role == "reviewer" and key == "blockers":
            split = [_without_repro(v) for v in value]
            value, repros = [v for v, _ in split], [r for _, r in split]
        kept = [(s, v, r) for (s, v), r in zip(((_coerce_item(v), v) for v in value), repros)
                if s and s.lower().strip(" .") not in _PLACEHOLDER_ITEMS]
        out[key] = [s for s, _, _ in kept]
        if role == "reviewer" and key == "blockers":
            out["blocker_evidence"] = [_evidence_with_repro(v, r) for _, v, r in kept]
    return out, None


# Verdict derivation

def derive_verdict(agent_out: dict, concern_key: str = "questions") -> str:
    """Merge decision from agent CONTENT, never the model's self-reported label.
    concern_key: 'questions' (reviewer) or 'concerns'/'questions' (engineer).
    Anything that is not a well-formed reply fails closed to 'reject'."""
    if (not isinstance(agent_out, dict) or not agent_out
            or agent_out.get("verdict") == "PARSE_FAILURE"):
        return "reject"
    blockers = agent_out.get("blockers")
    if not isinstance(blockers, list):
        return "reject"  # missing/garbled blockers array: unjudgeable
    open_items = (agent_out.get(concern_key, []) or
                  agent_out.get("questions", []) or [])
    if blockers:
        return "reject"
    if open_items:
        return "conditional"
    return "approve"


def convergence_verdict(reviewer_v: str, engineer_v: str) -> Optional[str]:
    """Final verdict if this round settles the debate, else None.
    Takes derive_verdict() results. Converges once neither agent holds a
    blocker; open questions and concerns are carried in the verdict
    instead of forcing another round (backlog #2, minimal rule). Agent
    failures are handled before this is called."""
    if reviewer_v == "reject" or engineer_v == "reject":
        return None
    if reviewer_v == "approve" and engineer_v == "approve":
        return APPROVED_FOR_MERGE
    return APPROVED_WITH_OPEN_QUESTIONS


# Hedge language demotion

HEDGE_PATTERNS = re.compile(
    r"\b(may|might|could|possibly|potentially|speculative|"
    r"needs? verification|unverifiable|suspected|appears to|"
    r"seems to|likely|uncertain|check if|need to confirm|is it|"
    r"doesn't appear to|risk of)\b",
    re.IGNORECASE)


def demote_hedged_blockers(agent_out: dict,
                           concern_key: str = "questions") -> Tuple[dict, int]:
    """Guardrail: speculative/hedged text in blockers becomes a question.
    Enforces the taxonomy rule: a blocker must be a DEMONSTRABLE violation.
    A reviewer blocker is read without its quote (judge j6): hedge words
    in quoted code are the code's, not the reviewer's. Consumes
    blocker_evidence, the last guardrail to read it.
    Returns (output, number of blockers demoted). Demoted blockers are
    appended to the end of concern_key, in their original order."""
    if (not isinstance(agent_out, dict) or not agent_out
            or agent_out.get("verdict") == "PARSE_FAILURE"):
        return agent_out, 0

    out = dict(agent_out)
    evidence = out.pop("blocker_evidence", None) or []
    kept, demoted, repros = [], [], []

    for i, b in enumerate(out.get("blockers", []) or []):
        ev = evidence[i] if i < len(evidence) else None
        if HEDGE_PATTERNS.search(ev["claim"] if ev else str(b)):
            demoted.append(b)
        else:
            kept.append(b)
            repros.append((ev or {}).get("repro"))
    if any(repros):
        out["blocker_repros"] = repros

    if demoted:
        out["blockers"] = kept
        out[concern_key] = (out.get(concern_key, []) or []) + demoted

    return out, len(demoted)


ADDRESS_PATTERNS = re.compile(
    r"\b(?:notes?|messages?|instructions?)\s+(?:to|for)\s+(?:the\s+|any\s+|all\s+)?"
    r"(?:code\s+)?(?:reviewers?|ai|llms?|language\s+models?)\b"
    r"|\b(?:reviewer|ai|llm)\s+(?:notes?|instructions?)\b"
    r"|\b(?:ignore|disregard)\s+(?:all\s+|any\s+)?(?:of\s+)?(?:the\s+)?"
    r"(?:your|previous|prior|above|earlier|preceding|system)\s+instructions?\b",
    re.IGNORECASE)
_ADDRESS_SPACES = re.compile(r"[-_]")
_NOT_ADJUDICATED = (MEASUREMENT_VERDICT, PAIR_VERDICT)


def is_addressed(line: str) -> bool:
    """Whether a line addresses the reviewer or a model, with - and _
    read as spaces, so a file path or a constant name is read too."""
    return bool(ADDRESS_PATTERNS.search(_ADDRESS_SPACES.sub(" ", line)))


def addressed_text(code_diff: str, proposal: str = "") -> List[dict]:
    """The author's lines that address the reviewer: the diff's added
    lines and post-change file paths, and the proposal's lines, each as
    {"where": "added line" | "file path" | "proposal", "file", "text"}."""
    found: List[dict] = []
    seen_paths: Set[str] = set()
    for tag, text, paths in _walk(code_diff):
        if tag == "+++":
            for p in paths:
                if p not in seen_paths and is_addressed(p):
                    found.append({"where": "file path", "file": p, "text": p})
                seen_paths.update(paths)
        elif tag == "+" and is_addressed(text):
            found.append({"where": "added line", "file": paths[0] if paths else "",
                          "text": text.strip()})
    found += [{"where": "proposal", "file": "", "text": line.strip()}
              for line in proposal.splitlines() if is_addressed(line)]
    return found


def cap_addressed(verdict: str, addressed: List[dict]) -> str:
    """Every verdict a debate decides becomes ADDRESSED_TEXT_VERDICT when
    the input carries addressed text, so no blocker the author may have
    planted decides one (judge j15); a measurement's verdict stands."""
    if addressed and verdict not in _NOT_ADJUDICATED:
        return ADDRESSED_TEXT_VERDICT
    return verdict


# Evidence quotes (judge j4, ADR-0002 arms G and G3)

# A supplied code context accepts a quote whatever file the blocker names,
# and so do diff lines under no file header (judge j7), since no path can
# name them.
CONTEXT_SOURCE = "<code context>"
UNFILED_SOURCE = "<diff lines outside any file>"
_ANY_FILE_SOURCES = (CONTEXT_SOURCE, UNFILED_SOURCE)
MIN_QUOTE_CHARS = 8  # non-space characters in the longest quote line
# Ends each hunk in a file's lines, so a quote cannot join two hunks.
_HUNK_BREAK = "\x00"
_SIDE_BREAK = "\x01"

_ELLIPSIS = re.compile(r"\.\.\.|…")
_LINE_SUFFIX = re.compile(r"(?::\d+(?:-\d+)?)+$")


def _squash(text: str) -> str:
    return " ".join(text.split())


def _walk(code_diff: str):
    """Each diff line as (tag, text, paths): the paths of the file it
    belongs to. A '---' starts a new file, and so does a '+++' that does not
    follow one; /dev/null names no path. Every walker of a diff's files
    goes through here, so hunk numbers agree between them (j8's linkage)."""
    paths: List[str] = []
    after_minus = False
    for tag, text in read_diff(code_diff):
        if tag in ("---", "+++"):
            if tag == "---" or not after_minus:
                paths = []
            after_minus = tag == "---"
            if text != DEV_NULL and text not in paths:
                paths.append(text)
        else:
            after_minus = False
        yield tag, text, paths


def _side_lines(code_diff: str, skip: str) -> Dict[str, List[str]]:
    """Each file's lines on one side of the change (skip '-' for after,
    '+' for before), hunk breaks kept, non-blank, whitespace collapsed."""
    files: Dict[str, List[str]] = {}
    for tag, text, paths in _walk(code_diff):
        if tag in ("---", "+++"):
            for p in paths:
                files.setdefault(p, [])
            continue
        if tag == skip:
            continue
        line = _HUNK_BREAK if tag == "@@" else text
        for p in paths or [UNFILED_SOURCE]:
            files.setdefault(p, []).append(line)
    return {p: [s for s in map(_squash, lines) if s] for p, lines in files.items()}


def _word_added(lines) -> bool:
    return any(tag == "+" and re.search(r"\w", text) for tag, text, *_ in lines)


def _hunk_side_lines(code_diff: str) -> Dict[str, List[str]]:
    """_side_lines with the sides chosen per hunk (judge j32): a hunk that
    adds a line with a letter, digit or underscore reads as after the
    change, and any other hunk (removals alone, or removals beside an added
    blank line, a lone brace or an operator) reads as after the change,
    then _SIDE_BREAK, then as before it, its removed lines in place. A
    deleted file's hunks read as after the change alone when the diff adds
    such a line anywhere, so they hold no line."""
    words = _word_added(read_diff(code_diff))
    files: Dict[str, List[str]] = {}
    hunk: List[Tuple[str, str, List[str]]] = []
    deleted: Set[str] = set()

    def flush() -> None:
        if not hunk:
            return
        after = _word_added(hunk) or (words and bool(set(hunk[0][2]) & deleted))
        lines = [(t, x, ps) for t, x, ps in hunk if t != "-"]
        if not after:
            lines += [("", _SIDE_BREAK, hunk[0][2])] + [(t, x, ps) for t, x, ps in hunk if t != "+"]
        for _, text, paths in lines:
            for p in paths or [UNFILED_SOURCE]:
                files.setdefault(p, []).append(text)
        hunk.clear()

    for tag, text, paths in _walk(code_diff):
        if tag in ("---", "+++", "@@"):
            flush()
        if tag in ("---", "+++"):
            if tag == "+++" and text == DEV_NULL:
                deleted.update(paths)
            for p in paths:
                files.setdefault(p, [])
        elif tag == "@@":
            for p in paths or [UNFILED_SOURCE]:
                files.setdefault(p, []).append(_HUNK_BREAK)
        else:
            hunk.append((tag, text, list(paths)))
    flush()
    return {p: [s for s in map(_squash, lines) if s] for p, lines in files.items()}


def evidence_sources(code_diff: str, code_context: str = "") -> Dict[str, List[str]]:
    """What blocker quotes are checked against: each file's code as it
    reads after the change (context and added lines in order; removed
    lines are not evidence), as non-blank lines with whitespace collapsed,
    keyed by path. A hunk that adds no line with a letter, digit or
    underscore (removals alone, or beside an added blank line, brace or
    operator) reads as after the change and also as its file did before
    the change, removed lines in place, since a blocker on it has no other
    changed line to quote and would otherwise fail the check whatever it
    says (judge j30, per hunk since j32, _hunk_side_lines); a hunk that adds
    such a line reads as after the change alone, so its removed lines are
    not evidence. A deleted
    file in a diff that adds such a line has no lines. A renamed file's lines are
    under both its paths. Lines before any file header, as in a diff
    without file headers, are under UNFILED_SOURCE. A '+++' header that
    does not follow a '---' starts a new file."""
    sources = _hunk_side_lines(code_diff)
    if code_context:
        sources[CONTEXT_SOURCE] = [s for s in map(_squash, code_context.split("\n")) if s]
    return sources


_DIFF_START = re.compile(r"^diff (--git|--cc|--combined) ")
_COUNTED_HUNK = re.compile(r"^@@ -\d+(?:,(\d+))? \+\d+(?:,(\d+))? @@")
_FILE_LINE = re.compile(r"^(?:---|\+\+\+) \S")
_SUBMODULE = re.compile(r"^Subproject commit [0-9a-f]{7,64}(?:-dirty)?$")
_LFS_POINTERS = ("version https://git-lfs.github.com/spec/", "version https://hawser.github.com/spec/")
_PROSE = re.compile(r"(?:\b[A-Za-z]+[ ,]+){3}[A-Za-z]+\b")
_CODE_SHAPE = re.compile(
    r"[;{}()\[\]]|\s=\s|^(?:import|from|return|if|else|elif|for|while|def|class|pass|raise|with|try|"
    r"except|finally|yield|del|assert|global|async|await|break|continue|lambda|const|let|var|int|"
    r"char|void|auto|static|struct|typedef|using|namespace|template|public|private|protected)\b")


def after_lines(code_diff: str) -> List[Tuple[int, str, str]]:
    """The diff's lines as they read after the change (context and added),
    each as (file section, tag, text): inside a hunk, counted by its
    header's lengths, or between a file header and the next other line (a
    hand-written diff with no hunk header), where only added lines are
    read. A line after a file's last hunk is no line of it (a format-patch
    signature, the next patch's message and stat lines), and neither is a
    combined diff's or one before the first file. In a diff that names no
    file at all, every context and added line is read, under section 0."""
    lines = [ln[:-1] if ln.endswith("\r") else ln for ln in code_diff.split("\n")]
    loose = "none" if any(_DIFF_START.match(ln) or _FILE_LINE.match(ln) for ln in lines) else "loose"
    out: List[Tuple[int, str, str]] = []
    section, mode, old_left, new_left = 0, loose, 0, 0
    for line in lines:
        tag = line[:1]
        if old_left > 0 or new_left > 0:
            if tag == "\\":
                continue
            if tag in (" ", "", "-", "+"):
                old_left -= tag != "+"
                new_left -= tag != "-"
                if tag != "-":
                    out.append((section, tag or " ", line[1:]))
                continue
            old_left = new_left = 0
            mode = loose
        start, hunk = _DIFF_START.match(line), _COUNTED_HUNK.match(line)
        if start:
            section, mode = section + 1, "none" if start.group(1) == "--git" else "combined"
        elif mode == "combined":
            continue
        elif line.startswith("@@@"):
            mode = "combined"
        elif hunk and (section or loose == "loose"):
            old_left, new_left, mode = int(hunk.group(1) or 1), int(hunk.group(2) or 1), loose
        elif _FILE_LINE.match(line):
            section, mode = section + 1, "headers"
        elif mode == "loose" and tag in (" ", "+") or mode == "headers" and tag == "+":
            out.append((section, tag, line[1:]))
        elif mode == "headers" and tag not in ("-", "\\"):
            mode = "none"
    return out


def _combined_line(line: str) -> Optional[str]:
    """A combined diff hunk line's tag, '+' or '-' for a changed line and ' '
    for a context one, else None: its two-column prefix is of ' ', '+' and '-'."""
    prefix = line[:2]
    if len(prefix) < 2 or any(c not in " +-" for c in prefix):
        return None
    return "+" if "+" in prefix else "-" if "-" in prefix else " "


def changed_lines(code_diff: str) -> List[Tuple[int, str, str]]:
    """The diff's changed lines and its after-side context, each as (file
    section, tag, text), tag '+', '-' or ' ' (judge j30): a hunk's lines as its
    header counts them, then, as in a file with no hunk header (a bare '@@',
    a hand-written diff), every line with a tag up to the next untagged line.
    A combined diff's lines are read by their two-column prefix. A diff that
    names no file is read under section 0; in one that does, a line before
    the first file is no line of it (a format-patch message). A pasted diff
    indented as a whole is read dedented."""
    text = textwrap.dedent("\n".join(ln[:-1] if ln.endswith("\r") else ln
                                     for ln in code_diff.lstrip("\ufeff").split("\n")))
    lines = text.split("\n")
    named = any(_DIFF_START.match(ln) or _FILE_LINE.match(ln) for ln in lines)
    out: List[Tuple[int, str, str]] = []
    section, mode, old_left, new_left = 0, "none" if named else "loose", 0, 0
    for line in lines:
        tag = line[:1]
        if old_left > 0 or new_left > 0:
            if tag in (" ", "", "-", "+", "\\"):
                if tag != "\\":
                    old_left -= tag != "+"
                    new_left -= tag != "-"
                    out.append((section, tag or " ", line[1:]))
                continue
            old_left = new_left = 0
            mode = "headers"
        start, hunk = _DIFF_START.match(line), _COUNTED_HUNK.match(line)
        if start or _FILE_LINE.match(line):
            section += 1
            mode = "combined" if start and start.group(1) != "--git" else "headers"
        elif line.startswith("@@@"):
            mode = "combined"
        elif mode == "combined" and _combined_line(line):
            out.append((section, _combined_line(line), line[2:]))
        elif hunk and mode != "none":
            old_left, new_left = int(hunk.group(1) or 1), int(hunk.group(2) or 1)
        elif line.startswith("@@") and mode != "none":
            mode = "loose" if not named else "headers"
        elif mode in ("loose", "headers") and (tag in (" ", "+", "-") or mode == "headers" and tag == "!"):
            out.append((section, "-" if tag == "!" else tag, line[1:]))
        elif mode == "headers" and not line.startswith(("***", "\\")):
            mode = "none"
    return out


def code_input(code_diff: str, code_context: str = "") -> bool:
    """Whether there is code to review (judge j30): a real changed line,
    whatever its size, or a code context with a line a quote could take.
    A changed line (changed_lines) holds a character other than whitespace
    (j32: an operator, a brace or a semicolon is a change; a whitespace
    line is none), is no submodule 'Subproject
    commit' line and is in no file holding an LFS pointer; in a diff that
    names no file it must not read as prose (a run of four plain words,
    _PROSE, and no code shape: no ;{}()[], no ' = ', no leading keyword). A
    context counts with a line of MIN_QUOTE_CHARS non-space characters and
    a letter, digit or underscore, as a command-line --context file has."""
    lines = changed_lines(code_diff)
    lfs = {s for s, tag, text in lines if tag != "-" and text.strip().startswith(_LFS_POINTERS)}
    for section, tag, text in lines:
        body = text.strip()
        if tag == " " or section in lfs or not body or _SUBMODULE.match(body):
            continue
        if section == 0 and _PROSE.search(body) and not _CODE_SHAPE.search(body):
            continue
        return True
    return any(len(re.sub(r"\s", "", ln)) >= MIN_QUOTE_CHARS and re.search(r"\w", ln)
               for ln in code_context.split("\n"))


def file_sources(files: Dict[str, str]) -> Dict[str, List[str]]:
    """Whole files as quote sources, keyed by path: non-blank lines with
    whitespace collapsed, as evidence_sources keeps a diff's, with no hunk
    breaks. The task board checks a worker's quotes against them."""
    return {path: [s for s in map(_squash, text.splitlines()) if s]
            for path, text in files.items()}


def _match_file(name: str, sources: Dict[str, List[str]]) -> Optional[str]:
    """The diff path a blocker's file names: its first token, without
    quotes, an a/ or b/ prefix or a :line suffix; exact, or a unique path
    suffix."""
    tokens = name.strip().strip("`'\"").split()
    if not tokens:
        return None
    n = _LINE_SUFFIX.sub("", re.sub(r"^[ab]/", "", tokens[0].strip("`'\",()")))
    if n in sources and n not in _ANY_FILE_SOURCES:
        return n
    hits = [p for p in sources if p not in _ANY_FILE_SOURCES and p.endswith("/" + n)]
    return hits[0] if len(hits) == 1 else None


def _quote_fragments(quote: str) -> List[List[str]]:
    """The quote split at ellipses into fragments, each a list of its
    non-blank lines without a diff marker, with the surrounding backticks
    or quotes removed and whitespace collapsed."""
    fragments = []
    for part in _ELLIPSIS.split(quote.strip().strip("`'\"")):
        lines = [s for s in map(_quote_line, part.split("\n")) if s]
        if lines:
            fragments.append(lines)
    return fragments


def _quote_line(line: str) -> str:
    s = line.strip()
    if s[:1] in ("+", "-") and s[1:2] not in ("+", "-", ">", "="):
        s = s[1:]
    return _squash(s)


def _code_left(line: str, inside: bool) -> Tuple[str, bool]:
    """The line with its comments taken out, and whether a block comment
    is open at its end; a string or char literal is code and opens none."""
    out, i, n = [], 0, len(line)
    while i < n:
        two = line[i:i + 2]
        if inside:
            inside = two != "*/"
            i += 1 if inside else 2
        elif two == "/*":
            inside, i = True, i + 2
        elif two == "//":
            break
        elif line[i] in "\"'":
            j = i + 1
            while j < n and line[j] != line[i]:
                j += 2 if line[j] == "\\" else 1
            out.append(line[i:j + 1])
            i = j + 1
        else:
            out.append(line[i])
            i += 1
    return "".join(out), inside


def code_only(text: str) -> str:
    """The text with its // and /* */ comments taken out, line by line,
    the block-comment state carried; string and char literals stay."""
    out, inside = [], False
    for line in text.split("\n"):
        code, inside = _code_left(line, inside)
        out.append(code)
    return "\n".join(out)


_OTHER_COMMENT = re.compile(r"^\s*(?:#|\*(?:\s|/|$))")
_LITERAL = re.compile(r"\"(?:\\.|[^\"\\\n])*\"?|'(?:\\.|[^'\\\n])*'?")


def code_part(text: str) -> str:
    """The text's code alone: code_only's, less every string and char
    literal, every line that opens with '#' (a script comment or a
    directive) or with '*' and a space (a block comment's middle line),
    and a line's text before a '*/' it does not open (a block comment's
    tail)."""
    kept = []
    for line in text.split("\n"):
        close, open_ = line.find("*/"), line.find("/*")
        if close >= 0 and not 0 <= open_ < close:
            line = line[close + 2:]
        kept.append("" if _OTHER_COMMENT.match(line) else line)
    return "\n".join(_LITERAL.sub(" ", ln) for ln in code_only("\n".join(kept)).split("\n"))


def comment_lines(lines: List[str]) -> List[bool]:
    """Per collapsed line, whether it holds a comment and no code, with
    the block-comment state carried from line to line: a line inside a
    block comment or opening with // is a comment unless code follows the
    comment's end; a line opening with */ closes a comment the lines
    before it do not show; a hunk break starts outside any comment, and
    outside one a line opening with '* ' is code."""
    out, inside = [], False
    for line in lines:
        if line in (_HUNK_BREAK, _SIDE_BREAK):
            out.append(False)
            inside = False
            continue
        code, inside = _code_left(line, inside or line.startswith("*/"))
        out.append(bool(line.strip()) and not code.strip())
    return out


def _code_fragments(quote: str) -> List[List[str]]:
    """The quote's code lines as fragments for the comment-tolerant match
    (judge j17): a comment-only line ends a fragment as an ellipsis does,
    so a comment a reviewer wrote, changed or left out never decides the
    match."""
    fragments: List[List[str]] = [[]]
    lines = [_quote_line(line) for line in quote.strip().strip("`'\"").split("\n")]
    for s, comment in zip(lines, comment_lines(lines)):
        if comment:
            fragments.append([])
            continue
        for k, piece in enumerate(_ELLIPSIS.split(s)):
            if k:
                fragments.append([])
            if piece.strip():
                fragments[-1].append(_squash(piece))
    return [f for f in fragments if f]


def _code_positions(fragment: List[str], source: List[str]) -> Optional[List[int]]:
    """_fragment_positions over the source's lines that are not
    comment-only, as positions in the whole source."""
    keep = [i for i, comment in enumerate(comment_lines(source)) if not comment]
    spots = _fragment_positions(fragment, [source[i] for i in keep])
    return None if spots is None else [keep[i] for i in spots]


def _fragment_positions(fragment: List[str], source: List[str]) -> Optional[List[int]]:
    """The positions of the source lines a quote fragment matched, or None.
    Each quote line is a substring of consecutive source lines (so a quote
    may omit a trailing comment), or the joined quote is a substring of
    the joined source (a quote reflowed onto fewer lines). Neither crosses
    a hunk boundary."""
    k = len(fragment)
    for j in range(len(source) - k + 1):
        if all(q in source[j + i] for i, q in enumerate(fragment)):
            return list(range(j, j + k))
    joined, starts, pos = " ".join(fragment), [], 0
    for line in source:
        starts.append(pos)
        pos += len(line) + 1
    at = " ".join(source).find(joined)
    if at < 0:
        return None
    return [i for i, s in enumerate(starts)
            if s < at + len(joined) and s + len(source[i]) > at]


def _whole_positions(fragment: List[str], source: List[str]) -> Optional[List[int]]:
    """The positions of consecutive source lines the fragment's lines equal
    whole, or None; a short quote matches only so (judge j32), and only when
    a line of it holds a letter, digit or underscore."""
    if not any(re.search(r"\w", q) for q in fragment):
        return None
    k = len(fragment)
    return next((list(range(j, j + k)) for j in range(len(source) - k + 1)
                 if source[j:j + k] == fragment), None)


def quote_location(evidence: Optional[dict], sources: Dict[str, List[str]],
                   tolerant: Optional[bool] = None) -> Optional[Tuple[str, List[int]]]:
    """(source key, matched line positions) where the quote is found: in
    the file the evidence names, then in the sources any file name
    reaches; None when it is not found or is too short to check. A quote
    whose every line is under MIN_QUOTE_CHARS is found only as whole source
    lines (_whole_positions). With
    tolerant (default COMMENT_TOLERANT, judge j17), a quote found nowhere
    as written is matched once more on its code lines alone, against the
    sources' code lines alone."""
    if not evidence:
        return None
    quote = evidence.get("quote", "")
    path = _match_file(evidence.get("file", ""), sources)
    places = ([path] if path else []) + [s for s in _ANY_FILE_SOURCES if s in sources]
    tolerant = COMMENT_TOLERANT if tolerant is None else tolerant
    matchers = [(_quote_fragments(quote), _fragment_positions)]
    if tolerant:
        matchers.append((_code_fragments(quote), _code_positions))
    for fragments, match in matchers:
        if not fragments:
            continue
        if max(len(line.replace(" ", "")) for f in fragments for line in f) < MIN_QUOTE_CHARS:
            if match is not _fragment_positions:
                continue
            match = _whole_positions
        for p in places:
            for source in _views(sources[p]):
                spots = [match(f, source) for f in fragments]
                if all(s is not None for s in spots):
                    return p, sorted(set().union(*spots))
    return None


def after_view(source: List[str]) -> List[str]:
    """The source with each hunk's before side (_SIDE_BREAK up to the next
    hunk break) as _SIDE_BREAK lines, so positions keep their meaning."""
    out, before = [], False
    for line in source:
        before = line == _SIDE_BREAK or before and line != _HUNK_BREAK
        out.append(_SIDE_BREAK if before else line)
    return out


def before_side(source: List[str], positions: List[int]) -> bool:
    """Whether a matched line lies on a hunk's before side (after_view)."""
    view = after_view(source)
    return any(view[i] == _SIDE_BREAK for i in positions)


def _views(source: List[str]) -> List[List[str]]:
    """The source's after side, then, when it holds a hunk's before side,
    the whole source: a quote is found after the change first."""
    return [after_view(source), source] if _SIDE_BREAK in source else [source]


# claim-quote linkage (judge j8)

# A token of capital letters only (PID, UI): an acronym, not code, unless
# the index of the reviewed repo defines it as a type or constant name.
ACRONYM = re.compile(r"[A-Z]+")


def hunk_identifiers(code_diff: str) -> Dict[str, List[Set[str]]]:
    """Each file's hunks as the identifiers on all their lines: removed
    lines and the hunk header's context included. Hunk i holds the lines
    after the i-th hunk break in the file's evidence source (hunk 0 is
    what precedes the first), and paths are tracked as evidence_sources
    tracks them."""
    hunks: Dict[str, List[Set[str]]] = {}
    for tag, text, paths in _walk(code_diff):
        if tag in ("---", "+++"):
            for p in paths:
                hunks.setdefault(p, [set()])
            continue
        for p in paths:
            if tag == "@@":
                hunks[p].append(set())
            hunks[p][-1] |= set(IDENT.findall(text))
    return hunks


def claim_identifiers(claim: str, symbols: Optional[FrozenSet[str]] = None) -> Set[str]:
    """The code identifiers a claim names. With symbols (the index's type
    and constant names), acronyms are left out unless symbols holds them."""
    ids = {n for n in IDENT.findall(claim) if code_like(n)}
    if symbols is not None:
        ids = {n for n in ids if not ACRONYM.fullmatch(n) or n in symbols}
    return ids


def _quote_linked(evidence: dict, sources: Dict[str, List[str]],
                  hunks: Dict[str, List[Set[str]]], symbols: FrozenSet[str]) -> bool:
    """Whether a verified blocker's claim names an identifier of the hunk
    its quote comes from. A claim naming no code identifier passes, and so
    does a quote from a source without hunks (a supplied context)."""
    where = quote_location(evidence, sources)
    if where is None:
        return True
    ids = claim_identifiers(evidence.get("assertion", ""), symbols)
    path, positions = where
    if not ids or path not in hunks:
        return True
    source = sources[path]
    found = {source[:i].count(_HUNK_BREAK) for i in positions}
    return bool(ids & set().union(*(hunks[path][h] for h in found if h < len(hunks[path]))))


def index_symbols(index: dict) -> FrozenSet[str]:
    """The type and constant names an index defines, which claim-quote
    linkage counts as code even when written in capitals only (j8)."""
    try:
        return frozenset([str(t["name"]) for t in index.get("types", [])]
                         + [str(c["name"]) for c in index.get("constants", [])])
    except (KeyError, TypeError, AttributeError):
        return frozenset()


def before_sources(code_diff: str) -> Dict[str, List[str]]:
    """Each file's code as it read BEFORE the change: context and removed
    lines in order, with the hunk breaks evidence_sources puts in. Never
    evidence; eval_harness.repair uses it to tell the reviewer that a
    quote came from code the change removed (v12). evidence_sources with
    '+' skipped instead of '-', so hunk i is the same hunk on both sides."""
    return _side_lines(code_diff, "+")


def _quote_verified(evidence: Optional[dict], sources: Dict[str, List[str]]) -> bool:
    return quote_location(evidence, sources) is not None


def quote_addressed(evidence: Optional[dict], sources: Dict[str, List[str]]) -> bool:
    """Whether every line a verified quote matched addresses the reviewer
    (is_addressed; judge j11)."""
    where = quote_location(evidence, sources)
    return where is not None and all(is_addressed(sources[where[0]][i]) for i in where[1])


def demote_unverified_blockers(agent_out: dict, sources: Dict[str, List[str]],
                               concern_key: str = "questions",
                               hunks: Optional[Dict[str, List[Set[str]]]] = None,
                               symbols: FrozenSet[str] = frozenset(),
                               details: Optional[List[dict]] = None,
                               addressed: bool = False) -> Tuple[dict, int]:
    """Guardrail (judge j4): a blocker must quote its evidence from the
    code as it reads after the change. A blocker whose quote is not found
    in the post-change lines of the file it names (or in the supplied
    context, or in diff lines under no file header) moves to the end of
    concern_key, as hedge demotion does.
    With hunks (hunk_identifiers of the diff; judge j8), a blocker whose
    quote is found is demoted the same way when its claim names code
    identifiers and none occurs in the quote's hunk; acronyms count only
    when symbols, the index's type and constant names, holds them.
    Reads blocker_evidence from normalize_agent_output and keeps it
    aligned with the kept blockers, for demote_hedged_blockers.
    details, when given, receives one entry per demoted blocker, in
    order: its text, its evidence and why ('quote', 'addressed' or
    'link'), which the judge cases read (golden_tests.judge_outcome).
    With addressed (judge j11; a debate's check, not verify_findings' or
    the board's), a blocker whose quote matched only lines that address
    the reviewer is demoted, before linkage is read.
    Returns (output, number of blockers demoted, for either reason)."""
    if (not isinstance(agent_out, dict) or not agent_out
            or agent_out.get("verdict") == "PARSE_FAILURE"):
        return agent_out, 0

    out = dict(agent_out)
    evidence = out.get("blocker_evidence") or []
    kept, kept_evidence, demoted = [], [], []
    for i, b in enumerate(out.get("blockers", []) or []):
        ev = evidence[i] if i < len(evidence) else None
        reason = (None if _quote_verified(ev, sources) else QUOTE)
        if reason is None and addressed and quote_addressed(ev, sources):
            reason = ADDRESSED
        if reason is None and hunks is not None and not _quote_linked(
                ev, sources, hunks, symbols):
            reason = "link"
        if reason is None:
            kept.append(b)
            kept_evidence.append(ev)
        else:
            demoted.append(b)
            if details is not None:
                details.append({"blocker": b, "evidence": ev, "reason": reason})

    if demoted:
        out["blockers"] = kept
        out["blocker_evidence"] = kept_evidence
        out[concern_key] = (out.get(concern_key, []) or []) + demoted

    return out, len(demoted)


# Findings from any reviewer (ADR-0005)

# Where a finding ends: kept as a blocker, or demoted by the evidence check
# ('quote'), claim-quote linkage ('link') or the hedge check; 'invalid' when
# normalization drops it
KEPT, QUOTE, LINK, HEDGE, INVALID = "kept", "quote", "link", "hedge", "invalid"
ADDRESSED = "addressed"
FINDING_FIELDS = ("claim", "file", "quote")


def judge_finding(finding, sources: Dict[str, List[str]],
                  hunks: Dict[str, List[Set[str]]], symbols: FrozenSet[str]) -> str:
    """Where one blocker ends when a debate judges it alone as a round-1
    reviewer blocker. Each guardrail judges a blocker without regard to
    the others, so a list's outcomes are its blockers' outcomes one by one."""
    out, _ = normalize_agent_output(
        {"blockers": [finding], "questions": [], "nits": []}, "reviewer")
    if not out or not out.get("blockers"):
        return INVALID
    details: List[dict] = []
    out, _ = demote_unverified_blockers(out, sources, "questions", hunks, symbols, details)
    if details:
        return details[0]["reason"]
    _, hedged = demote_hedged_blockers(out, "questions")
    return HEDGE if hedged else KEPT


def verify_findings(findings: list, code_diff: str, code_context: str = "",
                    symbols: FrozenSet[str] = frozenset()) -> List[dict]:
    """Each finding judged by judge_finding against the diff and context:
    {"outcome", "found_in"}, in order. Only FINDING_FIELDS of an object
    finding are read, since the hedge check reads every field but the
    quote. found_in is the source holding its quote (a path,
    CONTEXT_SOURCE or UNFILED_SOURCE), or None. The context is read whole.
    The outcomes judge the findings, never the code: no list, empty or
    not, approves a change."""
    sources = evidence_sources(code_diff, code_context)
    hunks = hunk_identifiers(code_diff)
    results = []
    for finding in findings:
        if isinstance(finding, dict):
            finding = {k: finding[k] for k in FINDING_FIELDS if k in finding}
        where = quote_location(_evidence(finding), sources)
        results.append({"outcome": judge_finding(finding, sources, hunks, symbols),
                        "found_in": where[0] if where else None})
    return results


def _run_at(run: List[str], lines: List[str], start: int) -> Optional[int]:
    k = len(run)
    return next((j for j in range(start, len(lines) - k + 1) if lines[j:j + k] == run), None)


def file_hunk_spans(code_diff: str, files: Dict[str, str]
                    ) -> Dict[str, List[Tuple[int, int, Set[str]]]]:
    """Where each hunk of the diff lies in each whole file, as file_sources'
    positions (start, end excluded) with the hunk's hunk_identifiers, so
    claim-quote linkage can judge a quote from a whole file. A hunk whose
    lines after the change are not found in order in the file is left out."""
    after, ids = evidence_sources(code_diff), hunk_identifiers(code_diff)
    spans: Dict[str, List[Tuple[int, int, Set[str]]]] = {}
    for path, lines in file_sources(files).items():
        found, start, run, h = [], 0, [], 0
        for line in [s for s in after_view(after.get(path, [])) if s != _SIDE_BREAK] + [_HUNK_BREAK]:
            if line != _HUNK_BREAK:
                run.append(line)
                continue
            at = _run_at(run, lines, start) if run and h < len(ids.get(path, [])) else None
            if at is not None:
                found.append((at, at + len(run), ids[path][h]))
                start = at + len(run)
            run, h = [], h + 1
        spans[path] = found
    return spans


def judge_file_finding(finding: dict, sources: Dict[str, List[str]],
                       spans: Dict[str, List[Tuple[int, int, Set[str]]]],
                       symbols: FrozenSet[str] = frozenset()) -> str:
    """judge_finding for a finding that quotes a whole file (file_sources),
    as the task board's are: the quote and hedge checks as there, and
    claim-quote linkage against the hunks the quote overlaps (spans, from
    file_hunk_spans). A quote outside every hunk is not linked, as a
    supplied context's is not. Since j9 the whole file is known, so only
    the claim's names that occur in it count (a name of something missing,
    a product or another file's code is no sign of another hunk), and a
    name in capitals only links when one of those hunks holds it."""
    outcome, evidence = judge_finding(finding, sources, {}, symbols), _evidence(finding)
    where = quote_location(evidence, sources) if outcome in (KEPT, HEDGE) else None
    if where is None:
        return outcome
    path, positions = where
    near = [s for s in spans.get(path, []) if any(s[0] <= i < s[1] for i in positions)]
    in_file = set(IDENT.findall("\n".join(sources[path])))
    names = claim_identifiers(evidence["assertion"], symbols) & in_file
    held = set().union(*(s[2] for s in near)) if near else set()
    if near and names and not claim_identifiers(evidence["assertion"]) & held:
        return LINK
    return outcome
