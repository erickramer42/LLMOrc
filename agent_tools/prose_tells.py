"""The general prose rules of the docs lint, unslop, the commit message and pull request check and the review bodies pr-watch posts."""

import json
import re
import unicodedata
from pathlib import Path
from typing import Dict, Iterable, List, NamedTuple, Optional, Set, Tuple

EXTRA_FILE = "prose_rules.json"
REFUSE_FILE = "prose_refuse.json"
RECORDS = ("docs/decisions/",)
EVIDENCE = ("coach_artifacts/", "probe_logs/", "docs/fixtures/", "gold_tests/", "profiles/")
EM_DASH = chr(0x2014)
SLOP: List[Tuple[str, str]] = [
    (r"\b(?:powerful|seamless(?:ly)?|blazing(?:ly)?|cutting-edge|state-of-the-art|game-chang\w*"
     r"|revolutionary|effortless(?:ly)?|leverag(?:e|es|ed|ing)|delv(?:e|es|ing)|empower\w*"
     r"|supercharg\w*|world-class|best-in-class|next-generation|tapestry|testament to"
     r"|it'?s worth noting|in today'?s|rest assured|robust(?:ly|ness)?|comprehensive(?:ly)?)\b",
     "marketing or generated-prose word")]
SLOP_FIX = "say what it does in plain words, or cut the word"
HISTORY = [
    (r"\bused to be\b|\b(?:it|this|that|which|we|they)\s+used to\b", "history"),
    (r"\bformerly\b", "history"),
    (r"\b(?:was|were) (?:renamed|rewritten|reverted|retired)\b", "history"),
]
STRICT_HISTORY = [
    (r"\bnow\b", "history (strict)"),
    (r"\bno longer\b|\bpreviously\b", "history (strict)"),
    (r"\bthe old (?:bug|code|behavio|way|path|name|version|fix|format|prompt|judge)", "history (strict)"),
    (r"\b(?:was|were) (?:replaced|removed|changed)\b", "history (strict)"),
]
REVIEW_LABELS = [
    (r"\bfindings? \d+", "review label"),
    (r"\breview (?:item|finding)s? \d+", "review label"),
]
CC_TYPES = "feat|fix|docs|test|refactor|perf|build|ci|chore|style|revert"
CC_SUBJECT = re.compile(rf"^(?:{CC_TYPES})\([a-z0-9][a-z0-9._/-]*\)!?: \S")
WIP_SUBJECT = re.compile(r"^wip\([a-z0-9][a-z0-9._/-]*\): \S")
CC_EXEMPT = re.compile(r"^(?:Merge |Revert \"|fixup! |squash! |amend! )")
SCISSORS = "# ------------------------ >8 ------------------------"
BRITISH = [
    "colour", "behaviour", "favour", "honour", "labour", "neighbour", "flavour", "rumour",
    "centre", "metre", "litre", "fibre", "theatre", "tyre", "grey", "aluminium",
    "licence", "defence", "offence", "catalogue", "analogue", "dialogue", "programme",
    "modelled", "modelling", "labelled", "labelling", "travelled", "travelling",
    "cancelled", "cancelling", "signalled", "signalling", "levelled", "fuelled", "totalled",
    "whilst", "amongst", "learnt", "spelt", "judgement", "artefact",
    "organis", "recognis", "analys", "initialis", "serialis", "optimis", "normalis",
    "utilis", "minimis", "maximis", "summaris", "prioritis", "realis", "customis",
    "synchronis", "finalis", "authoris", "visualis", "categoris", "standardis", "apologis",
    "tokenis", "parametris", "characteris",
]
BRITISH_RE = re.compile(r"\b(?:" + "|".join(BRITISH) + r")\w*", re.IGNORECASE)
BRITISH_OK = {"analysis", "analyses", "analyst", "analysts", "realistic", "realism", "realist",
              "greyhound", "programmer", "programmers", "catalogued",
              "optimist", "optimistic", "optimistically", "optimism"}

KEYBOARD_OPTIONS = {chr(k): v for k, v in {
    0x00A7: "section 3 | sec. 3 | (3)",
    0x2013: "- (a range: 34-42) | to | a comma",
    0x00D7: "x | times | *",
    0x00B0: "deg | degrees",
    0x00B5: "u (us) | micro (microseconds)",
    0x00B7: "a comma | - | a space",
    0x2192: "-> (code) | to (prose)",
    0x2190: "<- | from",
    0x2194: "<-> | to and from",
    0x25BA: "-> (ASCII art) | >",
    0x25B6: "-> (ASCII art) | >",
    0x25BC: "v (ASCII art)",
    0x2265: ">= | at least",
    0x2264: "<= | at most",
    0x2260: "!= | not",
    0x2248: "~ | about",
    0x00B1: "+/- | within",
    0x2026: "...",
    0x201C: '"', 0x201D: '"', 0x2018: "'", 0x2019: "'",
    0x00A0: "a space", 0x202F: "a space", 0x2009: "a space",
    0x00B2: "^2 | squared", 0x00B3: "^3 | cubed",
    0x2022: "- (a list item)",
    0x2713: "yes | ok | [x]", 0x2717: "no | [ ]",
    0x2705: "yes | ok | [x]", 0x274C: "no | [ ]", 0x26A0: "Note: | Warning:",
    0xFE0F: "drop it (it styles the emoji before it)",
    0x2212: "- (a hyphen-minus)",
    0x2500: "- (ASCII art)", 0x2550: "= (ASCII art)", 0x2502: "| (ASCII art)",
    0x251C: "+ (ASCII art)", 0x2524: "+ (ASCII art)", 0x2534: "+ (ASCII art)",
    0x252C: "+ (ASCII art)", 0x2514: "+ (ASCII art)", 0x2518: "+ (ASCII art)",
    0x250C: "+ (ASCII art)", 0x2510: "+ (ASCII art)",
    0x0394: "delta", 0x03BB: "lambda",
    0x00C2: "mojibake (a UTF-8 character read as cp1252): restore it, then judge that",
}.items()}


ATTRIBUTION = [
    (r"generated (?:with|by)\W*(?:claude|anthropic|opus|sonnet|haiku|fable|chatgpt|copilot|an? (?:ai|llm|assistant))"
     r"|generated with \[[^\]]*\]\(https?://|co-authored-by:.*(?:claude|anthropic)"
     r"|/code/session_|^\s*[\w.-]*-session\s*:|\U0001F916", "attribution line"),
]
BRITISH_NAME = "British spelling"
MODEL_NAME = "model or assistant name"
MODEL_NAMES = [(r"\b(?:claude|opus|sonnet|haiku|fable|anthropic)\b", MODEL_NAME)]
VERSIONED_NAME = "versioned model name"
LOCAL_PATH = "points at a local-only folder or file"
SESSION_NAME = "session name"
OWNER_NAME = "owner attribution"
OWNER_HEADING = "heading addressed to the owner"
AI_VOICE = "assistant voice"
NARRATION = "first-person narration"
EMAIL = "email address"
LABEL_ID = "review label id"
OWNER_VERBS = "merges|merged|arms|armed|accepts|accepted|decides|decided|asks|asked|approves|approved|wants|said|runs"
OWNER_FIX = "state the decision as fact or in the passive (\"accepted\", \"merged after review\"), not as the owner's"
IRREGULAR = ("ran|wrote|made|built|found|saw|did|took|put|read|got|kept|left|went|chose|began|brought|thought|felt|had"
             "|think|believe|guess|hope|suggest")
LABELS = [(r"(?-i:\b(?:F-\d+|F\d\d+|X\d+)\b)", LABEL_ID)]
PUBLIC = [
    (r"\((?:opus|sonnet|fable|haiku)\b|\b(?:opus|sonnet|fable|haiku) \d(?:\.\d)?\b", VERSIONED_NAME),
    (r"\.claude[/\\]|\bclaude\.md\b|continuation-notes", LOCAL_PATH),
    (r"\b(?:llmorc|havne)-?\d+\b(?!\.\d)|\bllmorchestrator-\d+\b(?!\.\d)", SESSION_NAME),
    (r"\(owner(?:,|\s+20\d\d)|\bowner(?:'s)?\s+\(?\d{1,2}-\d{1,2}\b"
     r"|\bowner(?:'s)?\s+(?:decision|rule|call|request|approval)\b"
     r"|\bowner-(?:approved|accepted)\b|\bthe owner\s+(?:" + OWNER_VERBS + r")\b"
     r"|\b(?:accepted|decided|asked|approved|requested)\s+by\s+the\s+owner\b", OWNER_NAME),
    (r"^\s*#+\s*for the owner\b", OWNER_HEADING),
    (r"\bas an? (?:ai|llm|(?:large )?language model)\b", AI_VOICE),
    (r"(?-i:\bI)(?:'ve|'ll|'m|'d)\b|(?-i:\bI|\b[Ww]e)\s+(?:(?:have|had|just|then|also|now|first|later|finally|"
     r"already|again)\s+)*(?:(?!need\b)\w+ed|" + IRREGULAR + r")\b", NARRATION),
    (r"^(?!\s*co-authored-by\s*:).*(?<![\w.+/-])(?!git@)[\w.+-]+@[\w-]+(?:\.[\w-]+)*\.[a-z]{2,}\b", EMAIL),
]
OLD_NAME = "old project name"
OLD_NAME_RE = re.compile(r"(?-i:\bLLMOrc\b)")
LINK_TARGET = re.compile(r"\]\([^)]*\)|<https?://[^>]*>|https?://[^\s)>\]]+")
OLD_NAME_SKIP = ("plugin/",)
SPAN_EXEMPT = {MODEL_NAME, OWNER_NAME, AI_VOICE, NARRATION}
PATH_EXEMPT = {MODEL_NAME, LOCAL_PATH}
NOT_PATH = r"[^\s`'\"()<>\[\],;]"
FILE_EXT = ("py|pyi|md|txt|json|jsonl|toml|yaml|yml|cfg|ini|lock|log|csv|xml|html|css|js|ts|tsx|jsx|sh|ps1|bat|cmd"
            "|c|cc|cpp|cxx|h|hh|hpp|hxx|qml|ui|qrc|cmake|rs|go|java|kt|swift|m|mm|rb|sql|patch|diff")
PATH_WORD = re.compile(r"(?<!" + NOT_PATH + r")(?:(?:\.[/\\]|\.claude[/\\])" + NOT_PATH + "*|" + NOT_PATH
                       + r"*\.(?:" + FILE_EXT + r")(?=[.:]?(?!" + NOT_PATH + r")))", re.IGNORECASE)
MESSAGE_RULES = SLOP + REVIEW_LABELS + LABELS + ATTRIBUTION + MODEL_NAMES + PUBLIC
REVIEW_RULES = SLOP + ATTRIBUTION + MODEL_NAMES + PUBLIC
LOWER_NAME = "text after the subject colon starts with a capital letter"
SUBJECT_NAME = f"subject is not type(scope): verb ... (types: {CC_TYPES.replace('|', ', ')})"
NOUN_NAME = "subject starts with a noun phrase, not a verb"
FIX: Dict[str, str] = {
    "history": "state what the code does now; history lives in git",
    "history (strict)": "state what the code does now; history lives in git",
    "review label": "describe the problem itself, not a finding number",
    "attribution line": "delete the line; commits and pull requests carry no attribution",
    "marketing or generated-prose word": SLOP_FIX,
    VERSIONED_NAME: "say what the step does or name the role; a measured model's id goes in a code span in a measurement entry",
    LOCAL_PATH: "name what the file holds, not where a local tool keeps it",
    SESSION_NAME: "name the role or the change, not the session that did it",
    OWNER_NAME: OWNER_FIX,
    OWNER_HEADING: "put the text under a heading that names its subject, not its reader",
    AI_VOICE: "state the fact; the text is written as the project, not as an assistant",
    NARRATION: "state the change in the imperative or the present tense, with no I or we",
    EMAIL: "delete the address; text names no one's mailbox",
    LABEL_ID: "describe the problem itself, not a review id",
    LOWER_NAME: "start the text after the colon with a lowercase verb",
    MODEL_NAME: "say what the step does or name the role (reviewer, tribunal); a model named as a measured reviewer, or a config value, goes in a code span",
    BRITISH_NAME: "use the US spelling",
    "em dash": "use a comma, a colon, parentheses or a hyphen",
    "non-keyboard character": "type the keyboard replacement the label names",
    SUBJECT_NAME: "start with type(scope): and a verb",
    NOUN_NAME: "start the text after the colon with a verb",
    OLD_NAME: "the project is named Takkel: write Takkel, or put a command, path or package name in a code span",
}
FENCE = re.compile(r"^\s*(```|~~~)")
FENCE_RUN = re.compile(r"^ {0,3}(`{3,}|~{3,})(.*)$")
CODE_SPAN = re.compile(r"(?<!`)(`+)(?!`).*?(?<!`)\1(?!`)")


class ProseError(Exception):
    """A prose_rules.json that cannot be used; the message says the fix."""


class Finding(NamedTuple):
    line: int
    rule: str
    text: str
    fix: str


class Extra(NamedTuple):
    rules: Tuple[Tuple["re.Pattern", str], ...] = ()
    fixes: Tuple[Tuple[str, str], ...] = ()
    allow: frozenset = frozenset()
    refuse: frozenset = frozenset()
    refuse_docs: frozenset = frozenset()


NO_EXTRA = Extra()


def compiled(rules: Iterable[Tuple[str, str]]) -> List[Tuple["re.Pattern", str]]:
    return [(re.compile(rx) if name.startswith("old ") else re.compile(rx, re.IGNORECASE), name) for rx, name in rules]


def load_extra(repo: str) -> Extra:
    """A repository's own rules from its prose_rules.json: {"rules": [{"pattern", "name", "fix"}], "allow": [words]},
    and the rule names its prose_refuse.json holds (load_refuse)."""
    path = Path(repo) / EXTRA_FILE
    extra = Extra()
    if path.is_file():
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            items = data.get("rules", [])
            allow = data.get("allow", [])
            unknown = set(data) - {"rules", "allow"}
            ok = (not unknown and isinstance(items, list) and isinstance(allow, list)
                  and all(isinstance(w, str) for w in allow)
                  and all(isinstance(i, dict) and set(i) == {"pattern", "name", "fix"}
                          and all(isinstance(v, str) and v for v in i.values()) for i in items))
            if not ok:
                raise ProseError(f"{EXTRA_FILE} is {{\"rules\": [{{\"pattern\", \"name\", \"fix\"}}], \"allow\": [words]}}")
            rules = tuple((re.compile(i["pattern"], re.IGNORECASE), i["name"]) for i in items)
        except (OSError, ValueError, AttributeError, re.error) as exc:
            raise ProseError(f"{EXTRA_FILE} cannot be read ({exc}): fix the JSON or the pattern") from None
        extra = Extra(rules, tuple((i["name"], i["fix"]) for i in items), frozenset(w.lower() for w in allow))
    return load_refuse(repo, extra)


def load_refuse(repo: str, extra: Extra) -> Extra:
    """`extra` with the rule names of the repository's prose_refuse.json: {"refuse": [names], "refuse_docs": [names]}.
    Precheck fails, in place of a warning, a finding of a rule in `refuse` in a commit message or pull request text and
    one in `refuse_docs` on an added Markdown line; a name is a rule's, as a finding shows it."""
    path = Path(repo) / REFUSE_FILE
    if not path.is_file():
        return extra
    shape = f"{REFUSE_FILE} is {{\"refuse\": [rule names], \"refuse_docs\": [rule names]}}"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        lists = [data.get(key, []) for key in ("refuse", "refuse_docs")]
        ok = (not set(data) - {"refuse", "refuse_docs"} and all(isinstance(x, list) for x in lists)
              and all(isinstance(w, str) for x in lists for w in x))
    except (OSError, ValueError, AttributeError) as exc:
        raise ProseError(f"{REFUSE_FILE} cannot be read ({exc}): fix the JSON") from None
    if not ok:
        raise ProseError(shape)
    known = set(FIX) | {name for _, name in extra.rules}
    missing = [name for x in lists for name in x if name not in known]
    if missing:
        raise ProseError(f"{REFUSE_FILE} names no rule {missing[0]!r}: use the name a finding shows")
    return extra._replace(refuse=frozenset(lists[0]), refuse_docs=frozenset(lists[1]))


def non_keyboard(text: str) -> List[str]:
    """The characters in text a US keyboard cannot type, the em dash aside, in order of first appearance."""
    seen: List[str] = []
    for c in text:
        if c == "\t" or " " <= c <= "~" or c in EM_DASH + "\r\n" + chr(0xFEFF) or c in seen:
            continue
        seen.append(c)
    return seen


def char_label(c: str) -> str:
    name = unicodedata.name(c, "U+%04X" % ord(c))
    options = KEYBOARD_OPTIONS.get(c, "its name (" + name.lower() + ")")
    shown = c if c.isprintable() and not c.isspace() else "U+%04X" % ord(c)
    return f"'{shown}' {name} -> {options}"


def _read_as(prose: str, name: str, review: bool) -> str:
    plain = CODE_SPAN.sub("", prose) if name in SPAN_EXEMPT and not review else prose
    return PATH_WORD.sub(" ", plain) if review and name in PATH_EXEMPT else plain


def line_checks(prose: str, raw: str, rules: List[Tuple["re.Pattern", str]], skip_history: bool = False,
                dash_in: Optional[str] = None, allow: Iterable[str] = (), review: bool = False,
                keys: Optional[str] = None) -> List[Tuple[str, str]]:
    """(rule, text) for one line: the rules on its prose, British spellings, the em dash in dash_in (the raw line when
    None, nothing when empty) and the characters a US keyboard cannot type. A review's line (`review`) quotes the
    reviewed project's own words: its code spans are already cut by the caller, the model-name and local-path rules
    skip a file name with an extension and a word starting ./ or .claude/, and its spelling is not read. `keys` is the
    text the keyboard rule reads when it is not the prose (a review's, with spans a later line closes cut too)."""
    out: List[Tuple[str, str]] = []
    seen: Set[str] = set()
    for rx, name in rules:
        if skip_history and name.startswith("history"):
            continue
        if name not in seen and rx.search(_read_as(prose, name, review)):
            seen.add(name)
            out.append((name, raw))
    ok = BRITISH_OK | set(allow)
    out += [] if review else [(BRITISH_NAME, m.group(0)) for m in BRITISH_RE.finditer(prose)
                              if m.group(0).lower() not in ok]
    if EM_DASH in (raw if dash_in is None else dash_in):
        out.append(("em dash", raw))
    out += [("non-keyboard character", char_label(c) + ": " + raw.strip())
            for c in non_keyboard(prose if keys is None else keys)]
    return out


def subject_checks(line: str, wip: bool = True) -> List[Tuple[str, str]]:
    if CC_EXEMPT.match(line):
        return []
    if not CC_SUBJECT.match(line) and not (wip and WIP_SUBJECT.match(line)):
        return [(SUBJECT_NAME, line)]
    if re.match(r"^[^:]+:\s+(?:a|an|the)\b", line, re.IGNORECASE):
        return [(NOUN_NAME, line)]
    if re.match(r"^[^:]+:\s+[A-Z][a-z]+\b", line):
        return [(LOWER_NAME, line)]
    return []


def _finding(extra: Extra, number: int, rule: str, text: str) -> Finding:
    return Finding(number, rule, text, dict(extra.fixes).get(rule) or FIX.get(rule, ""))


def _unique(found: List[Tuple[str, str]]) -> List[Tuple[str, str]]:
    out: List[Tuple[str, str]] = []
    for item in found:
        if item not in out:
            out.append(item)
    return out


def norm(path: str) -> str:
    p = path.replace("\\", "/")
    return p[2:] if p.startswith("./") else p


def quoted_dash_lines(text: str) -> Set[int]:
    """The lines whose every em dash sits inside a double-quoted span (a quote may cross lines within a paragraph)."""
    out: Set[int] = set()
    inside = False
    for number, raw in enumerate(text.splitlines(), 1):
        if not raw.strip():
            inside = False
            continue
        ok, seen = True, False
        for c in raw:
            if c == '"':
                inside = not inside
            elif c == EM_DASH:
                seen = True
                ok = ok and inside
        if seen and ok:
            out.add(number)
    return out


def is_record(path: str) -> bool:
    return norm(path).startswith(RECORDS)


def doc_rules(path: str, strict: bool = False) -> Optional[List[Tuple[str, str]]]:
    """The rules a Markdown file is read with, or None for evidence and a license, which are never read."""
    p = norm(path)
    if p.startswith(EVIDENCE) or p.rsplit("/", 1)[-1].startswith("LICENSE"):
        return None
    if is_record(p):
        return []
    return HISTORY + (STRICT_HISTORY if strict else []) + REVIEW_LABELS + SLOP


def check_markdown(text: str, path: str = "doc.md", extra: Extra = NO_EXTRA,
                   lines: Optional[Set[int]] = None, refused: bool = False) -> List[Finding]:
    """The doc rules over a Markdown file's text, as the docs lint reads it: the rules on lines outside fences, quotes
    and code spans, and only the numbered lines when `lines` is given. The old project name LLMOrc outside a code span
    and a link target is a finding too, except in the plugin's model-facing Markdown. With `refused`, the message
    rules the project's `refuse_docs` names are read too, and only the findings of the rules it names come back."""
    rules = doc_rules(path)
    if rules is None:
        return []
    chosen = compiled(rules) + list(extra.rules)
    if refused:
        chosen += [pair for pair in compiled(MODEL_NAMES + PUBLIC) if pair[1] in extra.refuse_docs]
    quoted = quoted_dash_lines(text) if is_record(path) else set()
    out: List[Finding] = []
    fenced = False
    for number, raw in enumerate(text.splitlines(), 1):
        fence = bool(FENCE.match(raw))
        if lines is not None and number not in lines:
            fenced = fenced != fence
            continue
        found: List[Tuple[str, str]] = []
        if fence:
            fenced = not fenced
        elif not fenced and not raw.lstrip().startswith(">"):
            prose = CODE_SPAN.sub("", raw)
            found += line_checks(prose, raw, chosen, skip_history="Amended" in raw,
                                 dash_in="" if number in quoted else None, allow=extra.allow)
            if not norm(path).startswith(OLD_NAME_SKIP) and OLD_NAME_RE.search(LINK_TARGET.sub("]", prose)):
                found.append((OLD_NAME, raw))
        out += [_finding(extra, number, rule, text_) for rule, text_ in _unique(found)
                if not refused or rule in extra.refuse_docs]
    return out


def split_spans(lines: List[str]) -> Dict[int, str]:
    """For each line of a paragraph where a backtick run has no closer on its own line, the 0-based index to the line
    with the paragraph's code spans cut as GitHub reads them (a closer of the same run length, on a later line too): the
    text of a span that crosses lines goes, the text before its opener and after its closer stays; a run no later line
    closes stays as text."""
    out: Dict[int, str] = {}
    i = 0
    while i < len(lines):
        j = i
        while j < len(lines) and lines[j].strip():
            j += 1
        if any("`" in line and spans_cut(line) is None for line in lines[i:j]):
            cut = (spans_cut("\n".join(lines[i:j]), lenient=True) or "").split("\n")
            out.update(zip(range(i, j), cut) if len(cut) == j - i else ())
        i = j + 1
    return out


def check_message(text: str, subject: bool = True, git_comments: bool = True, extra: Extra = NO_EXTRA, wip: bool = True) -> List[Finding]:
    """The message rules over a commit message or a pull request's text; with `git_comments`, git's comment lines and
    everything below a scissors line are skipped; the first line must be a Conventional Commits subject when `subject`
    is set; a `wip` type is a commit subject only, so `wip=False` refuses it. A code span that runs over a line break is
    cut from the lines it opens and closes before the model-name, owner, assistant-voice and narration rules read them,
    so the text before its opener and after its closer is still read."""
    chosen = compiled(MESSAGE_RULES) + list(extra.rules)
    in_span = [pair for pair in chosen if pair[1] not in SPAN_EXEMPT]
    cut_rules = [pair for pair in chosen if pair[1] in SPAN_EXEMPT]
    lines = text.splitlines()
    spanned = split_spans(lines)
    out: List[Finding] = []
    first = True
    for number, raw in enumerate(lines, 1):
        if git_comments and raw.startswith(SCISSORS):
            break
        if git_comments and raw.startswith("#"):
            continue
        found: List[Tuple[str, str]] = []
        if first and raw.strip():
            first = False
            found += subject_checks(raw, wip) if subject else []
        if number - 1 in spanned:
            found += line_checks(raw, raw, in_span, allow=extra.allow)
            found += line_checks(spanned[number - 1], raw, cut_rules, allow=extra.allow)
        else:
            found += line_checks(raw, raw, chosen, allow=extra.allow)
        out += [_finding(extra, number, rule, shown) for rule, shown in _unique(found)]
    return out


def fence_step(raw: str, opened: Optional[str]) -> Tuple[bool, Optional[str]]:
    """Whether the line is a fence, and the fence open after it: a fence closes only on a run of its own character at
    least as long with nothing after it, so a shorter run or one with an info string inside it is code. As GitHub
    reads it, a line indented over 3 spaces is no fence and a backtick opener with a backtick in its info string opens
    none."""
    m = FENCE_RUN.match(raw)
    if not m:
        return False, opened
    run, rest = m.group(1), m.group(2)
    if opened is None:
        return ("`" not in rest if run[0] == "`" else True), (None if run[0] == "`" and "`" in rest else run)
    if run[0] == opened[0] and len(run) >= len(opened) and not rest.strip():
        return True, None
    return False, opened


def spans_cut(raw: str, lenient: bool = False) -> Optional[str]:
    """The line without its code spans as GitHub reads them (a backslash before a backtick makes it no delimiter), or
    None when a backtick run finds no closer on the line, since GitHub can close it on a later line. With `lenient`
    a run with no closer stays as text, and a span's own line breaks stay so the lines still count."""
    out: List[str] = []
    i = 0
    while i < len(raw):
        if raw.startswith("\\`", i):
            out.append(raw[i:i + 2])
            i += 2
            continue
        if raw[i] != "`":
            out.append(raw[i])
            i += 1
            continue
        run = re.match(r"`+", raw[i:]).group(0)
        close = re.compile(r"(?<!`)" + run + r"(?!`)").search(raw, i + len(run))
        if not close:
            if not lenient:
                return None
            out.append(run)
            i += len(run)
            continue
        out.append("\n" * raw.count("\n", i, close.end()) if lenient else "")
        i = close.end()
    return "".join(out)


def paragraph_keys(lines: List[str], start: int) -> List[str]:
    """The paragraph's lines from `start` (to a blank line, a fence or a quote) with the code spans cut, a span closed
    on a later line of the paragraph included: what the non-keyboard rule reads, since a span's text is quoted as it is."""
    end = start + 1
    while end < len(lines) and lines[end].strip() and not FENCE_RUN.match(lines[end]) \
            and not lines[end].lstrip().startswith(">"):
        end += 1
    return (spans_cut("\n".join(lines[start:end]), lenient=True) or "").split("\n")


def check_review(text: str, extra: Extra = NO_EXTRA) -> List[Finding]:
    """The review rules over a posted review body, skipping fences (matched by length), quotes and code spans; from a
    line with a backtick run left open to the paragraph's end no span is cut (spans_cut)."""
    chosen = compiled(REVIEW_RULES) + list(extra.rules)
    out: List[Finding] = []
    opened: Optional[str] = None
    loose = False
    lines = text.splitlines()
    keys: List[str] = []
    key_from = 0
    for number, raw in enumerate(lines, 1):
        fence, after = fence_step(raw, opened)
        inside, opened = opened is not None, after
        loose = loose and bool(raw.strip()) and not fence
        if not fence and not inside and not raw.lstrip().startswith(">"):
            cut = None if loose else spans_cut(raw)
            loose = cut is None
            plain = raw if cut is None else cut
            if not (key_from <= number - 1 < key_from + len(keys)):
                key_from, keys = number - 1, paragraph_keys(lines, number - 1)
            found = line_checks(plain, raw, chosen, dash_in=plain, allow=extra.allow, review=True,
                                keys=keys[number - 1 - key_from])
            out += [_finding(extra, number, rule, shown) for rule, shown in _unique(found)]
    return out
