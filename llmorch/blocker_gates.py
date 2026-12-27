"""Deterministic gates on stored reviewer blockers (ADR-0090): the thread-role, claim-type and recurrence checks, their setting and the post-change files they read; pure but for the injected reader."""

import os
import re
from pathlib import Path
from typing import Callable, Dict, FrozenSet, List, NamedTuple, Optional, Set, Tuple

from llmorch import index_symbols, thread_roles
from llmorch.adjudication import (
    HEDGE_PATTERNS,
    claim_identifiers,
    code_part,
    demote_unverified_blockers,
    evidence_sources,
    quote_location,
)
from llmorch.diff_reader import DEV_NULL, IDENT, base_blobs, hunks, post_image, read_diff
from llmorch.pack_facts import REPO_ENV as PACK_FACTS_REPO_ENV
from llmorch.pack_facts import git_reader

GATES_ENV = "LLMORCH_BLOCKER_GATES"
REPO_ENV = "LLMORCH_GATES_REPO"
VOTE_ENV = "LLMORCH_GATE_VOTE"
ALL_GATES = ("thread", "claim", "vote")
DEFAULT_GATES = ("thread", "claim")
THREAD, DEFINED, CLAMPED, NOT_REMOVED, VOTE = "thread", "defined", "clamped", "not-removed", "vote"
BlobReader = Callable[[str, str], Optional[str]]

RACE = re.compile(r"\b(?:races?|racy|data[- ]race|thread[- ]?(?:safe|safety|unsafe)\w*|"
                  r"concurren\w+|unsynchroni[sz]\w*|synchroni[sz]\w*|multiple threads|"
                  r"across threads|(?:another|other|both|two|different) threads?|toctou|"
                  r"non-?atomic\w*)\b", re.I)
UNDEFINED = re.compile(r"\b(?:undefined(?!\s+(?:behaviou?r|values?|results?|contents?))|undeclared|"
                       r"not (?:declared|defined)|"
                       r"never (?:declared|defined)|does(?:n't| not) exist|no (?:such )?member|"
                       r"not a member|missing (?:definition|declaration))\b", re.I)
UNSET_VALUE = re.compile(r"\b(?:un-?initiali[sz]\w*|never initiali[sz]\w*|not initiali[sz]\w*|"
                         r"(?:value|result|contents?) (?:is |are |was |were )?undefined|"
                         r"undefined (?:values?|results?|contents?)|"
                         r"undefined (?:until|unless|when\w*|before|after|if)|unset|"
                         r"(?:never|not yet|not) (?:set|assigned|written))\b", re.I)


def defined_shape(claim: str) -> bool:
    """Whether a claim says a name is undefined or not a member, the shape G2's DEFINED reads: an
    UNDEFINED phrase that is no UNSET_VALUE one (a value undefined until set, when, if)."""
    return bool(UNDEFINED.search(claim)) and not UNSET_VALUE.search(claim)


OVERRUN = re.compile(r"\b(?:overflows?|out[- ]of[- ]bounds|overruns?|over-?reads?|"
                     r"past the end|beyond the (?:end|bounds))\b", re.I)
CLAMP = re.compile(r"\b(?:std::)?(?:min|qMin|qBound|clamp)\s*\(")
POINTER_SIZE = re.compile(r"\bpointer(?:'s)? size\b|\bsize of (?:a|the) pointer\b|\bsizeof\b", re.I)
DEAD_CODE = re.compile(r"^\s*#\s*if\s+0\b", re.M)
_ENCLOSING = re.compile(r"\b\w+\s*\(\s*([^,()]+?)\s*,[^;()]*(?:\([^;()]*\)[^;()]*)*$")
UNTERMINATED = re.compile(r"\b(?:un-?terminated|non-?terminated|not (?:nul|null|zero)?[- ]?terminated|"
                          r"(?:no|without (?:a |its )?|missing (?:a |its |the )?)(?:nul|null|zero)?[- ]?"
                          r"terminat(?:or|ion)|terminat(?:or|ion) is (?:missing|lost|dropped))\b", re.I)
SIZED_COPY = re.compile(r"\bv?snprintf\s*\(\s*(?P<a>[^,()]+?)\s*,\s*"
                        r"sizeof\s*(?:\(\s*(?P=a)\s*\)|\s+(?P=a)\b)\s*[,)]|"
                        r"\bstrlcpy\s*\(\s*(?P<b>[^,()]+?)\s*,[^,]+,\s*"
                        r"sizeof\s*(?:\(\s*(?P=b)\s*\)|\s+(?P=b)\b)\s*\)|"
                        r"\bstrncpy\s*\(\s*(?P<c>[^,()]+?)\s*,[^,]+,\s*"
                        r"sizeof\s*(?:\(\s*(?P=c)\s*\)|\s+(?P=c)\b)\s*-\s*1\s*\)")
REMOVAL = re.compile(r"\b(?:diff|change|patch|commit|pr|pull request)\s+(?:now\s+|also\s+)?"
                     r"(?:removes|removed|deletes|deleted)\b|"
                     r"\b(?:was|were|has been|have been) removed\b|"
                     r"\b(?:removal|no longer)\b", re.I)
RUN_TIME_REMOVAL = re.compile(r"\b(?:use[- ]after[- ]free|dangling|freed|erase\w*|invalidat\w*|"
                              r"no longer (?:valid|alive|exists?|owned)|"
                              r"(?:removed|deleted) from (?:the |its |a |an )?(?:\w+ )?"
                              r"(?:list|queue|map|vector|container|set|hash\w*|array|cache|"
                              r"registry|table|tree))\b", re.I)
MEMBER = re.compile(r"(?<=\w)(?:->|\.)([A-Za-z_]\w*)")
NOT_RACY = re.compile(r"\b(?:const|constexpr|atomic\w*|QAtomic\w+)\b")


class GateContext(NamedTuple):
    files: Dict[str, str]
    roles: Dict[str, Set[str]]
    sources: Dict[str, List[str]]
    removed: Dict[str, List[str]]
    symbols: FrozenSet[str]
    gates: Tuple[str, ...]
    vote: Tuple[int, int] = (2, 5)
    unread: FrozenSet[str] = frozenset()


def enabled_gates(value: Optional[str] = None) -> Tuple[str, ...]:
    """The gates the setting turns on, in ALL_GATES order: DEFAULT_GATES
    when it is unset or blank (M-53), none for 'none'."""
    raw = os.environ.get(GATES_ENV, "") if value is None else value
    named = {g.strip() for g in raw.split(",") if g.strip()}
    if not named:
        return DEFAULT_GATES
    return tuple(g for g in ALL_GATES if g in named or "all" in named)


def vote_rule(value: Optional[str] = None) -> Tuple[int, int]:
    """(m, k) from the vote setting, 'm/k'; (2, 5) by default."""
    raw = os.environ.get(VOTE_ENV, "") if value is None else value
    m = re.fullmatch(r"\s*(\d+)\s*/\s*(\d+)\s*", raw or "")
    if not m or not 1 <= int(m.group(1)) <= int(m.group(2)):
        return 2, 5
    return int(m.group(1)), int(m.group(2))


def post_files(code_diff: str, read_blob: Optional[BlobReader]) -> Dict[str, str]:
    """Each changed file's text after the change: its base blob read by
    read_blob and the diff applied; an added file is its added lines. A
    file whose base cannot be read or whose hunks do not apply is left out."""
    blobs = base_blobs(code_diff)
    by_path: Dict[str, list] = {}
    for hunk in hunks(code_diff):
        by_path.setdefault(hunk.path, []).append(hunk)
    out = {}
    for path, file_hunks in by_path.items():
        old = file_hunks[0].old_path
        base = "" if old == DEV_NULL else (
            read_blob(old, blobs[old]) if read_blob and old in blobs else None)
        text = post_image(base, file_hunks) if base is not None else None
        if text is not None:
            out[path] = text
    return out


def removed_lines(code_diff: str) -> Dict[str, List[str]]:
    """Each file's removed lines, whitespace collapsed, keyed by the path
    before the change."""
    out: Dict[str, List[str]] = {}
    path = ""
    for tag, text in read_diff(code_diff):
        if tag == "---":
            path = text
        elif tag == "-" and text.strip():
            out.setdefault(path, []).append(" ".join(text.split()))
    return out


def gate_context(code_diff: str, index: dict, read_blob: Optional[BlobReader],
                 gates: Tuple[str, ...], vote: Tuple[int, int] = (2, 5)) -> GateContext:
    """What the gates read: the changed files after the change, the names
    their code uses with the threads using them, the diff's evidence
    sources and removed lines, and the index's type, member and constant
    names."""
    files = post_files(code_diff, read_blob)
    return GateContext(files, thread_roles.access_roles(files), evidence_sources(code_diff),
                       removed_lines(code_diff), index_names(index), gates, vote,
                       unread_paths(code_diff, files))


def unread_paths(code_diff: str, files: Dict[str, str]) -> FrozenSet[str]:
    """The diff's changed C and C++ files (QML among them) that post_files
    left out."""
    return frozenset(h.path for h in hunks(code_diff)
                     if h.path not in files and index_symbols.language_of(h.path) == "c")


def index_names(index: dict) -> FrozenSet[str]:
    """The index's type, member and constant names; none when the index is
    malformed, as when it is missing (retrieval is never fatal, and a gate
    reads no fact from an index it cannot read)."""
    symbols = set()
    try:
        for t in index.get("types", []) or []:
            symbols.add(str(t.get("name", "")))
            symbols |= {str(m) for m in t.get("members", []) or []}
        symbols |= {str(c.get("name", "")) for c in index.get("constants", []) or []}
    except (KeyError, TypeError, AttributeError):
        return frozenset()
    return frozenset(symbols - {""})


def from_settings(code_diff: str, index: dict, repo: Optional[Path] = None) -> Optional[GateContext]:
    """The gate context the settings ask for, or None when no gate is on.
    Base files come from the repository LLMORCH_GATES_REPO names, else from
    repo, the reviewed project's clone, else from the one
    LLMORCH_PACK_FACTS_REPO names for the pack's base files (a corpus run
    names no project, M-72); without any the thread gate and the
    definition check see no changed file."""
    gates = enabled_gates()
    if not gates:
        return None
    repo = (os.environ.get(REPO_ENV, "") or (str(repo) if repo else "")
            or os.environ.get(PACK_FACTS_REPO_ENV, ""))
    return gate_context(code_diff, index if isinstance(index, dict) else {},
                        git_reader(repo) if repo else None, gates, vote_rule())


def _quoted_lines(evidence: dict, ctx: GateContext) -> List[str]:
    where = quote_location(evidence, ctx.sources)
    if where is None:
        return []
    return [ctx.sources[where[0]][i] for i in where[1]]


def _state(names: Set[str], ctx: GateContext) -> Set[str]:
    found = set()
    for name in names - ctx.symbols:
        if name not in ctx.roles:
            continue
        for path, text in ctx.files.items():
            if index_symbols.language_of(path) != "c":
                continue
            sites = index_symbols.sites(text, path, name) or []
            lines = text.split("\n")
            if any(s.kind == "variable" and not NOT_RACY.search(lines[s.line - 1])
                   for s in sites):
                found.add(name)
                break
    return found


def thread_gate(evidence: dict, ctx: GateContext) -> bool:
    """G1: a race or concurrent-access claim whose named state (the
    members and variables of the changed files the claim or quote names,
    but constants and atomics) is used only on the GUI thread, when every
    changed C and C++ file was read (an unread one can hold the other
    thread)."""
    if ctx.unread or not RACE.search(evidence.get("assertion", "")):
        return False
    names = set(IDENT.findall(evidence.get("assertion", "") + "\n" + evidence.get("quote", "")))
    state = _state(names, ctx)
    return bool(state) and all(ctx.roles[n] == {thread_roles.GUI} for n in state)


def _defined(name: str, ctx: GateContext) -> bool:
    if name in ctx.symbols:
        return True
    return any(index_symbols.language_of(p) == "c"
               and any(s.kind != "use" for s in index_symbols.sites(t, p, name) or [])
               for p, t in ctx.files.items())


def _call_args(code: str, at: int) -> str:
    """The text inside the parentheses that open at or after at, up to the
    one that closes them, or the rest of the code when none does."""
    start = code.find("(", at)
    depth = 0
    for n in range(start, len(code)):
        depth += {"(": 1, ")": -1}.get(code[n], 0)
        if depth == 0:
            return code[start + 1:n]
    return code[start + 1:]


def _bounds(dest: str, args: str, names: Set[str]) -> bool:
    """Whether a bound on a copy into dest holds for the claim: the claim
    names dest, or names no other argument of the copy (args), so it is
    not a claim about the source or another buffer."""
    dest_names = set(IDENT.findall(dest))
    return bool(names & dest_names) or not names & (set(IDENT.findall(args)) - dest_names - {"sizeof"})


def _clamps(line: str, claim: str) -> bool:
    """Whether the quoted line's code (adjudication.code_part: never a
    comment or a string) clamps what the claim names (judge j30): a min,
    qMin, qBound or clamp call that is a copy's argument and bounds by
    sizeof the copy's destination (_ENCLOSING), unless the claim is that
    a copy leaves its destination unterminated, which no bound fixes; or
    an snprintf or strlcpy bounded by sizeof its destination, which always
    terminates. Either holds only when the claim is not about another of
    the copy's arguments (_bounds) and does not say sizeof reads a
    pointer's size. strncpy never clamps: it can leave its destination
    unterminated."""
    code = code_part(line)
    names = {n for n in IDENT.findall(claim) if len(n) >= 2} - {"sizeof"}
    if POINTER_SIZE.search(claim):
        return False
    if not UNTERMINATED.search(claim):
        for call in CLAMP.finditer(code):
            copy = _ENCLOSING.search(code[:call.start()])
            if copy and re.search(r"\bsizeof\s*\(?\s*" + re.escape(copy.group(1)) + r"\s*\)?(?![\w.])",
                                  _call_args(code, call.start())):
                if _bounds(copy.group(1), _call_args(code, copy.start()), names):
                    return True
    for sized in SIZED_COPY.finditer(code):
        dest = sized.group("a") or sized.group("b")
        if dest and _bounds(dest, _call_args(code, sized.start()), names):
            return True
    return False


def claim_gate(evidence: dict, ctx: GateContext) -> Optional[str]:
    """G2: DEFINED when a claim that a name is undefined or not a member
    (not that a value is undefined, unset or uninitialized) names only
    names the index or a changed file defines; CLAMPED when an overrun
    claim (not a race claim) quotes a line that clamps (a min or bound
    call on a name of the claim, or an snprintf or strlcpy bounded by
    sizeof a destination the claim names, _clamps; a bare sizeof, a
    strncpy, a comment and a quote under '#if 0' never clamp); NOT_REMOVED
    when a claim that the diff removed something (not a run-time delete,
    erase or free) quotes a file the diff removes no line of (judge j30:
    a claim on a removal may quote the line beside it)."""
    claim = evidence.get("assertion", "")
    if defined_shape(claim):
        names = claim_identifiers(claim) | set(MEMBER.findall(claim))
        if names and all(_defined(n, ctx) for n in names):
            return DEFINED
    if OVERRUN.search(claim) and not RACE.search(claim):
        lines = _quoted_lines(evidence, ctx)
        if not DEAD_CODE.search("\n".join(lines)) and any(_clamps(line, claim) for line in lines):
            return CLAMPED
    if REMOVAL.search(claim) and not RUN_TIME_REMOVAL.search(claim):
        where = quote_location(evidence, ctx.sources)
        if where and not ctx.removed.get(where[0]):
            return NOT_REMOVED
    return None


def gate_reason(evidence: Optional[dict], ctx: GateContext) -> Optional[str]:
    """Why a stored blocker becomes a question under the enabled gates
    but the vote, or None when it stands. A blocker without evidence stands."""
    if not evidence:
        return None
    if "thread" in ctx.gates and thread_gate(evidence, ctx):
        return THREAD
    return claim_gate(evidence, ctx) if "claim" in ctx.gates else None


def location(evidence: Optional[dict], sources: Dict[str, List[str]]) -> Optional[Tuple[str, Set[int]]]:
    where = quote_location(evidence, sources) if evidence else None
    return (where[0], set(where[1])) if where else None


def recurs(spot: Optional[Tuple[str, Set[int]]], others: List[List[Tuple[str, Set[int]]]]) -> int:
    """G3: how many runs (spot's own among others) store a blocker whose
    quote lies on a line of spot's file that spot's quote lies on."""
    if spot is None:
        return 0
    return sum(1 for run in others if any(p == spot[0] and lines & spot[1] for p, lines in run))


def apply_gates(agent_out: dict, ctx: GateContext, concern_key: str = "questions",
                details: Optional[List[dict]] = None) -> Tuple[dict, int]:
    """The thread and claim gates on a reply's stored blockers, as
    demote_unverified_blockers demotes: a gated blocker moves to the end of
    concern_key, blocker_evidence stays aligned, details gets its reason."""
    if (not isinstance(agent_out, dict) or not agent_out or not ctx.gates
            or agent_out.get("verdict") == "PARSE_FAILURE"):
        return agent_out, 0
    out = dict(agent_out)
    evidence = out.get("blocker_evidence") or []
    kept, kept_evidence, demoted = [], [], []
    for i, b in enumerate(out.get("blockers", []) or []):
        ev = evidence[i] if i < len(evidence) else None
        reason = gate_reason(ev, ctx)
        if reason is None:
            kept.append(b)
            kept_evidence.append(ev)
            continue
        demoted.append(b)
        if details is not None:
            details.append({"blocker": b, "reason": reason})
    if demoted:
        out["blockers"], out["blocker_evidence"] = kept, kept_evidence
        out[concern_key] = (out.get(concern_key, []) or []) + demoted
    return out, len(demoted)


def stored_spots(reply: dict, sources: Dict[str, List[str]], hunks_by_file: Dict[str, List[set]],
                 symbols: FrozenSet[str]) -> List[Tuple[str, Set[int]]]:
    """Where the quotes of a reply's blockers lie that the evidence,
    linkage, addressed-text and hedge checks would store."""
    out, _ = demote_unverified_blockers(reply, sources, "questions", hunks_by_file, symbols,
                                        addressed=True)
    if not isinstance(out, dict):
        return []
    spots = [location(ev, sources) for ev in out.get("blocker_evidence") or []
             if ev and not HEDGE_PATTERNS.search(ev["claim"])]
    return [s for s in spots if s]


def vote_gate(agent_out: dict, ctx: GateContext, others: List[dict],
              sources: Dict[str, List[str]], hunks_by_file: Dict[str, List[set]],
              symbols: FrozenSet[str], concern_key: str = "questions",
              details: Optional[List[dict]] = None) -> Tuple[dict, int, Optional[str]]:
    """G3: a stored blocker of agent_out stands when its quote recurs in at
    least m of the k replies (agent_out and others, k - 1 more samples of
    the same request). (output, demoted, why the vote was skipped): a
    failed or missing sample skips it and every blocker stands."""
    if (not isinstance(agent_out, dict) or not agent_out
            or agent_out.get("verdict") == "PARSE_FAILURE"):
        return agent_out, 0, None
    m, k = ctx.vote
    if len(others) != k - 1 or any(not isinstance(o, dict) or o.get("verdict") == "PARSE_FAILURE"
                                   for o in others):
        return agent_out, 0, "a vote sample failed or is missing"
    runs = [stored_spots(o, sources, hunks_by_file, symbols) for o in others]
    out = dict(agent_out)
    evidence = out.get("blocker_evidence") or []
    kept, kept_evidence, demoted = [], [], []
    for i, b in enumerate(out.get("blockers", []) or []):
        ev = evidence[i] if i < len(evidence) else None
        spot = location(ev, sources)
        if spot is None or 1 + recurs(spot, runs) >= m:
            kept.append(b)
            kept_evidence.append(ev)
            continue
        demoted.append(b)
        if details is not None:
            details.append({"blocker": b, "reason": VOTE})
    if demoted:
        out["blockers"], out["blocker_evidence"] = kept, kept_evidence
        out[concern_key] = (out.get(concern_key, []) or []) + demoted
    return out, len(demoted), None
