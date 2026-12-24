"""Settled comments (ADR-0094): a pull request comment that names a blocker and how it is settled, checked against the code and kept per pull request and head; reads git through the project, GitHub only through pr_github's client."""

import json
import re
from pathlib import Path
from typing import List, Optional, Tuple

from llmorch import adjudication
from tasks import pr_hand_check, pr_rules
from tasks.board import DONE, Board, _now
from tasks.pr_answers import resolve_path, tree_paths
from tasks.pr_github import GitHub
from tasks.projects import Project, ProjectError, relative_path
from tasks.quotes import quote_lines

SETTLED = re.compile(r"settled\s+(?P<file>[^\s:]+):(?P<line>\d+):\s+(?P<form>fixed|test|rule|accepted)"
                     r"(?:\s+(?P<arg>\S+))?")
SHA = re.compile(r"[0-9a-f]{7,40}")
TEST = re.compile(r"(?P<file>[^\s:#]+):(?P<line>\d+)")
RULE = re.compile(r"(?P<file>[^\s#]+)#(?P<anchor>\S+)")
HEADING = re.compile(r"#{1,6}\s+(?P<text>.+?)\s*#*\s*$")
CITE_KEYS = ("file", "quote")
STANDING = ("file", "quote", "claim")


def path(board: Board, repo: str, number: int, head: str) -> Path:
    name = f"{repo.replace('/', '__')}_pr{number}_{head[:12]}.settled.json"
    return board.dir.parent / "pr_reviews" / name


def parse(comment: dict) -> List[dict]:
    """Each line of the comment that is a settled line, as {comment, author,
    file, line, form, arg}; a line of another shape is none."""
    out = []
    for raw in comment["text"].splitlines():
        m = SETTLED.fullmatch(raw.strip().strip("`").strip())
        if m:
            out.append({"comment": comment["id"], "author": comment["author"], "file": m["file"],
                        "line": int(m["line"]), "form": m["form"], "arg": m["arg"] or ""})
    return out


def _slug(heading: str) -> str:
    return re.sub(r"[^\w\- ]", "", heading.lower()).strip().replace(" ", "-")


def _heading(line: str) -> Optional[str]:
    m = HEADING.fullmatch(line)
    return _slug(m["text"]) if m else None


def _same_file(row: dict, blocker: dict) -> bool:
    return row["file"] == blocker["file"] or blocker["file"].endswith("/" + row["file"])


def _spans(proj: Project, commit: str, blocker: dict) -> Optional[set]:
    """The lines the blocker's quote spans at commit, none when git lists the
    file as absent there, None when git cannot read it: an unread file is never
    a quote gone."""
    try:
        return quote_lines(proj.show(commit, blocker["file"]), blocker["quote"])
    except ProjectError:
        pass
    try:
        listed = proj.git("ls-tree", "--name-only", commit, "--", blocker["file"])
    except ProjectError:
        return None
    return None if listed.strip() else set()


def _named_paths(proj: Project, commit: str, name: str) -> Optional[List[str]]:
    """The files at commit a read's quote of the named file could come from,
    matched as the board matches a quote's file (board_files): the name, a
    path the name ends with or a path ending with it; None when git cannot
    list the tree."""
    name = name.strip().replace("\\", "/")
    try:
        tree = proj.git("ls-tree", "-r", "-z", "--name-only", commit).split("\0")
    except ProjectError:
        return None
    return [p for p in tree if p and (p == name or name.endswith("/" + p) or p.endswith("/" + name))]


def _held(proj: Project, commit: str, blocker: dict) -> Optional[bool]:
    """Whether the blocker's quote is still at commit in a file its name
    could mean: by its whole lines (quote_lines) or by the matcher the board
    admits a read's quote with (adjudication.quote_location over the whole
    file), so a line that only gains a trailing comment still holds it; None
    when git cannot read a file it could be in: an unread file is never a
    quote gone."""
    paths = _named_paths(proj, commit, blocker["file"])
    if paths is None:
        return None
    for name in paths:
        try:
            text = proj.show(commit, name)
        except ProjectError:
            return None
        found = adjudication.quote_location({"file": name, "quote": blocker["quote"]},
                                            adjudication.file_sources({name: text}))
        if quote_lines(text, blocker["quote"]) or found:
            return True
    return False


def _fixed(proj: Project, record: dict, row: dict, blocker: dict) -> Tuple[bool, dict, str]:
    """The blocker's lines at the fix's parent hold the line, and the quote is
    gone or changed at the fix, a commit of the pull request, and at the head,
    so a later commit that puts the quote back undoes the fix; gone means
    neither whole lines nor the board's own quote matcher find it (_held), so
    a quote the board still admits never settles; a commit git cannot read
    the file at settles nothing."""
    if not SHA.fullmatch(row["arg"]):
        return True, {}, "fixed takes a commit id"
    try:
        commits = proj.git("rev-list", f"{record['base']}..{record['head']}").split()
    except ProjectError:
        return True, {}, "git cannot list the pull request's commits"
    sha = [c for c in commits if c.startswith(row["arg"])]
    if len(sha) != 1:
        return True, {}, f"{row['arg']} is not one commit of this pull request"
    before = _spans(proj, sha[0] + "^", blocker)
    if before is None:
        return True, {}, f"git cannot read {blocker['file']} before {sha[0][:12]}"
    if row["line"] not in before:
        return False, {}, f"line {row['line']} is not in the quoted lines before {sha[0][:12]}"
    for commit, where in ((sha[0], "still at"), (record["head"], "back at the head")):
        at = _held(proj, commit, blocker)
        if at is None:
            return True, {}, f"git cannot read {blocker['file']} at {commit[:12]}"
        if at:
            return True, {}, f"the quoted lines are {where} {commit[:12]}"
    return True, {"file": blocker["file"], "quote": "",
                  "reason": f"fixed at {sha[0][:12]}: the quoted lines are gone or changed"}, ""


def _test(proj: Project, record: dict, row: dict) -> Tuple[dict, str]:
    head = record["head"]
    m = TEST.fullmatch(row["arg"])
    name = resolve_path(m["file"], tree_paths(proj, head, {})) if m else None
    if not name:
        return {}, "test takes file:line of a file at the head"
    try:
        lines = proj.show(head, name).splitlines()
    except ProjectError:
        return {}, f"{name} cannot be read at the head"
    n = int(m["line"])
    if not pr_rules.matches(name, proj.test_paths):
        return {}, f"{name} is not under the project's test paths"
    if not 1 <= n <= len(lines) or not lines[n - 1].strip():
        return {}, f"{name} has no code at line {n}"
    try:
        added = pr_rules.touched(proj, record["base"], head).get(name, set())
    except ProjectError:
        return {}, "git cannot diff the pull request"
    if n not in added:
        return {}, f"{name}:{n} is not a line the pull request adds or changes"
    return {"file": name, "quote": lines[n - 1], "reason": f"test at {name}:{n} exists"}, ""


def _rule_text(proj: Project, head: str, name: str) -> Optional[str]:
    try:
        name = proj.check_path(name)
        return proj.show(head, name) if proj.tracked(head, name) else proj.read_working(name)[0]
    except (ProjectError, OSError):
        return None


def _names(proj: Project, rule: str, text: str, blocker: dict) -> bool:
    folder = blocker["file"].rpartition("/")[0]
    return (rule in proj.matching_rules([blocker["file"]]) or blocker["file"] in text
            or bool(folder) and folder + "/" in text)


def _rule(proj: Project, head: str, row: dict, blocker: dict) -> Tuple[dict, str]:
    m = RULE.fullmatch(row["arg"])
    text = _rule_text(proj, head, m["file"]) if m else None
    if text is None:
        return {}, "rule takes path#anchor of a file in the project"
    name = relative_path(m["file"])
    found = [line for line in text.splitlines()
             if _heading(line) == m["anchor"].lower()]
    if not found:
        return {}, f"{name} has no heading for #{m['anchor']}"
    if not _names(proj, name, text, blocker):
        return {}, f"{name} names neither {blocker['file']} nor an area holding it"
    return {"file": name, "quote": found[0], "rule": name,
            "reason": f"rule {name}#{m['anchor']} names {blocker['file']}"}, ""


def verify(proj: Project, record: dict, row: dict, blocker: dict) -> Tuple[bool, dict, str]:
    """(whether the row names the blocker, the evidence that settles it as
    {file, quote, reason}, why none): each form settles only when code verifies it."""
    if not _same_file(row, blocker):
        return False, {}, ""
    if row["form"] == "fixed":
        return _fixed(proj, record, row, blocker)
    if row["line"] not in (_spans(proj, record["head"], blocker) or set()):
        return False, {}, ""
    if row["form"] == "test":
        return (True, *_test(proj, record, row))
    if row["form"] == "rule":
        return (True, *_rule(proj, record["head"], row, blocker))
    if row["arg"] or not proj.owner or row["author"].lower() != proj.owner.lower():
        return True, {}, "accepted takes no argument and only the owner's account settles it"
    return True, {"file": f"comment {row['comment']}", "quote": "",
                  "reason": f"accepted by {row['author']}"}, ""


def settle(board: Board, proj: Project, gh: GitHub, pull: dict, record: dict,
           view: dict) -> List[dict]:
    """Reads the comments of the pull request's author and the project's owner
    and keeps each settled line at the record's head, a comment that settled
    a blocker at another head not again (it carries, below): settled with its
    evidence, or unverified with why. A blocker a verified line names is
    recorded as refuted in the head's hand check (pr_hand_check.settle) and so
    kept as a concern; a read that is not done, or holds no blocker, settles nothing."""
    blockers = (view.get("result") or {}).get("blockers") or []
    if view["state"] != DONE or not blockers:
        return []
    logins = [x for x in (pull.get("author"), proj.owner) if x]
    kept = {r["comment"] for d in _other_heads(board, record["repo"], record["pr"], record["head"])
            for r in d["rows"] if r["status"] == "settled"}
    rows = [r for c in gh.comments(record["pr"], logins) if c["id"] not in kept
            for r in parse(c)] if logins else []
    out = []
    for row in rows:
        named = []
        for b in blockers:
            hit, evidence, why = verify(proj, record, row, b)
            if hit:
                named.append((b, evidence, why))
        settled = [n for n in named if n[1]]
        shown = settled or named[:1] or [(None, {}, "no blocker held at that line")]
        for b, evidence, why in shown:
            out.append({**row, "status": "settled" if evidence else "unverified",
                        "why": why or evidence.get("reason", ""),
                        "blocker": {k: b[k] for k in pr_hand_check.HELD_KEYS} if b else None,
                        "evidence": evidence or None})
            if evidence:
                pr_hand_check.settle(board, record["repo"], record, b,
                                     {**{k: evidence[k] for k in CITE_KEYS},
                                      "reason": evidence["reason"], "settled": row["comment"]},
                                     pr_hand_check.HAND if row["form"] == "accepted" else pr_hand_check.SETTLED)
    if out:
        where = path(board, record["repo"], record["pr"], record["head"])
        where.parent.mkdir(parents=True, exist_ok=True)
        where.write_text(json.dumps({"repo": record["repo"], "pr": record["pr"],
                                     "head": record["head"], "recorded_utc": _now(), "rows": out},
                                    indent=2, ensure_ascii=False), encoding="utf-8")
    return out


def _other_heads(board: Board, repo: str, number: int, head: str) -> List[dict]:
    """The settled records of the pull request's other heads, oldest first."""
    folder = board.dir.parent / "pr_reviews"
    stem = f"{repo.replace('/', '__')}_pr{number}_"
    files = sorted(folder.glob(f"{stem}*.settled.json")) if folder.is_dir() else []
    data = [json.loads(f.read_text(encoding="utf-8")) for f in files]
    return sorted((d for d in data if d["head"] != head), key=lambda d: d["recorded_utc"])


def carried(board: Board, repo: str, number: int, head: str) -> dict:
    """settled_before: each blocker a verified line settled at another head of
    the pull request, as its standing keys with that head, how, by_hand
    (the owner's accepted line; an author's settled line is no person's) and the lines cited, oldest first."""
    out: List[dict] = []
    for data in _other_heads(board, repo, number, head):
        for row in data["rows"]:
            ev = row.get("evidence")
            if row["status"] != "settled" or not row.get("blocker"):
                continue
            out.append({"severity": "blocker", **{k: row["blocker"][k] for k in STANDING},
                        "head": data["head"], "how": row["why"], "by_hand": row["form"] == "accepted",
                        "settled": row["comment"], "form": row["form"],
                        "cites": [{k: ev[k] for k in CITE_KEYS}] if ev["quote"].strip() else [],
                        **({"rule": ev["rule"]} if ev.get("rule") else {})})
    return {"settled_before": out} if out else {}


def rule_files(proj: Project, record: dict) -> List[str]:
    """The rule files a settled rule line cited, those tracked at the record's
    head, so the reader's context holds what a rule settles (ADR-0094)."""
    names = dict.fromkeys(s["rule"] for s in record.get("settled_before") or [] if s.get("rule"))
    return [n for n in names if proj.tracked(record["head"], n)]
