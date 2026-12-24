"""Reviewer findings checked against the code at a commit before anyone
acts on them: does each cited quote exist in the cited file, at or near
the cited line, and does each identifier the finding names in backticks
exist (in the file, else where in the repository)? Facts only: a finding
whose quote and names all exist can still be wrong, and a hedged claim is
flagged with the debate's own hedge patterns, never judged.

A finding is free text or a {claim, file, line?, quote?} object. In text,
`path:line` followed by a backticked span (`path:157 (\\`code\\`)`) is the
cite and its quote; other backticked identifiers are names. Reads the
repository through `git show` and `git grep` only.
"""

import json
import re
import subprocess
from dataclasses import dataclass, field

from llmorch.adjudication import HEDGE_PATTERNS

_ITEM = re.compile(r"^\s*(?:\d+[.)]|[-*])\s+", re.MULTILINE)
_CITE = re.compile(r"(?P<path>[\w.+-]+(?:/[\w.+-]+)+\.\w+|[\w.+-]+\.(?:h|hpp|c|cpp|py|qml|md|cmake|txt|json))"
                   r":(?P<line>\d+)(?:-(?P<end>\d+))?(?P<after>\s*\(?\s*`(?P<quote>[^`]+)`)?")
_SPAN = re.compile(r"`([^`\n]+)`")
_NAME = re.compile(r"^[A-Za-z_][\w]*(?:::[A-Za-z_]\w*)*(?:\(\))?$")
_NEAR = 15
_MAX_NAMES = 8


@dataclass
class Finding:
    number: int
    claim: str
    file: str | None = None
    line: int | None = None
    quote: str | None = None
    names: list[str] = field(default_factory=list)


def _names(text: str, skip: str | None) -> list[str]:
    found = []
    for span in _SPAN.findall(text):
        span = span.strip()
        if span != skip and _NAME.match(span) and span.rstrip("()") not in found:
            found.append(span.rstrip("()"))
    return found


def parse_text(text: str) -> list[Finding]:
    starts = [m.start() for m in _ITEM.finditer(text)] or [0]
    chunks = [text[a:b] for a, b in zip(starts, starts[1:] + [len(text)])]
    findings = []
    for chunk in chunks:
        if not chunk.strip():
            continue
        cite = _CITE.search(chunk)
        f = Finding(len(findings) + 1, chunk.strip())
        if cite:
            f.file, f.line, f.quote = cite.group("path"), int(cite.group("line")), cite.group("quote")
        f.names = _names(chunk, f.quote)
        findings.append(f)
    return findings


def parse(text: str) -> list[Finding]:
    stripped = text.lstrip()
    if not stripped.startswith("["):
        return parse_text(text)
    findings = []
    for i, item in enumerate(json.loads(stripped), 1):
        claim = str(item.get("claim", ""))
        line = item.get("line")
        quote = item.get("quote")
        findings.append(Finding(i, claim, item.get("file"), int(line) if line else None,
                                quote, _names(claim, quote)))
    return findings


class Repo:
    def __init__(self, path: str, commit: str):
        self.path = path
        self.commit = self._git("rev-parse", "--verify", f"{commit}^{{commit}}").strip()
        self._files: dict[str, list[str] | None] = {}

    def _git(self, *args: str, check: bool = True) -> str:
        done = subprocess.run(["git", "--no-optional-locks", "-C", self.path, *args],
                              capture_output=True, text=True, encoding="utf-8", errors="replace")
        if check and done.returncode != 0:
            raise ValueError(done.stderr.strip() or f"git {args[0]} failed")
        return done.stdout

    def at(self, commit: str) -> "Repo":
        """The same repository at another commit; ValueError when git does not hold it."""
        return Repo(self.path, commit)

    def lines(self, path: str) -> list[str] | None:
        if path not in self._files:
            try:
                self._files[path] = self._git("show", f"{self.commit}:{path}").split("\n")
            except ValueError:
                self._files[path] = None
        return self._files[path]

    def grep(self, name: str) -> str | None:
        out = self._git("grep", "-n", "-w", "-F", "-m", "1", "-e", name.split("::")[-1],
                        self.commit, "--", check=False)
        first = out.split("\n", 1)[0]
        return first[len(self.commit) + 1:].rsplit(":", 1)[0] if first else None


def _squash(text: str, braces: bool = True) -> str:
    if not braces:
        text = re.sub(r"[{}]", " ", text)
    return re.sub(r"\s+", " ", text).strip()


def quote_lines(lines: list[str], quote: str, braces: bool = True) -> list[int]:
    """1-based lines where the quote starts, whitespace-insensitive, across
    line breaks; braces=False also ignores braces, so a block a reviewer
    wrote on one line still matches."""
    want = _squash(quote, braces)
    span = quote.count("\n") + (2 if braces else 4)
    if not want:
        return []
    hits = []
    for i in range(len(lines)):
        for j in range(i, min(i + span, len(lines))):
            if want in _squash(" ".join(lines[i:j + 1]), braces):
                if j == i or want not in _squash(" ".join(lines[i + 1:j + 1]), braces):
                    hits.append(i + 1)
                break
    return hits


def _quote_fact(f: Finding, lines: list[str]) -> tuple[str, bool]:
    if not f.quote:
        return "no quote", False
    hits, how = quote_lines(lines, f.quote), ""
    if not hits:
        hits, how = quote_lines(lines, f.quote, braces=False), ", ignoring braces"
    if not hits:
        return "quote NOT in file", False
    best = min(hits, key=lambda h: abs(h - (f.line or h)))
    if f.line is None or best == f.line:
        return f"quote at {best}{how}", True
    off = "near" if abs(best - f.line) <= _NEAR else "FAR from"
    return f"quote at {best}{how} ({off} cited {f.line})", abs(best - f.line) <= _NEAR


def _name_facts(f: Finding, repo: Repo, lines: list[str] | None) -> tuple[list[str], bool]:
    facts, ok = [], True
    text = "\n".join(lines or [])
    for name in f.names[:_MAX_NAMES]:
        bare = name.split("::")[-1]
        if lines is not None and re.search(rf"\b{re.escape(bare)}\b", text):
            continue
        where = repo.grep(name)
        facts.append(f"{name} in {where}" if where else f"{name} NOWHERE")
        ok &= where is not None
    return facts, ok


def check(finding: Finding, repo: Repo) -> tuple[str, bool]:
    """One line of facts about one finding, and whether every check passed."""
    head = f"{finding.number}"
    if not finding.file:
        return head + " no file:line cite", False
    head += f" {finding.file}:{finding.line}" if finding.line else f" {finding.file}"
    lines = repo.lines(finding.file)
    parts, ok = [], True
    if lines is None:
        parts.append("FILE NOT at this commit")
        ok = False
    else:
        fact, good = _quote_fact(finding, lines)
        parts.append(fact)
        ok &= good
    names, good = _name_facts(finding, repo, lines)
    ok &= good
    in_file = len(finding.names[:_MAX_NAMES]) - len(names)
    if finding.names:
        parts.append(f"names: {in_file} of {len(finding.names[:_MAX_NAMES])} in the file"
                     + (f"; {', '.join(names)}" if names else ""))
    hedge = HEDGE_PATTERNS.search(finding.claim)
    if hedge:
        parts.append(f"hedged ('{hedge.group(0)}')")
    return f"{head}: " + "; ".join(parts), ok
