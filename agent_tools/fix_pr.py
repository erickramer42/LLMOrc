"""A pull request's fix-pr inputs: its pr-actions item, review record, CI, merge with the trunk, waivers and tests, read only (ADR-0058)."""

import fnmatch
import json
import re
from dataclasses import dataclass, field
from pathlib import Path

from agent_tools import affected, ci, conflicts, review, where
from tasks import pr_actions
from tasks.board import Board

KEYS = {"trunk": str, "append_only": list, "generated": dict, "format": dict, "flakes": str,
        "autofix": list, "gate": dict}
MARKER_SIZE = 15
OPEN, BASE, SPLIT, CLOSE = "<" * MARKER_SIZE, "|" * MARKER_SIZE, "=" * MARKER_SIZE, ">" * MARKER_SIZE
DAY = r"\d{4}-\d{2}-\d{2}"
WAIVER = re.compile(rf"^(?P<name>\S+)\s+(?:{DAY}\s+)?(?P<until>{DAY})\s+(?P<id>(?!{DAY}(?:\s|$))\S.*?)\s*$")


class FixPrError(Exception):
    """The config, gh, git or the records cannot answer; the message says why."""


@dataclass
class Hunk:
    head: list[str] = field(default_factory=list)
    base: list[str] = field(default_factory=list)
    onto: list[str] = field(default_factory=list)


@dataclass
class Facts:
    pr: int
    head: str
    branch: str
    mergeable: str
    action: dict | None
    record: dict | None
    ci: ci.Report
    merge: conflicts.Answer
    hunks: dict
    texts: dict
    deleted_diffs: dict
    tests: affected.Answer
    waivers: dict
    files_at_head: dict
    title: str = ""
    head_repo: str = ""


def config_path(project: str, given: str | None = None) -> Path:
    return Path(given) if given else Path(__file__).resolve().parent.parent / "profiles" / project / "fix_pr.json"


def load_config(project: str, given: str | None = None) -> dict:
    path = config_path(project, given)
    try:
        cfg = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise FixPrError(f"cannot read the fix-pr config {path}: {exc}") from None
    wrong = [k for k, kind in KEYS.items() if not isinstance(cfg.get(k), kind)]
    if wrong:
        raise FixPrError(f"the fix-pr config {path} lacks or mistypes: {', '.join(wrong)}")
    if not all(isinstance(e, dict) and e.get("test") and e.get("command") for e in cfg["autofix"]):
        raise FixPrError(f"each autofix entry in {path} needs a test and a command")
    if not {"tests", "build_only"} <= set(cfg["gate"]):
        raise FixPrError(f"the gate in {path} needs tests and build_only commands")
    return cfg


def split_hunks(text: str) -> list[Hunk]:
    """The conflict hunks of git merge-file --diff3 output written with MARKER_SIZE markers."""
    out, cur, part = [], None, None
    for line in text.splitlines():
        if line.startswith(OPEN):
            cur = Hunk()
            part = cur.head
        elif cur is not None and line.startswith(BASE):
            part = cur.base
        elif cur is not None and line == SPLIT:
            part = cur.onto
        elif cur is not None and line.startswith(CLOSE):
            out.append(cur)
            cur = None
        elif cur is not None:
            part.append(line)
    return out


def waivers(text: str | None) -> dict:
    """{test name: (waived until YYYY-MM-DD, waiver id)} from a known-flakes list: lines of case,
    added, expiry, note (the id is the whole note) or of case, until, id."""
    found = (WAIVER.match(line) for line in (text or "").splitlines())
    return {m["name"]: (m["until"], m["id"]) for m in found if m}


def _git(repo: str, args: list, ok=(0,)) -> bytes:
    out = where._git(repo, args)
    if out.returncode not in ok:
        detail = out.stderr.decode("utf-8", "replace").strip()
        raise FixPrError(f"git {args[0]} failed: {detail[:300] or out.returncode}")
    return out.stdout


def _show(repo: str, commit: str, path: str) -> str | None:
    out = where._git(repo, ["show", f"{commit}:{path}"])
    return out.stdout.decode("utf-8", "replace") if out.returncode == 0 else None


def _blob(repo: str, sha: str | None) -> str | None:
    return _git(repo, ["cat-file", "blob", sha]).decode("utf-8", "replace") if sha else None


def _hunks(repo: str, item: conflicts.Conflict) -> list[Hunk] | None:
    stages = item.stages
    if "content" not in item.kinds or not all(s in stages for s in (1, 2, 3)):
        return None
    text = _git(repo, ["merge-file", "-p", "--diff3", "-q", f"--marker-size={MARKER_SIZE}",
                       "--object-id", stages[2], stages[1], stages[3]], ok=range(0, 128))
    return split_hunks(text.decode("utf-8", "replace"))


def whole_file(path: str, cfg: dict) -> bool:
    """A file whose rules read it whole: a changelog, an append-only list or a generated file."""
    return (conflicts.is_changelog(path) or path in cfg["generated"]
            or any(fnmatch.fnmatch(path, g) for g in cfg["append_only"]))


def _merge_inputs(repo: str, answer: conflicts.Answer, cfg: dict) -> tuple[dict, dict, dict]:
    hunks, texts, diffs = {}, {}, {}
    for item in answer.conflicts:
        hunks[item.path] = _hunks(repo, item)
        if whole_file(item.path, cfg):
            texts[item.path] = tuple(_blob(repo, item.stages.get(s)) for s in (1, 2, 3))
        if 2 in item.stages and 3 not in item.stages and answer.base:
            diffs[item.path] = len(_git(repo, ["diff", answer.base, answer.head.commit, "--",
                                               item.path]))
    return hunks, texts, diffs


def action_item(records: Path, project: str, number: int) -> dict | None:
    actions = pr_actions.read(pr_actions.path(Board(records / "tasks"), project)) or {}
    return next((i for i in actions.get("items") or []
                 if i.get("what") == "pull" and i.get("pr") == number), None)


def _review_files(repo: str, head: str, record: dict | None) -> dict:
    body = ((record or {}).get("review") or {}).get("body") or ""
    paths = dict.fromkeys(m[1] for m in re.finditer(r"^- `([^`:]+)", body, re.M))
    return {p: _show(repo, head, p) for p in paths}


def gather(gh: ci.Gh, cfg: dict, proj, number: int, records: Path) -> Facts:
    """Every fact the plan reads: gh GET only, git objects fetched with no ref written."""
    pull = gh.json(f"pulls/{int(number)}") or {}
    if pull.get("state") != "open":
        raise FixPrError(f"#{number} is not open ({pull.get('state') or 'no answer'})")
    repo = str(proj.root)
    try:
        head_sha, onto_sha = conflicts.fetch_pull(repo, number, cfg["trunk"])
        answer = conflicts.dry_run(repo, conflicts.Side(f"#{number}", head_sha),
                                   conflicts.Side(cfg["trunk"], onto_sha))
        tests = affected.find(repo, f"{answer.base}..{head_sha}")
    except (conflicts.ConflictsError, affected.AffectedError, where.WhereError) as exc:
        raise FixPrError(str(exc)) from None
    hunks, texts, diffs = _merge_inputs(repo, answer, cfg)
    posted = review.posted(proj.github, number, records / "pr_reviews")
    record = posted[-1] if posted else None
    return Facts(number, head_sha, (pull.get("head") or {}).get("ref") or "?",
                 pull.get("mergeable_state") or "unknown", action_item(records, proj.name, number),
                 record, ci.report(gh, number), answer, hunks, texts, diffs, tests,
                 waivers(_show(repo, head_sha, cfg["flakes"])),
                 _review_files(repo, head_sha, record), pull.get("title") or "",
                 ((pull.get("head") or {}).get("repo") or {}).get("full_name") or "")
