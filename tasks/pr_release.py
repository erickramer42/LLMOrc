"""The release of a hosted-supported blocker from its hand check (ADR-0167): reads a head's stored hosted rows and the files at the head, never a model; it can only turn a hold into a post, and any failure keeps the hold."""

import re
from typing import Callable, Dict, List, NamedTuple, Optional, Set, Tuple

from llmorch import anchor, blocker_gates, hosted_check, thread_roles
from llmorch.adjudication import (
    HEDGE_PATTERNS,
    MIN_QUOTE_CHARS,
    addressed_text,
    claim_identifiers,
    code_only,
    code_part,
    evidence_sources,
)
from llmorch.decisions import SUFFIX
from llmorch.diff_reader import IDENT
from tasks import pr_hand_check, pr_hosted
from tasks.projects import worker_matches

RELEASE_VERSION = "rl5"
RL1, RL2, RL3, RL4, RL6 = "rl1", "rl2", "rl3", "rl4", "rl6"
RELEASES = (RL1, RL2, RL3, RL4, RELEASE_VERSION, RL6)
OLD_RELEASES = (RL1, RL2, RL3, RL4)
GATES = ("thread", "claim")
SUPPORTED_ALIKE = (*hosted_check.OLDER_VERSIONS, hosted_check.HOSTED_CHECK_VERSION)
VERSIONS = tuple(v + s for v in SUPPORTED_ALIKE for s in ("", SUFFIX))
PASSES = "passes"
NEAR_LINES = 20
MIN_REASON_WORDS = hosted_check.MIN_REASON_WORDS
MARKUP = re.compile(r"(?<![\w.])@[A-Za-z0-9]|<[A-Za-z!/?]")
MARKUP4 = re.compile(r"@\w|https?:|www\.|\]\(|!\[|#\d|&#?\w+;|```|<[A-Za-z!/?]", re.I)
POSTABLE = re.compile(r"[A-Za-z0-9_ ,.;:'\"()=+<>!?\[\]{}&*/%#-]+")
AUTOLINK = re.compile(r"(?<![A-Za-z0-9])_(?=\S).*(?<=\S)_(?![A-Za-z0-9])|\*(?=\S).*(?<=\S)\*|^\s*#|\]\s*\[|"
                      r"[A-Za-z0-9]/[A-Za-z0-9]|"
                      r"\bGH-\d|\b(?=[0-9a-f]*\d)(?=[0-9a-f]*[a-f])[0-9a-f]{7,}\b|"
                      r"(?<![:\w])[A-Za-z][A-Za-z0-9+.-]*:(?=[^\s:])|:[a-z0-9_+-]+:|<[A-Za-z!/?]", re.I)


class Facts(NamedTuple):
    """What a blocker's release reads besides its row: the worker that raised it, the diff of
    the read it came from, each changed file of that read at the head, the status of its repro,
    and the diff of the read at this head, which the hosted check read; and the anchor the judge
    stored with the blocker in the raising read (anchor.find), None on a record from before it."""
    worker: Optional[str]
    diff: str
    texts: Dict[str, str]
    repro: Optional[str]
    checked: str = ""
    anchor: Optional[dict] = None


def _starts(quote: str, text: str) -> List[int]:
    """Each 1-based line of the text where the quote starts, whitespace collapsed."""
    want, span = hosted_check.squash(quote), max(1, len(quote.strip().splitlines()))
    if want not in hosted_check.squash(text):
        return []
    lines = text.splitlines()
    return [n + 1 for n in range(len(lines)) if want in hosted_check.squash("\n".join(lines[n:n + span]))]


def locate(quote: str, texts: Dict[str, str], prefer: str) -> Optional[Tuple[str, int]]:
    """The changed file and 1-based line where the quote starts, matched as hosted_check.unsound
    matches it (whitespace collapsed) but in a changed file alone; the blocker's own file first."""
    if len(re.sub(r"\s", "", quote)) < MIN_QUOTE_CHARS:
        return None
    for path in sorted(texts, key=lambda p: p != prefer):
        starts = _starts(quote, texts[path])
        if starts:
            return path, starts[0]
    return None


def tied(quote: str, blocker: dict, version: str = RELEASE_VERSION) -> bool:
    """Whether a far hosted quote names a code identifier of the blocker's claim: under rl2 any
    code-like name of the claim anywhere in the quote; from rl3 no capitals-only name, since no
    index says one is code here, and only in the quote's code, not its comments, so a prose word
    (NULL, TODO, GitHub) or a comment line ties nothing; from rl4 the quote's code is
    adjudication.code_part's, so a '#' or '*' comment line, a comment's tail or a string literal
    ties nothing either."""
    if version == RL2:
        return bool(claim_identifiers(blocker["claim"]) & set(IDENT.findall(quote)))
    code = code_only(quote) if version == RL3 else code_part(quote)
    return bool(claim_identifiers(blocker["claim"], frozenset()) & set(IDENT.findall(code)))


def place(quote: str, blocker: dict, texts: Dict[str, str],
          version: str = RELEASE_VERSION) -> Optional[Tuple[str, int]]:
    """Where the hosted quote ties to the blocker: a start in the blocker's own file within
    NEAR_LINES lines of a start of the blocker's quote, else, before rl5, the located one when the
    hosted quote is tied to the claim; None when neither. From rl5 a far quote never ties, since no
    rule reads whether its words are code or a comment's or a string's text."""
    own = blocker["file"]
    where = locate(quote, texts, own)
    if where is None:
        return None
    if own in texts:
        mine = _starts(blocker["quote"], texts[own])
        near = [n for n in _starts(quote, texts[own]) if any(abs(n - m) <= NEAR_LINES for m in mine)]
        if near:
            return own, near[0]
    return where if version in OLD_RELEASES and tied(quote, blocker, version) else None


def anchored(quote: str, blocker: dict, facts: Facts) -> Tuple[Optional[int], str]:
    """rl6's tie (M-71's steps (a) to (e)): (the line of the hosted quote's start in the blocker's
    own file, "") when a start within NEAR_LINES lines of the blocker's quote has every line of the
    hosted quote inside the blocker's anchored hunk at this head, else (None, why it holds). The
    anchor is the one the judge stored (Facts.anchor); none, or one on a hunk's before side, holds.
    The anchored hunk at this head is the hunk of the diff at this head (Facts.checked) whose
    new side holds the one start of the blocker's quote in its file."""
    mark = facts.anchor
    if not anchor.readable(mark) or mark["file"] != blocker["file"]:
        return None, "the blocker carries no anchor of its own file, so no hunk ties the hosted quote"
    if mark["side"] != anchor.NEW:
        return None, "the blocker's quote is anchored on a hunk's before side alone"
    text = facts.texts.get(blocker["file"], "")
    mine = _starts(blocker["quote"], text)
    if len(mine) != 1:
        return None, "the blocker's quote does not start exactly once in its file at this head"
    span = anchor.hunk_span(facts.checked, blocker["file"], mine[0])
    if span is None:
        return None, "no hunk of the diff at this head holds the blocker's quote"
    size = max(1, len(quote.strip().splitlines()))
    near = [n for n in _starts(quote, text) if abs(n - mine[0]) <= NEAR_LINES]
    inside = [n for n in near if span[0] <= n and n + size - 1 <= span[1]]
    if inside:
        return inside[0], ""
    if not near:
        return None, f"the hosted quote is not within {NEAR_LINES} lines of the blocker's quote"
    if any(span[0] <= n <= span[1] for n in near):
        return None, f"the hosted quote runs past the end of the blocker's anchored hunk, lines {span[0]} to {span[1]}"
    return None, f"the hosted quote is near the blocker's quote but outside its anchored hunk, lines {span[0]} to {span[1]}"


def _spot(quote: str, blocker: dict, texts: Dict[str, str], version: str) -> Optional[Tuple[str, int]]:
    return locate(quote, texts, blocker["file"]) if version == RL1 else place(quote, blocker, texts, version)


def _reason_held(reason, quote, version: str) -> Optional[str]:
    """Why the row's reason or quote cannot stand in a posted review, else None; rl1 asks only
    for a reason that is not empty and does not hedge; rl3 also holds the hosted check's own
    hedges (hosted_check.hedge_in) and a reason with an @ mention or HTML (MARKUP), since the
    reason is posted as written; rl4 holds a reason hosted_check.reason_unsound holds and one
    with a mention, a link, an image, an issue number, an entity or a fence (MARKUP4)."""
    if version == RL1:
        reason = str(reason or "")
        return "the hosted reason is empty or hedges" if not reason.strip() or HEDGE_PATTERNS.search(reason) else None
    if not isinstance(reason, str) or not isinstance(quote, str):
        return "the hosted reason or quote is not text"
    if version not in (RL2, RL3):
        return _reason_held_rl4(reason) or (None if version == RL4 else _reason_held_rl5(reason))
    hedged = HEDGE_PATTERNS.search(reason) if version == RL2 else hosted_check.hedge_in(reason)
    if not reason.strip() or hedged:
        return "the hosted reason is empty or hedges"
    if len(reason.strip().splitlines()) > 1:
        return "the hosted reason takes more than one line"
    if len(reason.split()) < MIN_REASON_WORDS:
        return f"the hosted reason is under {MIN_REASON_WORDS} words"
    if version != RL2 and MARKUP.search(reason):
        return "the hosted reason carries an @ mention or HTML"
    return None


def _reason_held_rl4(reason: str) -> Optional[str]:
    if not reason.strip() or hosted_check.hedge_in(reason):
        return "the hosted reason is empty or hedges"
    if len(reason.strip().splitlines()) > 1:
        return "the hosted reason takes more than one line"
    why = hosted_check.reason_unsound(reason)
    if why:
        return f"the hosted reason is held: {why}"
    if MARKUP4.search(reason):
        return "the hosted reason carries a mention, a link, an image, an issue number or markup"
    return None


def _reason_held_rl5(reason: str) -> Optional[str]:
    """rl5 posts a reason made only of POSTABLE characters (letters, digits, spaces, plain
    punctuation and what C++ names, subscripts, operators and format specifiers use: [] {} & * / %
    #, so no mention, fence or HTML can form) with no AUTOLINK shape (a pair of _ or * that could
    open and close emphasis, a leading # heading, a reference link, a slash between two words, as a
    path or owner/repo has, a GH- number, a hex sha, a scheme with no second colon after it, an
    emoji code, a tag); rl4's MARKUP4 holds links, images, entities and issue numbers first."""
    if not POSTABLE.fullmatch(reason.strip()) or AUTOLINK.search(reason):
        return "the hosted reason has a character or a shape the review would not post as plain text"
    return None


def _shape_held(row: dict, blocker: dict, facts: Facts) -> Optional[str]:
    """rl5's holds on the row and the facts: a row with an error or marked demoted; an empty read
    diff, an empty diff of the read at this head or an empty own file; a claim of the shape G2's
    DEFINED reads (a name undefined or not a member), since the gate reads the changed files alone
    and a definition in a file it does not read cannot be ruled out; a hosted quote with no code;
    a reason that names no identifier of the blocker or the hosted quote; and a row of any version
    that fails the current hosted rules over the head (_stale)."""
    if row.get("error") or row.get("demoted"):
        return "the hosted row carries an error or a demotion"
    if not facts.diff.strip() or not facts.checked.strip() or not facts.texts.get(blocker["file"], "").strip():
        return "the read's diff, the diff at this head or the blocker's own file is empty"
    if blocker_gates.defined_shape(blocker["claim"]):
        return "a claim that a name is undefined or not a member waits for a hand check"
    if not re.search(r"\w", code_part(row["quote"])):
        return "the hosted quote holds no code"
    names = hosted_check.finding_names(pr_hosted.text_of(blocker)) | hosted_check.tie_names(row["quote"])
    if not {n.lower() for n in names} & {w.lower() for w in IDENT.findall(row["reason"])}:
        return "the hosted reason names no identifier of the blocker or its quote"
    return _stale(row, blocker, facts, every=True)


def _stale(row: dict, blocker: dict, facts: Facts, every: bool = False) -> Optional[str]:
    """Why a row of an older check version, or with every any row, fails the current hosted rules
    (hosted_check.unsound over the read's diff at this head and the changed files at the head as
    the pack), else None."""
    if hosted_check.is_current(row.get("version")) and not every:
        return None
    pack = "".join(f"=== {p} ===\n{t}\n" for p, t in sorted(facts.texts.items()))
    why = hosted_check.unsound(row, hosted_check.material(facts.checked or facts.diff, pack),
                               pr_hosted.text_of(blocker))
    return f"the hosted row is {row.get('version')}, stale under {hosted_check.HOSTED_CHECK_VERSION}: {why}" if why else None


def _gate(blocker: dict, facts: Facts) -> Optional[str]:
    ctx = blocker_gates.GateContext(facts.texts, thread_roles.access_roles(facts.texts),
                                    evidence_sources(facts.diff), blocker_gates.removed_lines(facts.diff),
                                    frozenset(), GATES)
    return blocker_gates.gate_reason({"assertion": blocker["claim"], "file": blocker["file"],
                                      "quote": blocker["quote"]}, ctx)


def _held(row: Optional[dict], blocker: dict, patterns: Tuple[str, ...], facts: Facts,
          version: str = RELEASE_VERSION) -> Optional[str]:
    """Why the hand check stays, else None; the first veto in order. From rl4 a blocker whose own
    file is not read at the head stays (no gate could clear it), and so does a row of an older
    check version that fails the current hosted rules (_stale); from rl5 each hold of _shape_held
    too, and a far quote and a reason that is not plain text (_reason_held_rl5) hold."""
    if facts.worker is None or not any(worker_matches(facts.worker, p) for p in patterns):
        return f"the worker {facts.worker} is not named"
    if row is None:
        return "no hosted row at this head"
    if row.get("blocker") != pr_hosted.text_of(blocker):
        return "the hosted row is of another claim, file or quote"
    if row.get("version") not in VERSIONS:
        return f"the hosted row is {row.get('version')}, not {hosted_check.HOSTED_CHECK_VERSION}"
    if row.get("verdict") != hosted_check.SUPPORTED:
        return f"the hosted row is {row.get('verdict')}"
    quote = str(row.get("quote") or "") if version == RL1 else row.get("quote")
    why = _reason_held(row.get("reason"), quote, version)
    if why:
        return why
    if locate(quote, facts.texts, blocker["file"]) is None:
        return "the hosted quote is not in a changed file at the head"
    if _spot(quote, blocker, facts.texts, version) is None:
        return (f"the hosted quote is not within {NEAR_LINES} lines of the blocker's quote "
                "and names no identifier of its claim")
    if version == RL6:
        why = anchored(quote, blocker, facts)[1]
        if why:
            return why
    if addressed_text(facts.diff) or addressed_text(facts.checked):
        return "the read's diff carries addressed text"
    if version not in (RL1, RL2, RL3):
        if blocker["file"] not in facts.texts:
            return "the blocker's own file is not read at the head, so no gate can read it"
        stale = _stale(row, blocker, facts) if version == RL4 else _shape_held(row, blocker, facts)
        if stale:
            return stale
    gated = _gate(blocker, facts)
    if gated:
        return f"gate {gated} holds the blocker"
    return "its repro passes at the head" if facts.repro == PASSES else None


def judge(blocker: dict, row: Optional[dict], patterns: Tuple[str, ...], facts_of: Callable[[dict], Facts],
          safety: bool, version: str = RELEASE_VERSION) -> dict:
    """One blocker's item under the release version: released with the placed file, line, quote
    and reason, or the reason it stays held; a failure of any step is a hold."""
    if version not in RELEASES:
        raise ValueError(f"no release version {version}; versions: {', '.join(RELEASES)}")
    out = {"finding": blocker["finding"], "version": (row or {}).get("version"), "released": False}
    try:
        why = ("a safety or abi pull request" if safety
               else _held(row, blocker, patterns, facts_of(blocker), version))
        if why is None:
            facts = facts_of(blocker)
            file, line = ((blocker["file"], anchored(row["quote"], blocker, facts)[0]) if version == RL6
                          else _spot(row["quote"], blocker, facts.texts, version))
            return {**out, "released": True, "file": file, "line": line, "quote": row["quote"],
                    "reason": row["reason"] if version == RL1 else row["reason"].strip()}
        return {**out, "held": why}
    except Exception as exc:  # noqa: BLE001
        return {**out, "held": f"a step failed: {type(exc).__name__}: {str(exc)[:120]}"}


def decide(record: dict, blockers: List[dict], patterns: Tuple[str, ...], facts_of: Callable[[dict], Facts],
           safety: bool, version: str = RELEASE_VERSION) -> List[dict]:
    """The items of the blockers that wait for a hand check, read from the head's stored hosted
    rows; a replay passes rl1 to score the rule before the quote's tie and the reason's shape."""
    rows = {i["finding"]: i for i in (record.get("hosted") or {}).get("items", [])}
    return [judge(b, rows.get(b["finding"]), patterns, facts_of, safety, version) for b in blockers]


def freed(items: List[dict]) -> Set[int]:
    return {i["finding"] for i in items if i["released"]}


def checks(blockers: List[dict], items: List[dict]) -> List[dict]:
    """Each released blocker as the review body lists it: its own file and quote, and where the hosted quote is."""
    by_finding = {i["finding"]: i for i in items if i["released"]}
    return [{"finding": b["finding"], "file": b["file"], "quote": b["quote"],
             "by_file": by_finding[b["finding"]]["file"], "by_line": by_finding[b["finding"]]["line"],
             "by_quote": by_finding[b["finding"]]["quote"], "reason": by_finding[b["finding"]]["reason"]}
            for b in blockers if b["finding"] in by_finding]


def line(check: dict) -> str:
    said = (f"holds: posted without a hand check, the hosted check supported it and its quote is in "
            f"`{check['by_file']}` line {check['by_line']}: {check['reason']}")
    return f"{said}\n\n{pr_hand_check._fenced(check['by_quote'])}"
