"""What a session loads before its first turn, in bytes and estimated tokens, per role and source, read from a config and no model."""

import glob
import json
import math
import os
import re
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

from agent_tools import VERSION, review
from tasks import profile_pin
from tasks.projects import ProjectError, load_project, projects_path

BYTES_PER_TOKEN = 4
KINDS = ("file", "skills", "rules", "command")
SHARED = "shared"
COMMAND_SECONDS = 30
IMPORT_DEPTH = 5
IMPORT = re.compile(r"(?<![\w@`])@((?:~|\.{1,2})?/?[\w.-]+(?:/[\w.-]+)*\.\w+)")
FENCE = re.compile(r"^\s*(```|~~~)")
CODE_SPAN = re.compile(r"`[^`\n]*`")


class ContextCostError(Exception):
    """The config cannot be used; the message names the fix."""


@dataclass(frozen=True)
class Line:
    name: str
    size: int | None
    reason: str = ""


def load_config(args) -> tuple[dict, Path, str]:
    """(the config object, the folder its relative paths start from, a label): --config's file, else the project's context_cost block."""
    if args.config:
        try:
            cfg = json.loads(Path(args.config).read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise ContextCostError(f"cannot read the config {args.config}: {exc}") from None
        return cfg, Path(args.root or "."), Path(args.config).name
    try:
        proj = load_project(args.project) if args.project else review.project(None)
        entry = json.loads(profile_pin.read_path(projects_path()).read_text(encoding="utf-8"))["projects"][proj.name]
    except (OSError, ValueError, KeyError, review.ReviewError, ProjectError) as exc:
        raise ContextCostError(f"cannot read the project's entry in projects.json: {exc}") from None
    block = entry.get("context_cost")
    if not isinstance(block, dict):
        raise ContextCostError(f"{proj.name} needs a context_cost block in projects.json or --config FILE: "
                               '{"roles": {"lane": [{"name": "agent doc", "kind": "file", "path": "AGENTS.md"}]}}')
    return block, Path(args.root) if args.root else proj.root, proj.name


def check_config(cfg) -> None:
    if not isinstance(cfg, dict) or not isinstance(cfg.get("roles"), dict) or not cfg["roles"]:
        raise ContextCostError('the config needs "roles": {"<role>": [sources]}')
    per = cfg.get("bytes_per_token", BYTES_PER_TOKEN)
    if not isinstance(per, (int, float)) or isinstance(per, bool) or per <= 0:
        raise ContextCostError('"bytes_per_token" is a number above 0')
    groups = {SHARED: cfg.get(SHARED, []), **cfg["roles"]}
    for role, sources in groups.items():
        if not isinstance(sources, list):
            raise ContextCostError(f'"{role}" is a list of sources')
        for source in sources:
            _check_source(role, source)


def _check_source(role: str, source) -> None:
    if not isinstance(source, dict) or not isinstance(source.get("name"), str) or not source["name"].strip():
        raise ContextCostError(f'{role}: each source is an object with a "name"')
    kind, name = source.get("kind"), source["name"]
    if kind not in KINDS:
        raise ContextCostError(f'{role}/{name}: "kind" is one of {", ".join(KINDS)}')
    key = {"file": "path", "skills": "glob", "rules": "glob", "command": "argv"}[kind]
    value = source.get(key)
    ok = (isinstance(value, list) and value and all(isinstance(v, str) for v in value)) if kind == "command" \
        else isinstance(value, str) and value.strip()
    if not ok:
        raise ContextCostError(f'{role}/{name}: a {kind} source needs "{key}"')


def _expand(raw: str, base: Path) -> Path:
    path = Path(os.path.expandvars(os.path.expanduser(raw)))
    return Path(os.path.normpath(path if path.is_absolute() else base / path))


def _imports(text: str) -> list[str]:
    found, fenced = [], False
    for line in text.splitlines():
        if FENCE.match(line):
            fenced = not fenced
        elif not fenced:
            found += IMPORT.findall(CODE_SPAN.sub("", line))
    return found


def _read_file(source: dict, base: Path, seen: set) -> list[Line]:
    start = _expand(source["path"], base)
    out = [Line(source["name"], *_size(start))] if start not in seen else []
    seen.add(start)
    if not (source.get("imports") and out and out[0].size is not None):
        return out
    pending = [(start, 1)]
    while pending:
        path, depth = pending.pop()
        if depth > IMPORT_DEPTH:
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except (OSError, ValueError):
            continue
        for target in _imports(text):
            found = _expand(target, path.parent)
            if found in seen or not found.is_file():
                continue
            seen.add(found)
            out.append(Line(f"{source['name']} @{target}", *_size(found)))
            pending.append((found, depth + 1))
    return out


def _size(path: Path) -> tuple[int | None, str]:
    try:
        return len(path.read_bytes()), ""
    except OSError as exc:
        return None, f"{path}: {exc.strerror or exc}"


def _frontmatter(text: str) -> dict:
    lines = text.lstrip("﻿").splitlines()
    if not lines or lines[0].strip() != "---":
        return {}
    fields: dict[str, list[str]] = {}
    key = ""
    for line in lines[1:]:
        if line.strip() == "---":
            break
        head = re.match(r"^([\w-]+):\s*(.*)$", line)
        if head and not line[0].isspace():
            key = head.group(1)
            fields[key] = [] if head.group(2) in (">", "|", ">-", "|-") else [head.group(2).strip("'\"")]
        elif key and line.strip():
            fields[key].append(line.strip())
    return {k: " ".join(v) for k, v in fields.items()}


def _glob(raw: str, base: Path) -> list[Path]:
    pattern = os.path.expandvars(os.path.expanduser(raw))
    pattern = pattern if os.path.isabs(pattern) else str(base / pattern)
    return sorted(Path(p) for p in glob.glob(pattern, recursive=True))


def _read_skills(source: dict, base: Path) -> list[Line]:
    pattern = os.path.expandvars(os.path.expanduser(source["glob"]))
    pattern = pattern if os.path.isabs(pattern) else str(base / pattern)
    files = sorted(Path(p) for p in glob.glob(pattern, recursive=True))
    if not files:
        return [Line(source["name"], None, f"no file matches {source['glob']}")]
    total, bad = 0, []
    for path in files:
        try:
            meta = _frontmatter(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            bad.append(f"{path}: {exc}")
            continue
        name = meta.get("name") or path.parent.name
        total += len(f"- {name}: {meta.get('description', '')}\n".encode("utf-8"))
    if bad:
        return [Line(source["name"], None, bad[0])]
    return [Line(f"{source['name']} ({len(files)} skills)", total)]


def _read_rules(source: dict, base: Path) -> list[Line]:
    files = _glob(source["glob"], base)
    if not files:
        return [Line(source["name"], None, f"no file matches {source['glob']}")]
    total, loaded = 0, 0
    for path in files:
        try:
            raw = path.read_bytes()
            scoped = "paths" in _frontmatter(raw.decode("utf-8"))
        except (OSError, ValueError) as exc:
            return [Line(source["name"], None, f"{path}: {exc}")]
        if not scoped:
            total, loaded = total + len(raw), loaded + 1
    return [Line(f"{source['name']} ({loaded} of {len(files)} load at start, the rest are path-scoped)", total)]


def _read_command(source: dict, base: Path) -> list[Line]:
    cwd = _expand(source["cwd"], base) if source.get("cwd") else base
    try:
        done = subprocess.run(source["argv"], cwd=cwd, capture_output=True, timeout=source.get("timeout", COMMAND_SECONDS))
    except (OSError, subprocess.SubprocessError) as exc:
        return [Line(source["name"], None, f"{source['argv'][0]}: {exc}")]
    if done.returncode:
        return [Line(source["name"], None, f"{source['argv'][0]} exited {done.returncode}")]
    return [Line(source["name"], len(done.stdout))]


def measure(cfg: dict, base: Path) -> dict[str, list[Line]]:
    """Each role's lines, biggest first: the shared sources, then the role's, a source read once per role."""
    reads = {"file": lambda s, seen: _read_file(s, base, seen), "skills": lambda s, seen: _read_skills(s, base),
             "rules": lambda s, seen: _read_rules(s, base),
             "command": lambda s, seen: _read_command(s, base)}
    out = {}
    for role, sources in cfg["roles"].items():
        seen: set = set()
        lines = [line for s in [*cfg.get(SHARED, []), *sources] for line in reads[s["kind"]](s, seen)]
        out[role] = sorted(lines, key=lambda x: (x.size is None, -(x.size or 0), x.name))
    return out


def tokens(size: int, per: float) -> int:
    return math.ceil(size / per)


def totals(lines: list[Line], per: float) -> dict:
    size = sum(x.size for x in lines if x.size is not None)
    return {"bytes": size, "tokens": tokens(size, per), "unread": sum(1 for x in lines if x.size is None)}


def _row(size: int, per: float, name: str) -> str:
    return f"  {size:>9,} B  {'~' + format(tokens(size, per), ','):>9} tok  {name}"


def describe(label: str, per: float, roles: dict[str, list[Line]]) -> list[str]:
    shown = f"{per:g}"
    out = [f"context before the first turn, {label}: estimate = bytes / {shown}, rounded up (not a tokenizer count)"]
    for role, lines in roles.items():
        out.append(f"{role}:")
        for x in lines:
            if x.size is None:
                out.append(f"  {'unread':>9}  {'':>12}  {x.name} ({x.reason})")
            else:
                out.append(_row(x.size, per, x.name))
        t = totals(lines, per)
        note = f"; {t['unread']} unread, not counted" if t["unread"] else ""
        out.append(_row(t["bytes"], per, f"total{note}"))
    return out


def payload(label: str, per: float, roles: dict[str, list[Line]]) -> dict:
    return {"version": VERSION, "source": label, "bytes_per_token": per,
            "roles": {role: {"sources": [{"name": x.name, "bytes": x.size, "tokens": None if x.size is None else tokens(x.size, per),
                                          "reason": x.reason} for x in lines], "total": totals(lines, per)}
                      for role, lines in roles.items()}}


def main(args) -> int:
    try:
        cfg, base, label = load_config(args)
        check_config(cfg)
        if args.role and args.role not in cfg["roles"]:
            raise ContextCostError(f"no role {args.role!r}: the config has {', '.join(cfg['roles'])}")
    except ContextCostError as exc:
        print(f"cannot measure the context: {exc}", file=sys.stderr)
        return 2
    per = cfg.get("bytes_per_token", BYTES_PER_TOKEN)
    roles = {r: lines for r, lines in measure(cfg, base).items() if not args.role or r == args.role}
    if args.json:
        print(json.dumps(payload(label, per, roles), indent=1))
    else:
        print("\n".join(describe(label, per, roles)))
    return 1 if any(x.size is None for lines in roles.values() for x in lines) else 0
