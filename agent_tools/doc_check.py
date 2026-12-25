"""Claims in a project's committed docs that no longer match its code or records: each with its place, what is true now and the fix."""

import json
import re
import subprocess
import sys
from pathlib import Path

from agent_tools import VERSION
from agent_tools.doc_claims import Ctx, Finding, check_adrs, check_links, check_paths, doc_lines, matches
from agent_tools.doc_sources import check_commands, check_counts, check_symbols, check_versions
from tasks import profile_pin
from tasks.projects import ProjectError, load_project, projects_path

KEYS = {"docs", "records", "adrs", "versions", "counts", "constants"}
LIVE_CHECKS = (check_paths, check_commands, check_symbols, check_versions, check_counts)
ALWAYS_CHECKS = (check_links, check_adrs)


class DocCheckError(Exception):
    """The project's config or checkout cannot be read; the message names the fix."""


def _version_ok(entry) -> bool:
    return isinstance(entry, dict) and isinstance(entry.get("name"), str) and isinstance(entry.get("file"), str)


def _heading_ok(entry) -> bool:
    try:
        re.compile(entry["pattern"])
    except (KeyError, TypeError, re.error):
        return False
    return isinstance(entry.get("paths"), list)


def _count_ok(entry) -> bool:
    if not (isinstance(entry, dict) and isinstance(entry.get("label"), str)):
        return False
    if entry.get("count") == "files":
        return isinstance(entry.get("paths"), list)
    if entry.get("count") == "headings":
        return _heading_ok(entry)
    return isinstance(entry.get("dir"), str)


def config(name: str) -> dict:
    try:
        entry = json.loads(profile_pin.read_path(projects_path()).read_text(encoding="utf-8"))["projects"][name]
    except (OSError, ValueError, KeyError):
        raise DocCheckError(f"cannot read {name}'s entry in projects.json") from None
    block = entry.get("doc_check", {})
    bad = set(block) - KEYS if isinstance(block, dict) else KEYS
    if bad or not isinstance(block, dict):
        raise DocCheckError(f"{name}'s doc_check block takes only {', '.join(sorted(KEYS))}")
    for key in ("docs", "records", "adrs"):
        globs = block.get(key, [])
        if not (isinstance(globs, list) and all(isinstance(g, str) for g in globs)):
            raise DocCheckError(f"{name}'s doc_check.{key} is a list of globs")
    if not isinstance(block.get("constants", False), bool):
        raise DocCheckError(f"{name}'s doc_check.constants is true or false")
    versions, counts = block.get("versions", []), block.get("counts", [])
    if not (isinstance(versions, list) and all(_version_ok(v) for v in versions)):
        raise DocCheckError(f"{name}'s doc_check.versions entries are {{\"name\", \"file\", optional \"pattern\"}}")
    if not (isinstance(counts, list) and all(_count_ok(c) for c in counts)):
        raise DocCheckError(f"{name}'s doc_check.counts entries are {{\"label\", \"dir\"}} (tests unittest discovers) "
                            f"or {{\"label\", \"count\": \"files\", \"paths\"}} "
                            f"or {{\"label\", \"count\": \"headings\", \"paths\", \"pattern\"}} (a regex for a heading line)")
    return block


def tracked_files(root: Path) -> list[str]:
    done = subprocess.run(["git", "-C", str(root), "ls-files", "-z"], capture_output=True, check=False)
    if done.returncode != 0:
        raise DocCheckError(f"{root} is not a git checkout")
    return [p for p in done.stdout.decode("utf-8", "replace").split("\0") if p and (root / p).is_file()]


def docs_of(ctx: Ctx, only: list[str]) -> list[str]:
    globs = ctx.cfg.get("docs") or ["*.md", "**/*.md"]
    found = [p for p in ctx.tracked if p.endswith(".md") and matches(p, globs)]
    if only:
        wanted = {Path(o).as_posix().lstrip("./") for o in only}
        found = [p for p in found if p in wanted or any(p.startswith(w.rstrip("/") + "/") for w in wanted)]
    return found


def check(ctx: Ctx, only: list[str]) -> list[Finding]:
    out: list[Finding] = []
    for rel in docs_of(ctx, only):
        lines = doc_lines(ctx.read(rel))
        checks = ALWAYS_CHECKS if ctx.is_record(rel) else ALWAYS_CHECKS + LIVE_CHECKS
        for run in checks:
            out += run(ctx, rel, lines)
    return sorted(out, key=lambda f: (f.file, f.line, f.kind, f.claim))


def line_of(found: Finding) -> str:
    return f"{found.file}:{found.line}: {found.kind}: `{found.claim}` | now: {found.now} | fix: {found.fix}"


def counts(found: list[Finding]) -> dict:
    out = {"findings": len(found)}
    for f in found:
        out[f.kind] = out.get(f.kind, 0) + 1
    return out


def summary(found: list[Finding], docs: int) -> str:
    kinds = counts(found)
    kinds.pop("findings")
    detail = ", ".join(f"{n} {k}" for k, n in sorted(kinds.items()))
    return f"{len(found)} findings in {docs} docs" + (f": {detail}" if detail else "")


def resolve(args):
    try:
        if args.project:
            proj = load_project(args.project)
        else:
            here = Path(args.root).resolve() if args.root else Path.cwd().resolve()
            entries = json.loads(profile_pin.read_path(projects_path()).read_text(encoding="utf-8")).get("projects", {})
            names = [n for n, e in entries.items() if isinstance(e, dict) and e.get("root") and load_project(n).root == here]
            if len(names) != 1:
                raise DocCheckError("no project's root is this directory: pass --project")
            proj = load_project(names[0])
    except (ProjectError, OSError, ValueError) as exc:
        raise DocCheckError(str(exc)) from None
    return proj


def main(args) -> int:
    try:
        proj = resolve(args)
        root = Path(args.root).resolve() if args.root else proj.root
        ctx = Ctx(root, tracked_files(root), config(proj.name))
        found = check(ctx, args.paths)
        total = len(docs_of(ctx, args.paths))
    except DocCheckError as exc:
        print(f"cannot check the docs: {exc}", file=sys.stderr)
        return 2
    if args.json:
        payload = {"version": VERSION, "project": proj.name, "docs": total, "counts": counts(found),
                   "findings": [f.__dict__ for f in found]}
        print(json.dumps(payload, indent=1))
    else:
        print("\n".join([*map(line_of, found), summary(found, total)]))
    return 1 if found else 0
