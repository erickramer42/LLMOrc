"""The rules a project tells its agents, split from its agent doc and rules folder, each mapped to what enforces it."""

import hashlib
import importlib.util
import json
import re
import shlex
import shutil
import sys
from dataclasses import dataclass
from pathlib import Path

from agent_tools import VERSION, review
from agent_tools.logtext import shorten
from tasks import profile_pin
from tasks.projects import ProjectError, load_project, projects_path

PROSE = "prose"
CLASSES = ("deterministic", "cheap-reader", "full-read")
TEST = "test:"
BULLET = re.compile(r"^(\s*)(?:[-*+]|\d+[.)])\s+(\S.*)$")
SEPARATOR = re.compile(r"^\|[\s:|-]+\|?\s*$")
FENCE = re.compile(r"^\s*(```|~~~)")
INTERPRETERS = {"python", "python3", "py", "sh", "bash"}
SHOW_CHARS = 90


class RulesMapError(Exception):
    """The project's config or its map file cannot be used; the message names the fix."""


@dataclass(frozen=True)
class Rule:
    id: str
    file: str
    line: int
    text: str


@dataclass(frozen=True)
class Config:
    root: Path
    docs: tuple
    rules_dir: Path | None
    map_path: Path


@dataclass
class Row:
    rule: Rule
    state: str
    enforcer: str = ""
    reason: str = ""
    problem: str = ""
    kind: str = ""


def normalize(text: str) -> str:
    return " ".join(text.replace("*", "").replace("`", "").split()).casefold()


def rule_id(file: str, text: str) -> str:
    return f"{file}:{hashlib.sha1(normalize(text).encode('utf-8')).hexdigest()[:8]}"


def split(file: str, text: str) -> list[Rule]:
    """Each bullet and table row of a Markdown file, front matter, fences, headings and table headers left out."""
    lines = text.splitlines()
    start = 0
    if lines and lines[0].strip() == "---":
        end = next((i for i, line in enumerate(lines[1:], 1) if line.strip() == "---"), None)
        start = 0 if end is None else end + 1
    found: list[tuple[int, str]] = []
    fenced = in_bullet = False
    for number in range(start, len(lines)):
        line = lines[number]
        if FENCE.match(line):
            fenced = not fenced
            continue
        if fenced:
            continue
        bullet = BULLET.match(line)
        in_row = line.lstrip().startswith("|")
        if bullet:
            found.append((number + 1, bullet.group(2).strip()))
        elif in_row:
            nxt = lines[number + 1] if number + 1 < len(lines) else ""
            if not SEPARATOR.match(line) and not SEPARATOR.match(nxt):
                found.append((number + 1, line.strip()))
        elif in_bullet and line.strip() and line[0].isspace():
            at, joined = found[-1]
            found[-1] = (at, f"{joined} {line.strip()}")
        in_bullet = bool(bullet) or (in_bullet and bool(line.strip()) and line[0].isspace() and not in_row)
    seen: dict[str, Rule] = {}
    for at, body in found:
        rule = Rule(rule_id(file, body), file, at, body)
        seen.setdefault(rule.id, rule)
    return list(seen.values())


def config(proj) -> Config:
    """The project's rules_map block in projects.json: agent_doc, a path inside the root, and map, the map file's path."""
    try:
        entry = json.loads(profile_pin.read_path(projects_path()).read_text(encoding="utf-8"))["projects"][proj.name]
    except (OSError, ValueError, KeyError):
        raise RulesMapError(f"cannot read {proj.name}'s entry in projects.json") from None
    block = entry.get("rules_map")
    if not isinstance(block, dict) or set(block) - {"agent_doc", "map"} or not all(
            isinstance(block.get(k), str) and block[k].strip() for k in ("agent_doc", "map")):
        raise RulesMapError(f"{proj.name} needs a rules_map block in projects.json: "
                            '{"agent_doc": "<agent doc path>", "map": "<map file path>"}')
    return Config(root=proj.root, docs=(block["agent_doc"],), rules_dir=proj.rules,
                  map_path=proj.root / block["map"])


def sources(cfg: Config) -> list[Rule]:
    files = list(cfg.docs)
    if cfg.rules_dir is not None:
        folder = cfg.root / cfg.rules_dir
        if not folder.is_dir():
            raise RulesMapError(f"the rules folder {cfg.rules_dir.as_posix()} is missing under {cfg.root}")
        files += [f"{cfg.rules_dir.as_posix()}/{p.name}" for p in sorted(folder.glob("*.md"))]
    out: list[Rule] = []
    for rel in files:
        try:
            out += split(rel, (cfg.root / rel).read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError) as exc:
            raise RulesMapError(f"cannot read {rel}: {exc}") from None
    return out


def load_map(path: Path) -> dict:
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise RulesMapError(f"{path.name} is not JSON: {exc}") from None
    if not isinstance(data, dict):
        raise RulesMapError(f"{path.name} is one object of rule ids")
    return data


def missing_enforcer(enforcer: str, root: Path) -> str:
    """Why a command or test id no longer exists in the project, or an empty string when it does."""
    if enforcer.startswith(TEST):
        path, _, name = enforcer[len(TEST):].partition("::")
        file = root / path
        if not file.is_file():
            return f"{path} is gone"
        text = file.read_text(encoding="utf-8", errors="replace")
        for part in filter(None, name.split("::")):
            if not re.search(rf"\b{re.escape(part)}\b", text):
                return f"{part} is not in {path}"
        return ""
    try:
        segments = [s for s in re.split(r"&&|;", enforcer) if s.strip()]
        for segment in segments:
            problem = _command_missing(shlex.split(segment), root)
            if problem:
                return problem
    except ValueError:
        return "the command does not parse"
    return "" if segments else "the command is empty"


def _command_missing(tokens: list[str], root: Path) -> str:
    tokens = [t for t in tokens if not re.match(r"\w+=", t)]
    if not tokens:
        return "the command is empty"
    first, rest = tokens[0], tokens[1:]
    if first not in INTERPRETERS:
        return _path_missing(first, root, executable=True)
    while rest and rest[0].startswith("-"):
        flag = rest.pop(0)
        if flag == "-c":
            return ""
        if flag == "-m" and rest:
            return _module_missing(rest[0], root)
    return _path_missing(rest[0], root) if rest else ""


def _path_missing(token: str, root: Path, executable: bool = False) -> str:
    if "/" in token or "\\" in token or token.endswith((".py", ".sh", ".ps1")):
        return "" if (root / token).exists() else f"{token} is gone"
    return "" if not executable or shutil.which(token) else f"{token} is not installed"


def _module_missing(module: str, root: Path) -> str:
    path = root / module.replace(".", "/")
    if path.is_dir() or path.with_suffix(".py").is_file():
        return ""
    try:
        found = importlib.util.find_spec(module.split(".")[0]) is not None
    except (ImportError, ValueError):
        found = False
    return "" if found else f"module {module} is gone"


def rows(cfg: Config) -> tuple[list[Row], list[str]]:
    """Each rule's state (enforced, prose, unmapped, broken or unreasoned) and the map's ids no rule has."""
    mapped, out = load_map(cfg.map_path), []
    rules = sources(cfg)
    for rule in rules:
        entry = mapped.get(rule.id)
        if entry is None:
            out.append(Row(rule, "unmapped"))
            continue
        enforcer = entry.get("enforcer") if isinstance(entry, dict) else None
        if not isinstance(enforcer, str) or not enforcer.strip():
            out.append(Row(rule, "unmapped", problem="the entry has no enforcer"))
            continue
        reason = str(entry.get("reason") or "").strip()
        enforcer = enforcer.strip()
        if enforcer == PROSE:
            kind = str(entry.get("class") or "").strip()
            problem = f"class {kind!r} is none of {', '.join(CLASSES)}" if kind and kind not in CLASSES else ""
            out.append(Row(rule, "prose" if reason else "unreasoned", enforcer, reason, problem, kind))
            continue
        gone = missing_enforcer(enforcer, cfg.root)
        out.append(Row(rule, "broken" if gone else "enforced", enforcer, reason, gone))
    known = {r.id for r in rules}
    return out, sorted(set(mapped) - known)


def counts(found: list[Row], stale: list[str]) -> dict:
    keys = ("enforced", "prose", "unmapped", "unreasoned", "broken")
    held = [r for r in found if r.state in ("prose", "unreasoned")]
    by_class = {k: sum(r.kind == k for r in held) for k in CLASSES}
    by_class["unclassed"] = len(held) - sum(by_class.values())
    return {"rules": len(found), **{k: sum(r.state == k for r in found) for k in keys}, "stale": len(stale),
            "classes": by_class}


def fix_line(row: Row, map_name: str) -> str:
    where = f"{row.rule.file}:{row.rule.line} {row.rule.id.rsplit(':', 1)[1]}"
    if row.state == "unreasoned":
        return (f"{where}: prose with no reason: add a reason to {map_name} saying why no check can enforce it, "
                f"or name the check")
    detail = f" ({row.problem})" if row.problem else ""
    return (f"{where}: no entry{detail}: add \"{row.rule.id}\" to {map_name} with enforcer set to a check "
            f"command, test:<path>[::name] or prose with a reason")


def describe(cfg: Config, found: list[Row], stale: list[str], mode: str) -> list[str]:
    name = cfg.map_path.name
    lines = []
    if mode == "check":
        lines += [fix_line(r, name) for r in found if r.state in ("unmapped", "unreasoned")]
        lines += [f"note: {r.rule.id} enforcer {r.enforcer!r}: {r.problem}: update the entry" for r in found
                  if r.state == "broken"]
        lines += [f"note: {r.rule.id} {r.problem}: fix the entry" for r in found if r.problem and r.state != "broken"]
        lines += [f"note: {i} matches no rule: remove it from {name}" for i in stale]
    else:
        for r in found:
            what = r.enforcer if r.state in ("enforced", "prose", "unreasoned") else r.state.upper()
            flag = f"  <- {r.problem}" if r.state == "broken" else ""
            if r.state == "broken":
                what = f"BROKEN {r.enforcer}"
            lines.append(f"{r.rule.id}  {what}{flag}  | {shorten(r.rule.text, SHOW_CHARS)}")
        lines += [f"{i}  STALE (no rule has this id)" for i in stale]
    c = counts(found, stale)
    lines.append(f"{c['rules']} rules: {c['enforced']} enforced, {c['prose']} prose, {c['unmapped']} unmapped, "
                 f"{c['unreasoned']} prose without a reason, {c['broken']} broken, {c['stale']} stale")
    k = c["classes"]
    lines.append(f"prose by class: {k['deterministic']} deterministic, {k['cheap-reader']} cheap-reader, "
                 f"{k['full-read']} full-read, {k['unclassed']} unclassed")
    return lines


def failed(found: list[Row]) -> bool:
    return any(r.state in ("unmapped", "unreasoned") for r in found)


def main(args) -> int:
    try:
        proj = load_project(args.project) if args.project else review.project(None)
        cfg = config(proj)
        found, stale = rows(cfg)
    except (RulesMapError, review.ReviewError, ProjectError) as exc:
        print(f"cannot map the rules: {exc}", file=sys.stderr)
        return 2
    code = 1 if args.action == "check" and failed(found) else 0
    if args.json:
        payload = {"version": VERSION, "project": proj.name, "map": str(cfg.map_path), "counts": counts(found, stale),
                   "rules": [{"id": r.rule.id, "file": r.rule.file, "line": r.rule.line, "text": r.rule.text,
                              "state": r.state, "enforcer": r.enforcer, "reason": r.reason, "problem": r.problem,
                              "class": r.kind}
                             for r in found], "stale": stale}
        print(json.dumps(payload, indent=1))
        return code
    print("\n".join(describe(cfg, found, stale, args.action)))
    return code
