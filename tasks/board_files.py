"""A task's files as the board reads them: the posted diff, the denylist and quote sources."""

import json
from typing import TYPE_CHECKING, Dict, List, Optional

from llmorch import adjudication
from tasks import board_context, board_moves, board_split, kinds
from tasks.board_records import TaskError
from tasks.projects import Project, ProjectError

if TYPE_CHECKING:
    from tasks.board import Board


class _Sources:
    """The task's files as quote sources, read once per check."""

    def __init__(self, board: "Board", task: dict):
        self.board, self.task = board, task
        self.diff = board._diff_text(task)
        self.cache: Dict[str, Optional[str]] = {}

    def _text(self, path: str) -> Optional[str]:
        if path not in self.cache:
            proj = self.board._project(self.task["project"])
            hashes = self.task["claim"]["working_hashes"]
            if path in hashes:
                text, digest = proj.read_working(path)
                self.cache[path] = text if digest == hashes[path] else None
            else:
                self.cache[path] = proj.show(self.task["commit"], path)
        return self.cache[path]

    def check(self, target: dict) -> Optional[str]:
        """Why one of a checked item's quotes fails, or None; target is one of
        the kind's `checked`, its `what` the quote's field, and `changed`
        when it must be from a changed file."""
        what = target.get("what", "quote")
        listed = [f["path"] for f in self.task["claim"]["files"]]
        if target.get("changed"):
            listed = self.board._changed(self.task)
        name = target["file"].strip().replace("\\", "/")
        path = next((p for p in listed if p == name or name.endswith("/" + p)
                     or p.endswith("/" + name)), None)
        if path is None:
            return f"{target['file']!r} is not one of the task's " + (
                "changed files" if target.get("changed") else "files")
        try:
            text = self._text(path)
        except ProjectError as exc:
            return f"{path} could not be read: {exc}"
        if text is None:
            return f"{path} changed since the claim; its quotes cannot be checked"
        finding = {"claim": target["claim"], "file": path, "quote": target["quote"]}
        files = {path: text}
        outcome = adjudication.judge_file_finding(finding, adjudication.file_sources(files),
                                                  adjudication.file_hunk_spans(self.diff, files))
        if outcome == adjudication.QUOTE:
            outcome = self._removed(finding, path)
        if outcome == adjudication.HEDGE and target["hedge_ok"]:
            return None
        return {adjudication.KEPT: None,
                adjudication.QUOTE: f"the {what} is not in {path} at {self.task['commit'][:12]}",
                adjudication.HEDGE: f"the {target['field']} hedges",
                adjudication.LINK: f"the {target['field']} names only code outside the "
                                   f"changed part the {what} is from",
                }.get(outcome, "the item has no checkable content")

    def _removed(self, finding: dict, path: str) -> str:
        """judge_finding against the diff's own evidence for the file, so a quote of the lines a
        hunk removes, which the debate's evidence check reads (judge j32), is read here too and not
        rejected for missing from the file at the commit (board b31), and so is a short quote,
        which matches only a whole line the diff adds or removes; QUOTE when it is not there."""
        sources = {path: adjudication.evidence_sources(self.diff).get(path, [])}
        where = adjudication.quote_location(finding, sources)
        if where is None or not (adjudication.before_side(sources[path], where[1])
                                 or adjudication.short_quote(finding.get("quote", ""))):
            return adjudication.QUOTE
        return adjudication.judge_finding(finding, sources, adjudication.hunk_identifiers(self.diff),
                                          frozenset())


def _index_context(proj: Project, commit: str, diff_text: str,
                   files: List[str]) -> Optional[dict]:
    """A read's index context (board_context.context) when the project's
    index_reads switch is on: the files it adds and each name's sites."""
    if not proj.index_reads:
        return None
    found, names = board_context.context(proj, commit, diff_text, files,
                                         board_split.shower(proj, commit))
    return {"files": found, "names": names}


def _texts(value):
    """Every string of a value as written: each key and string leaf of its
    dicts and lists, never JSON-escaped, so a pattern with a backslash, a
    quote or a newline matches the text the owner listed."""
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for key, item in value.items():
            yield from _texts(key)
            yield from _texts(item)
    elif isinstance(value, (list, tuple)):
        for item in value:
            yield from _texts(item)


def _deny(proj: Project, value, what: str) -> None:
    texts = list(_texts(value))
    try:  # trap: the leaves alone miss a number leaf and a pattern across a key and its value
        texts.append(json.dumps(value, ensure_ascii=False, default=str))
    except (TypeError, ValueError):
        pass
    for pattern in proj.deny_patterns():
        if any(pattern.search(text) for text in texts):
            raise TaskError(f"{what} matches {proj.name}'s denylist; nothing was sent")


def _read_diff(proj: Project, base: str, head: str, whole: Optional[List[str]] = None,
               deleted: Optional[List[str]] = None, hunks: Optional[Dict[str, List[str]]] = None,
               first: Optional[List[str]] = None, moves: Optional[dict] = None):
    """(the diff's record fields, its text, the changed paths at head), the
    change to the whole files (and the deleted ones) alone when given, and
    of a file hunks names only those hunks, or ProjectError when the change
    is empty, over the kind's cap, or misses a whole or deleted file or a
    hunk; the files first names lead the text and the changed paths."""
    full = proj.resolve(base)
    text, changed, lines, files = proj.diff(full, head, whole and whole + (deleted or []))
    in_diff = changed
    sources = {line[len("rename from "):].strip() for f in board_context.file_diffs(text)
               for line in f.header if line.startswith("rename from ")}
    if moves:
        text = board_moves.reduce(text, moves, lambda p: proj.show(head, p))
        rows = board_split.file_lines(text)
        changed = [p for p in changed if p in {path for path, _, _ in rows}]
        lines, files = sum(n for _, n, _ in rows), len(rows)
    if hunks:
        text = board_context.keep_hunks(text, hunks)
        lines = sum(n for _, n, _ in board_split.file_lines(text))
    if not text.strip():
        raise ProjectError(f"no change from {full[:12]} to {head[:12]}")
    unchanged = [p for p in whole or [] if p not in in_diff]
    if unchanged:
        raise ProjectError(f"whole names files the change does not have at {head[:12]}: "
                           + ", ".join(unchanged))
    gone = {path for path, _, deleted_here in board_split.file_lines(text) if deleted_here}
    kept = [p for p in deleted or [] if p not in gone and p not in sources]
    if kept:
        raise ProjectError(f"deleted names files the change does not delete by {head[:12]}: "
                           + ", ".join(kept))
    if lines > kinds.MAX_DIFF_LINES or files > kinds.MAX_DIFF_FILES:
        raise ProjectError(f"the diff has {lines} changed lines in {files} files, over the "
                           f"cap of {kinds.MAX_DIFF_LINES} lines and {kinds.MAX_DIFF_FILES} "
                           "files: post it in parts")
    changed = [proj.check_path(p) for p in changed]
    if first:
        text = board_context.order_first(text, first)
        changed = [p for p in changed if p in first] + [p for p in changed if p not in first]
    out = {"base": full, "changed_lines": lines, "changed_files": files}
    if moves:
        out.update(moved=moves["blocks"], unmatched=moves["unmatched"])
    return out, text, changed
