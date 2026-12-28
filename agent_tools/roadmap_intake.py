"""A new roadmap item, checked at `roadmap add`, `intake` and `ready` with no model: stale, clashing or unusable text."""

import re
from datetime import date
from typing import Callable, Dict, List, NamedTuple, Optional, Tuple

from agent_tools import followups, lane_status, md_roadmap, measure, prose_tells
from scripts import docs_size
from tasks import dispatch_state

HAVNE_UNTIL = date(2027, 1, 25)
HAVNE_PROJECT = "llmorch"
MOVES = ("time to merge", "cost per item", "defects", "refusals")
EXEMPT_TAGS = frozenset({"fix", "bug", "measurement", "measurements", "recovery", "recover", "docs", "doc"})
EXEMPT_WORDS = frozenset({"fix", "register", "measure", "revert", "recover", "restore", "repair", "docs", "document", "cite",
                          "close", "settle"})
EXEMPT_FLAGS = frozenset({"docs", "report", "trunk"})
TEXT_RULES = frozenset({prose_tells.OWNER_NAME, prose_tells.MODEL_NAME, prose_tells.VERSIONED_NAME, prose_tells.SESSION_NAME})
ENDED = ("merged", "closed")
SHOWN = 70

PR_NUMBER = re.compile(r"#(\d{1,6})\b(?!'s)")
CHAIN = r"(?:\s+(?:#\d+(?:\s*,|\s+and)?))*\s*$"
WAITS = re.compile(r"(?i)\b(?:waits?\s+(?:for|on)|waiting\s+(?:for|on)|after|once|until|blocked by|depends on|behind|on top of|"
                   r"rebased?\s+(?:on|onto)|needs)" + CHAIN)
WAITS_SHA = re.compile(r"(?i)\b(?:waits?\s+(?:for|on)|waiting\s+(?:for|on)|blocked by|depends on|on top of|rebased?\s+(?:on|onto))\s*$")
LANDED = re.compile(r"(?:\s*(?:,|and)\s*#\d+)*\)?\s*(?:merged|landed|closed|done|fixed|shipped|resolved)\b", re.I)
NEGATED = re.compile(r"(?i)\b(?:no|never|not|without|nor|n't|none)\s+(?:\w+\s+)?$")
ADR = re.compile(r"\bADR-(\d{4})\b")
ADR_NEW = re.compile(r"(?i)\b(?:write|add|draft|record|register|open|new|create)\s+(?:an?\s+|the\s+)?(?:new\s+)?ADR-(\d{4})\b")
BRANCH = re.compile(r"(?<![\w/.-])((?:dispatch|feat|fix|chore|lane|llmorc)/[A-Za-z0-9._/-]*[A-Za-z0-9])")
FILE_EXT = re.compile(r"\.(?:py|md|json|txt|sh|yml|yaml)$")
SUPERSEDED = re.compile(r"Superseded by (ADR-\d{4})(?!\s+in\b)")
ASK_MEASURE = re.compile(r"(?i)\bregister(?:s|ing)?\s+(?:the\s+)?(?:next\s+)?M-\d+|\b(?:write|add|new|open)\s+(?:an?\s+|the\s+)?"
                         r"(?:new\s+)?(?:M-\d+\s+)?measurement entry|\bregistration of M-\d+")
ASK_ADR = re.compile(r"(?i)\b(?:write|add|draft|record|open|new|create)\s+(?:an?\s+|the\s+)?(?:new\s+)?ADR\b(?!-\d)")
ASK_DOC = re.compile(r"(?i)\b(?:new|create|add)\s+(?:an?\s+)?(?:new\s+)?(?:doc|docs|markdown)\s+(?:file|page)\b|\bnew\s+docs?\b"
                     r"|\bnew\s+[\w/.-]+\.md\b")
ADD_TO = re.compile(r"(?i)\b(?:add|write|record|append|document|extend)\b[^.;]{0,50}?(?<![\w/.-])((?:docs/[\w/.-]+|README|STATUS)\.md)\b")
DOC_PATH = re.compile(r"(?<![\w/.-])((?:docs/[\w/.-]+|README|STATUS)\.md)\b")
URL = re.compile(r"https?://|(?i:\b(?:search|browse|fetch|look up)\b[^.;]{0,20}\b(?:the\s+)?(?:web|internet|online)\b)")
LIVE = re.compile(r"(?i)\blive model run\b|\b(?:run|runs|launch|execute|invoke|start)\s+(?:the|a|an|each|every|both)\s+(?:live\s+|local\s+|"
                  r"hosted\s+|real\s+)?(?:model|reader|reviewer|tribunal|eval[_ ]harness|orchestrator|ollama|llm)\b")
OUTSIDE = re.compile(r"(?<![\w/.-])(?:[A-Za-z]:[\\/]|~/|\$HOME\b|%USERPROFILE%|\.\./)")
OUTSIDE_CUE = re.compile(r"(?i)\b(?:reads?|against|inputs?\s+(?:in|are in)|script in|build|worktree|using|(?:written|write|save)s?\s+to|"
                         r"copy\s+(?:it\s+)?(?:from|into)|(?:journal|runs|rows|records|files|log|logs|source):)\s*\(?$")
DROP_ASK = re.compile(r"(?i)^(?:drop|retire|withdraw|abandon|cancel|remove|delete)\b|\b(?:drop|retire|withdraw|abandon|cancel)\s+"
                      r"(?:the\s+|this\s+|that\s+|an?\s+)?(?:roadmap\s+(?:item|line)|job|pull request|PR|task|row|M-\d+|"
                      r"feature|check|rule)\b")
REASON = re.compile(r"(?i)\b(?:because|since|why|reason|so that|now that|no longer|replaced|superseded|obsolete|unused|dead|never|"
                    r"instead|duplicate|moot|redundant|already)\b")
DONE = re.compile(r"(?i)\b(?:done when|done if|done once|done:|finished when|ends when|complete when|acceptance|ship rule|"
                  r"ships when|passes when|verified when|seen to fail|tests?:)|\btests?\b[^.;]{0,50}\b(?:pins?|pinned|passes|fails? before)\b")
DEFECT = re.compile(r"(?i)\b(?:miss(?:es|ed)?|fails?|failed|crash(?:es)?|ignores?|skips?|leaves? out|lose|loses|cut short|leak\w*|wrong|"
                    r"stale|swallow\w*|no longer|dies?|stuck|race|red|reads? .{0,50} as|find no|breaks?|hang\w*|bugs?|errors?|unread\w*|"
                    r"overwrit\w*|lost|too (?:slow|long|many)|not (?:read|found|kept|reach\w*)|writes? .{0,40} into the)\b")
NAMES = re.compile(r"(?i)\bCLAUDE\.md\b|\bclaude\s+-p\b")
Records = List[dict]


class Finding(NamedTuple):
    rule: int
    refuse: bool
    text: str

    def __str__(self) -> str:
        return f"{'refused' if self.refuse else 'warning'} (rule {self.rule}): {self.text}"


def item_text(item: dict) -> str:
    """What a job reads of an item: its title, then its detail; the source and moves fields are not part of it."""
    return " ".join(p for p in (item.get("title"), item.get("detail")) if isinstance(p, str) and p.strip())


def _clip(text: str) -> str:
    return text if len(text) <= SHOWN else text[:SHOWN - 3] + "..."


class Facts:
    """What the checks read: the trunk's merged pull requests and commits, its docs and the job records. With `ref` the files are
    read at that ref, else from the working tree; with `cutoff` (a Unix time) only what the trunk held by then counts."""

    def __init__(self, root, ref: Optional[str] = None, records: Optional[Records] = None, state_of: Optional[Callable] = None,
                 cutoff: Optional[int] = None, run=None):
        self.root, self.ref, self.records, self.state_of, self.cutoff, self.run = root, ref, records or [], state_of, cutoff, run
        self._cache: Dict[str, object] = {}

    def git(self, *args: str) -> Tuple[int, str]:
        return lane_status._git(self.root, list(args), self.run)

    def _once(self, key: str, make: Callable):
        if key not in self._cache:
            self._cache[key] = make()
        return self._cache[key]

    def prs(self) -> Dict[int, int]:
        """Pull request number to the Unix time the trunk took it, read from commit subjects ending (#N)."""
        def make():
            code, out = self.git("log", "--format=%ct%x1f%s", self.ref) if self.ref else (1, "")
            found: Dict[int, int] = {}
            for row in out.splitlines() if code == 0 else []:
                when, _, subject = row.partition("\x1f")
                for n in re.findall(r"\(#(\d+)\)\s*$|^Merge pull request #(\d+)", subject):
                    found.setdefault(int(n[0] or n[1]), int(when))
            return found
        return self._once("prs", make)

    def pr_state(self, number: int) -> Optional[str]:
        when = self.prs().get(number)
        if when and (not self.cutoff or when <= self.cutoff):
            return "merged"
        for rec in self.records:
            if rec.get("pr") == number and rec.get("state") in ENDED and not self.cutoff:
                return rec["state"]
        return (self.state_of(number) if self.state_of and not self.cutoff else None)

    def on_trunk(self, sha: str) -> bool:
        if not self.ref:
            return False
        code, full = self.git("rev-parse", "--verify", "--quiet", f"{sha}^{{commit}}")
        if code != 0 or not full:
            return False
        if self.git("merge-base", "--is-ancestor", full, self.ref)[0] != 0:
            return False
        return not self.cutoff or int(self.git("show", "-s", "--format=%ct", full)[1] or 0) <= self.cutoff

    def names(self) -> List[str]:
        code, out = self.git("ls-tree", "-r", "--name-only", self.ref) if self.ref else self.git("ls-files")
        return out.splitlines() if code == 0 else []

    def read(self, path: str) -> str:
        if self.ref:
            return self.git("show", f"{self.ref}:{path}")[1]
        try:
            return (self.root / path).read_text(encoding="utf-8")
        except OSError:
            return ""

    def lines(self, path: str) -> int:
        return len(self.read(path).splitlines())

    def docs(self) -> List[str]:
        return self._once("docs", lambda: [n for n in self.names() if docs_size.counted(n)])

    def decisions(self) -> Dict[str, List[Tuple[str, str]]]:
        """Each decisions file holding entries: its (id, line) for every `## ADR-` or `## M-` heading, and each ADR's status line."""
        def make():
            out: Dict[str, List[Tuple[str, str]]] = {}
            for path in (n for n in self.names() if re.fullmatch(r"docs/decisions/[\w-]+\.md", n)):
                text, ident = self.read(path), ""
                for line in text.splitlines():
                    head = re.match(r"## (ADR-\d{4}|M-\d+)\b", line)
                    if head:
                        ident = head.group(1)
                        out.setdefault(path, []).append((ident, ""))
                    elif ident and line.startswith("Status:"):
                        out[path][-1] = (ident, line)
                        ident = ""
            return out
        return self._once("decisions", make)

    def adr(self, number: str) -> Optional[Tuple[str, str]]:
        """(file, status line) of ADR-<number>, else None."""
        for path, entries in self.decisions().items():
            for ident, status in entries:
                if ident == f"ADR-{number}":
                    return path, status
        return None

    def measure_room(self) -> Optional[Tuple[str, int]]:
        """(file, lines free) of the file holding the newest measurement entry."""
        best: Optional[Tuple[int, str]] = None
        for path, entries in self.decisions().items():
            for ident, _ in entries:
                if ident.startswith("M-") and (best is None or int(ident[2:]) > best[0]):
                    best = (int(ident[2:]), path)
        return (best[1], measure.MAX_LINES - self.lines(best[1])) if best else None

    def held_branch(self, name: str) -> str:
        """Who holds a branch: a job record that is open, or a worktree checked out on it; empty when no one."""
        for rec in self.records:
            if rec.get("branch") == name and rec.get("state") in dispatch_state.OPEN_STATES:
                return f"job {rec.get('item')} ({rec['state']})"
        code, out = self.git("worktree", "list", "--porcelain")
        if code == 0 and f"branch refs/heads/{name}" in out.splitlines():
            return "a worktree on it"
        return ""


def waits(text: str, start: int, cue: "re.Pattern" = WAITS) -> bool:
    """Whether the words just before `start` say the item waits on what is named there."""
    return bool(cue.search(followups.SENTENCE_END.split(text[:start])[-1]))


def stale_refs(item: dict, facts: Facts, other, foreign: bool = False) -> List[Finding]:
    """Rule 1: a pull request or sha the item waits on that has landed, a pull request closed unmerged, an ADR replaced or asked for
    again, or a branch a job or lane holds. A cite of landed work as background is not stale. An item of another project's tags
    is not read for pull request numbers, which are that project's."""
    text, out = item_text(item), []
    blank = md_roadmap.without_other_project(text, other)
    own = set(md_roadmap.cites(text, other))
    for found in ([] if foreign else PR_NUMBER.finditer(blank)):
        n = int(found.group(1))
        waiting = waits(blank, found.start()) and not LANDED.match(blank[found.end():])
        state = facts.pr_state(n) if waiting or n in own else None
        if state == "merged" and waiting:
            out.append(f"waits for #{n}, which is merged: take the wait out, or name what it left undone")
        elif state == "closed":
            out.append(f"names #{n}, closed without merging: name its replacement, or take the cite out")
    for found in followups.SHA.finditer(text):
        if waits(text, found.start(), WAITS_SHA) and facts.on_trunk(found.group(1)):
            out.append(f"waits for {found.group(1)[:10]}, a commit the trunk already holds: take the wait out")
    for number in dict.fromkeys(ADR.findall(text)):
        found = facts.adr(number)
        replaced = SUPERSEDED.search(found[1]) if found else None
        if replaced:
            out.append(f"names ADR-{number}, replaced by {replaced.group(1)}: cite {replaced.group(1)}")
    for number in dict.fromkeys(ADR_NEW.findall(text)):
        if found := facts.adr(number):
            out.append(f"asks for ADR-{number}, which is already an entry in {found[0]}: rewrite that entry in place")
    for name in dict.fromkeys(b for b in BRANCH.findall(text) if not FILE_EXT.search(b)):
        if who := facts.held_branch(name):
            out.append(f"names branch {name}, held by {who}: wait for it, or name another branch")
    return [Finding(1, False, t) for t in dict.fromkeys(out)]


def full_docs(item: dict, facts: Facts) -> List[Finding]:
    """Rule 2: a new doc, ADR or measurement entry asked for while the file, line or count cap is full."""
    text, out = item_text(item), []
    count = len(facts.docs())
    if ASK_DOC.search(text) and count >= docs_size.FILES:
        out.append(f"asks for a new doc, and there are {count} Markdown files, the cap is {docs_size.FILES}: fold it into the owning doc")
    if ASK_MEASURE.search(text) and (room := facts.measure_room()) and room[1] < measure.ENTRY_ROOM:
        out.append(f"asks for a measurement entry, and {room[0]} has {room[1]} lines free of {measure.MAX_LINES}, under the "
                   f"{measure.ENTRY_ROOM} an entry needs: a new file needs the owner's approval"
                   + (f", and the {docs_size.FILES}-file cap is full" if count >= docs_size.FILES else ""))
    named = [p for p in dict.fromkeys(DOC_PATH.findall(text)) if docs_size.counted(p) and facts.lines(p)]
    if ASK_ADR.search(text):
        areas = [p for p in facts.decisions() if "measurements" not in p and "index" not in p]
        named_adr = [p for p in named if p in areas]
        full = [p for p in (named_adr or areas) if measure.MAX_LINES - facts.lines(p) < measure.ENTRY_ROOM]
        if full and (named_adr or len(full) == len(areas)):
            out.append(f"asks for a new ADR, and {', '.join(f'{p} has {facts.lines(p)} lines' for p in full)} of {measure.MAX_LINES}: "
                       f"an ADR is an entry in a file with room, never a new file")
    added = [p for p in dict.fromkeys(ADD_TO.findall(text)) if docs_size.counted(p) and facts.lines(p) >= docs_size.LINES]
    out += [f"adds to {p}, which has {facts.lines(p)} lines, the cap is {docs_size.LINES}: trim it in the same change"
            for p in added if not (ASK_ADR.search(text) and p in facts.decisions())]
    return [Finding(2, False, t) for t in out]


def text_words(item: dict) -> List[Finding]:
    """Rule 3: words the commit text rules refuse (an owner's decision, a model or session name) in the title or detail."""
    out = []
    plain = NAMES.sub("", f"{item.get('title', '')}\n{item.get('detail', '')}")
    for rule in sorted({f.rule for f in prose_tells.check_message(plain, subject=False, git_comments=False) if f.rule in TEXT_RULES}):
        sample = next((m.group(0) for rx, name in prose_tells.compiled(prose_tells.PUBLIC + prose_tells.MODEL_NAMES) if name == rule
                       for m in [rx.search(prose_tells.CODE_SPAN.sub("", plain))] if m), "")
        span = "; a model the item is about goes in a code span instead" if rule in (prose_tells.MODEL_NAME, prose_tells.VERSIONED_NAME) else ""
        out.append(Finding(3, False, f"the text holds {rule} ({_clip(sample.strip())!r}): move it to the item's source field "
                                     f"(--source), which the brief does not hand to the job{span}"))
    return out


def not_allowed(item: dict) -> List[Finding]:
    """Rule 4: the item asks for what a job may not do: web, a live model, a path outside its tree."""
    text = item_text(item)
    wants = (("the web", URL), ("a live model run", LIVE), ("a path outside its tree", OUTSIDE))
    out = []
    for what, rx in wants:
        found = next((m for m in rx.finditer(text) if not NEGATED.search(text[max(0, m.start() - 14):m.start()])
                      and (rx is not OUTSIDE or OUTSIDE_CUE.search(text[max(0, m.start() - 40):m.start()]))), None)
        if found:
            out.append(Finding(4, False, f"asks for {what} ({_clip(found.group(0))!r}), which a job may not do: take it out, or "
                                         f"make it a report item a person runs"))
    return out


def drop_reason(item: dict) -> List[Finding]:
    """Rule 5: an item that asks to drop something without saying why."""
    text = item_text(item)
    if DROP_ASK.search(item.get("title", "")) or DROP_ASK.search(text):
        if not REASON.search(text):
            return [Finding(5, True, "asks for a drop with no reason: add why it goes (because, no longer, replaced by, ...) to the "
                                     "detail")]
    return []


def done_line(item: dict) -> List[Finding]:
    """Rule 6: no line says when the item is done."""
    if DONE.search(item_text(item)):
        return []
    return [Finding(6, False, "no line says when it is done: add `Done when: <what must be true>` to the detail")]


def feature(item: dict) -> bool:
    words = re.findall(r"[a-z]+", str(item.get("title", "")).lower())
    flags = set(str(item.get("ready") or "").split())
    return not (set(item.get("tags") or []) & EXEMPT_TAGS or (words and words[0] in EXEMPT_WORDS) or flags & EXEMPT_FLAGS
                or DEFECT.search(str(item.get("title", ""))))


def havne_number(item: dict, project: str, today: date) -> List[Finding]:
    """Rule 7: until HAVNE_UNTIL a new feature item for this project names the Havne number it should move."""
    if project != HAVNE_PROJECT or today >= HAVNE_UNTIL or not feature(item):
        return []
    moves = str(item.get("moves") or "").lower().replace("-", " ").replace("_", " ").strip()
    if any(moves.startswith(m) for m in MOVES):
        return []
    why = f"names {moves!r}, not one of them" if moves else "names none"
    return [Finding(7, True, f"a feature item for {project} {why} of the Havne numbers it should move ({', '.join(MOVES)}): pass "
                             f"--moves \"<number>[: how]\", or tag it fix, measurement, recovery or docs; until {HAVNE_UNTIL}")]


class Intake:
    """The rules for one project, with the facts read once; `check(item)` is every finding, refusals after warnings."""

    def __init__(self, project: str, facts: Facts, other=None, today: Optional[date] = None, foreign: frozenset = frozenset()):
        self.project, self.facts, self.other, self.today, self.foreign = project, facts, other, today or date.today(), foreign

    def check(self, item: dict) -> List[Finding]:
        theirs = bool(self.foreign & {str(t).lower() for t in item.get("tags") or []})
        found = (stale_refs(item, self.facts, self.other, theirs) + full_docs(item, self.facts) + text_words(item) + not_allowed(item)
                 + drop_reason(item) + done_line(item) + havne_number(item, self.project, self.today))
        return sorted(found, key=lambda f: f.refuse)

    def split(self, item: dict) -> Tuple[List[str], List[str]]:
        """(warnings, refusals) as lines."""
        found = self.check(item)
        return [str(f) for f in found if not f.refuse], [str(f) for f in found if f.refuse]
