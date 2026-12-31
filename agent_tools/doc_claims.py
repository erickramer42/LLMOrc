"""A project's committed docs read as claims: the docs' lines, and the checks of links, cited paths and cited ADRs against the tree and the ADR entries."""

import difflib
import re
import subprocess
import unicodedata
from dataclasses import dataclass, field
from functools import cached_property
from pathlib import Path
from typing import Callable, Optional

FENCE = re.compile(r"^\s*(```|~~~)")
CODE_SPAN = re.compile(r"`([^`\n]+)`")
LINK = re.compile(r"\[[^\]]*\]\(([^)\s]+)(?:\s+\"[^\"]*\")?\)")
SCHEME = re.compile(r"[A-Za-z][A-Za-z0-9+.-]*:")
PATH_SPAN = re.compile(r"\.?\w[\w.\-/]*")
PATH_EXT = (".py", ".md", ".json", ".jsonl", ".diff", ".yml", ".yaml", ".txt", ".toml", ".sh", ".ps1", ".cmake",
            ".cpp", ".h", ".hpp", ".c", ".cc", ".ini", ".cfg")
ADR_CITE = re.compile(r"\bADR-(\d{2,4})\b")
ADR_HEAD = re.compile(r"^#{1,3}\s*ADR-(\d{2,4})\b")
STATUS = re.compile(r"^\W*Status:?\W*\s*(.*?)\W*$", re.IGNORECASE)
PAST = re.compile(r"supersed|replac|amend|formerly|originally|\bwas\b|\bwere\b|retire|remov", re.IGNORECASE)
ADR_GLOBS = ("docs/decisions/*.md", "docs/adr/*.md", "docs/adr/**/*.md")
DEFAULT_RECORDS = ("CHANGELOG*", "changelog.d/**", "docs/releases/**")
ANCHOR_LINE = re.compile(r"L\d+(?:-L\d+)?")


@dataclass(frozen=True)
class Finding:
    file: str
    line: int
    kind: str
    claim: str
    now: str
    fix: str


@dataclass(frozen=True)
class Line:
    number: int
    text: str
    fenced: bool


def count_claim(label: str) -> re.Pattern:
    """A doc's `<number> <label>` claim, group 1 the number: the one pattern the count check and the registration check read."""
    return re.compile(rf"(?<![\w.,])(\d[\d,]*)\s+{re.escape(label)}\b", re.IGNORECASE)


def glob_regex(glob: str) -> re.Pattern:
    out, i = [], 0
    while i < len(glob):
        if glob.startswith("**/", i):
            out.append("(?:.*/)?")
            i += 3
        elif glob.startswith("**", i):
            out.append(".*")
            i += 2
        elif glob[i] == "*":
            out.append("[^/]*")
            i += 1
        elif glob[i] == "?":
            out.append("[^/]")
            i += 1
        else:
            out.append(re.escape(glob[i]))
            i += 1
    return re.compile("".join(out) + r"\Z")


def matches(path: str, globs) -> bool:
    return any(glob_regex(g).match(path) for g in globs)


def doc_lines(text: str) -> list[Line]:
    out, fenced = [], False
    for number, raw in enumerate(text.splitlines(), 1):
        if FENCE.match(raw):
            fenced = not fenced
            continue
        out.append(Line(number, raw, fenced))
    return out


def prose(lines: list[Line]) -> list[Line]:
    return [ln for ln in lines if not ln.fenced]


def spans(line: Line):
    return [s.strip() for s in CODE_SPAN.findall(line.text)]


def slug(heading: str, seen: dict) -> str:
    text = re.sub(r"<[^>]+>", "", heading.strip().lower()).replace("`", "")
    text = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", text)
    base = "".join("-" if ch == " " else ch for ch in text if ch in " -_" or unicodedata.category(ch)[0] in "LN")
    count = seen.get(base, 0)
    seen[base] = count + 1
    return base if count == 0 else f"{base}-{count}"


@dataclass
class Ctx:
    root: Path
    tracked: list[str]
    cfg: dict
    cache: dict = field(default_factory=dict)

    @cached_property
    def tracked_set(self) -> set[str]:
        return set(self.tracked)

    @cached_property
    def basenames(self) -> dict[str, list[str]]:
        out: dict[str, list[str]] = {}
        for path in self.tracked:
            out.setdefault(path.rsplit("/", 1)[-1], []).append(path)
        return out

    def read(self, rel: str) -> str:
        if rel not in self.cache:
            try:
                self.cache[rel] = (self.root / rel).read_text(encoding="utf-8")
            except (OSError, UnicodeDecodeError):
                self.cache[rel] = ""
        return self.cache[rel]

    def exists(self, rel: str) -> bool:
        return (self.root / rel).exists()

    def is_file(self, rel: str) -> bool:
        return (self.root / rel).is_file()

    def is_record(self, rel: str) -> bool:
        return matches(rel, DEFAULT_RECORDS + tuple(self.cfg.get("records", ())) + tuple(self.cfg.get("adrs", ADR_GLOBS)))

    def anchors(self, rel: str) -> set[str]:
        key = f"anchors:{rel}"
        if key not in self.cache:
            seen, found = {}, set()
            for ln in prose(doc_lines(self.read(rel))):
                m = re.match(r"(#{1,6}) (.+?)\s*#*\s*$", ln.text)
                if m:
                    found.add(slug(m.group(2), seen))
                found.update(re.findall(r'<a (?:name|id)="([^"]+)"', ln.text))
            self.cache[key] = found
        return self.cache[key]

    def ignored(self, rel: str) -> bool:
        done = subprocess.run(["git", "-C", str(self.root), "check-ignore", "--no-index", "-q", rel],
                              capture_output=True, check=False)
        return done.returncode == 0

    @cached_property
    def adrs(self) -> dict[int, str]:
        found: dict[int, str] = {}
        for rel in self.tracked:
            if not matches(rel, self.cfg.get("adrs", ADR_GLOBS)):
                continue
            lines = self.read(rel).splitlines()
            for at, raw in enumerate(lines):
                head = ADR_HEAD.match(raw)
                if head:
                    status = next((m.group(1) for m in (STATUS.match(x) for x in lines[at + 1:at + 9]) if m), "")
                    found[int(head.group(1))] = status
        return found


@dataclass
class RevCtx(Ctx):
    """A Ctx that reads each file and whether a path exists from one commit, not the disk: `tracked` is that commit's
    file list and `show` returns a tracked file's text at the commit (None when git cannot read it)."""
    show: Optional[Callable[[str], Optional[str]]] = None

    @cached_property
    def dirs(self) -> set[str]:
        return {path.rsplit("/", i)[0] for path in self.tracked for i in range(1, path.count("/") + 1)}

    def read(self, rel: str) -> str:
        if rel not in self.cache:
            self.cache[rel] = (self.show(rel) if self.show and rel in self.tracked_set else None) or ""
        return self.cache[rel]

    def exists(self, rel: str) -> bool:
        rel = rel.strip("/")
        return not rel or rel in self.tracked_set or rel in self.dirs

    def is_file(self, rel: str) -> bool:
        return rel in self.tracked_set


def close(name: str, candidates, cutoff: float = 0.75) -> str:
    pool = [c for c in candidates if c[:1] == name[:1] and abs(len(c) - len(name)) <= 4]
    hit = difflib.get_close_matches(name, pool, n=1, cutoff=cutoff)
    return hit[0] if hit else ""


def moved_to(ctx: Ctx, span: str) -> str:
    here = ctx.basenames.get(span.rstrip("/").rsplit("/", 1)[-1], [])
    return here[0] if len(here) == 1 else ""


def check_links(ctx: Ctx, rel: str, lines: list[Line]) -> list[Finding]:
    out, base = [], Path(rel).parent
    for ln in prose(lines):
        for target in LINK.findall(CODE_SPAN.sub("", ln.text)):
            target = target.strip("<>")
            if SCHEME.match(target) or target.startswith("//"):
                continue
            file_part, _, anchor = target.partition("#")
            if not file_part:
                dest = rel
            elif file_part.startswith("/"):
                dest = _norm(file_part)
            else:
                dest = _norm((base / file_part).as_posix())
            if file_part and not ctx.exists(dest):
                there = moved_to(ctx, file_part)
                out.append(Finding(rel, ln.number, "link", target, "no such file" + (f"; a file of that name is {there}" if there else ""),
                                   f"point the link at {there}" if there else "remove the link or restore the file"))
            elif anchor and dest.endswith(".md") and ctx.is_file(dest) and not ANCHOR_LINE.fullmatch(anchor) \
                    and anchor not in ctx.anchors(dest):
                near = close(anchor, ctx.anchors(dest), 0.6)
                out.append(Finding(rel, ln.number, "anchor", target, f"{dest} has no heading that makes #{anchor}",
                                   f"use #{near}" if near else "point the anchor at a heading that exists"))
    return out


def added_link_findings(ctx: Ctx, added: dict[str, set[int]]) -> list[Finding]:
    """check_links on the lines a range adds to each Markdown file in `added` (path to its added line numbers)."""
    out: list[Finding] = []
    for rel, numbers in sorted(added.items()):
        if rel.endswith(".md") and numbers:
            out += [f for f in check_links(ctx, rel, doc_lines(ctx.read(rel))) if f.line in numbers]
    return out


def _norm(path: str) -> str:
    parts: list[str] = []
    for part in path.split("/"):
        if part == "..":
            if parts:
                parts.pop()
        elif part not in ("", "."):
            parts.append(part)
    return "/".join(parts)


def path_claim(span: str) -> bool:
    if not PATH_SPAN.fullmatch(span) or span.startswith(".."):
        return False
    if span.startswith(".") and "/" not in span:
        return False
    return "/" in span or span.endswith(PATH_EXT)


def check_paths(ctx: Ctx, rel: str, lines: list[Line]) -> list[Finding]:
    out, base = [], Path(rel).parent
    for ln in prose(lines):
        if "Amended" in ln.text:
            continue
        for span in spans(ln):
            if not path_claim(span):
                continue
            first = span.split("/")[0]
            if "/" in span and not (ctx.root / first).is_dir() and not (ctx.root / base / first).is_dir():
                continue
            if (ctx.root / span).exists() or (ctx.root / base / span).exists():
                continue
            if "/" not in span and span in ctx.basenames:
                continue
            if ctx.ignored(span) or ctx.ignored(span.rstrip("/") + "/"):
                continue
            there = moved_to(ctx, span)
            out.append(Finding(rel, ln.number, "path", span, "no such file or folder" + (f"; a file of that name is {there}" if there else ""),
                               f"write {there}" if there else "remove the claim or restore the path"))
    return out


def check_adrs(ctx: Ctx, rel: str, lines: list[Line]) -> list[Finding]:
    adrs = ctx.adrs
    if not adrs:
        return []
    out, in_adrs = [], matches(rel, ctx.cfg.get("adrs", ADR_GLOBS))
    for ln in lines:
        for raw in ADR_CITE.findall(ln.text):
            number = int(raw)
            cite = f"ADR-{raw}"
            if number not in adrs:
                out.append(Finding(rel, ln.number, "adr", cite, f"no ADR entry has that number; the highest is ADR-{max(adrs):04d}",
                                   "cite an ADR that exists or remove the claim"))
                continue
            status = adrs[number]
            if in_adrs or not re.match(r"superseded by", status, re.IGNORECASE) or re.search(r"\bstands\b|\bin its\b", status, re.IGNORECASE):
                continue
            if PAST.search(ln.text):
                continue
            now = re.search(r"ADR-(\d{2,4})", status)
            out.append(Finding(rel, ln.number, "adr", cite, f"its status is: {status}",
                               f"cite ADR-{now.group(1)}, which replaces it" if now else "cite the ADR that replaces it"))
    return out
