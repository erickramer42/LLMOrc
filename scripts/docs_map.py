#!/usr/bin/env python3
"""The docs map: which doc each command-line surface is described in, and the baseline of what no doc names yet."""
import importlib.util
import json
import os
import re
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
MAP = HERE / "docs_map.json"
BASELINE = HERE / "docs_gaps_baseline.txt"
README = ROOT / "README.md"
FAMILY_MIN = 5
WAIVER = re.compile(r"^\s*Docs:\s*none\s*\((?P<why>[^)]*\S[^)]*)\)\s*$", re.MULTILINE)
NOT_USER_DOCS = ("docs/decisions/", "docs/fixtures/", "plugin/skills/", "plugin/output-styles/", "third_party/")
SURFACE_PATH = re.compile(r"(?:(?:agent_tools|tasks|mcp_server)/)?[^/]+\.py")
SURFACE_MARK = re.compile(r"\.add_parser\(|ArgumentParser\(")
CLIS = {"agent_tools": 1, "tasks": 2}
FIX = "scripts/docs_map.py gaps"
HINT = ("update the doc in the same pull request, or say why none is needed with a line "
        "`Docs: none (<why>)` in the pull request body")


def load_module(name):
    spec = importlib.util.spec_from_file_location(name, HERE / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def read(path):
    return Path(path).read_text(encoding="utf-8")


def git_lines(*args):
    out = subprocess.run(["git", "-C", str(ROOT), *args], stdout=subprocess.PIPE, check=True).stdout
    return [p for p in out.decode("utf-8", "surrogateescape").split("\0") if p]


def tracked():
    return git_lines("ls-files", "-z")


def pattern_regex(pattern):
    parts = re.split(r"(\*\*|\*)", pattern)
    return re.compile("".join({"**": ".*", "*": "[^/]*"}.get(p) or re.escape(p) for p in parts))


def matches(path, patterns):
    return any(pattern_regex(p).fullmatch(path) for p in patterns)


def slug(heading):
    text = re.sub(r"[`*_\[\]]", "", heading.strip().lower())
    return re.sub(r"[^\w\- ]", "", text).replace(" ", "-")


def anchors(text):
    found, fenced = set(), False
    for line in text.splitlines():
        if line.startswith("```"):
            fenced = not fenced
        elif not fenced and re.match(r"#{1,6} ", line):
            found.add(slug(line.lstrip("#")))
    return found


def load_map(path=MAP):
    return json.loads(read(path))["entries"]


def lint_entries(entries, files, anchors_of):
    fails = []
    for i, entry in enumerate(entries):
        if not entry.get("paths") or not entry.get("docs"):
            fails.append(f"entry {i}: needs paths and docs")
        for pattern in entry.get("paths", []):
            if not any(matches(f, [pattern]) for f in files):
                fails.append(f"entry {i}: {pattern} matches no tracked file: fix or drop it")
        for target in entry.get("docs", []):
            doc, _, anchor = target.partition("#")
            if doc not in files:
                fails.append(f"entry {i}: {doc} is no tracked file")
            elif anchor and anchor not in anchors_of(doc):
                fails.append(f"entry {i}: {doc} has no heading #{anchor}")
    return fails


def lint_coverage(entries, surface_files):
    return [f"{p} defines a command line and is in no entry's paths: map it to its doc"
            for p in surface_files if not any(matches(p, e.get("paths", [])) for e in entries)]


def surface_files(files, text_of):
    return [p for p in files if SURFACE_PATH.fullmatch(p) and SURFACE_MARK.search(text_of(p))]


def load_readme_map(path=MAP):
    return json.loads(read(path)).get("readme", [])


def lint_readme_entries(entries, files, text):
    fails, low = [], text.lower()
    for i, entry in enumerate(entries):
        name, paths, words = entry.get("subsystem") or f"entry {i}", entry.get("paths"), entry.get("words")
        if not paths or not (words or entry.get("why")):
            fails.append(f"readme {name}: needs paths and words the README names, or a why it names none")
        elif not any(matches(f, paths) for f in files):
            fails.append(f"readme {name}: {', '.join(paths)} matches no tracked file: fix or drop the entry")
        elif words and not any(w.lower() in low for w in words):
            fails.append(f"readme {name}: README.md names none of {', '.join(words)}: name it in the Highlights, "
                         "How it works or Where to look block, or change the entry's words")
    return fails


def groups(files):
    out = {}
    for path in files:
        folder, _, name = path.rpartition("/")
        if folder and "/" not in folder and path.endswith("/__init__.py"):
            out.setdefault(folder, [])
        stem = name[:-3] if name.endswith(".py") else ""
        if folder and "_" in stem:
            out.setdefault(f"{folder}/{stem.split('_')[0]}_*.py", []).append(path)
    for path in files:
        top = path.split("/")[0]
        if top in out:
            out[top].append(path)
    return {k: v for k, v in out.items() if "*" not in k or len(v) > FAMILY_MIN}


def lint_unmapped(entries, files):
    return [f"{label} is a top-level package or a family of more than {FAMILY_MIN} files and no readme entry's paths "
            "match it: add an entry to the readme section of scripts/docs_map.json, with words the README names "
            "or a why it needs none"
            for label, members in sorted(groups(files).items())
            if not any(matches(f, e.get("paths", [])) for e in entries for f in members)]


def lint():
    files, entries = tracked(), load_map()
    readme = load_readme_map()
    fails = lint_entries(entries, set(files), lambda f: anchors(read(ROOT / f)))
    fails += lint_readme_entries(readme, files, read(README))
    fails += lint_unmapped(readme, files)
    fails += lint_coverage(entries, surface_files(files, lambda f: read(ROOT / f)))
    for line in fails:
        print("FAIL docs map:", line, file=sys.stderr)
    print(f"docs map: {len(entries)} entries, {len(fails)} problem(s)")
    return 1 if fails else 0


def missing_docs(entries, changed):
    out = []
    for entry in entries:
        hit = sorted(p for p in changed if matches(p, entry["paths"]))
        docs = [d.split("#", 1)[0] for d in entry["docs"]]
        if hit and not any(p in docs for p in changed):
            out.append((entry["docs"], hit))
    return out


def waiver(body):
    found = WAIVER.search(body or "")
    return found.group("why").strip() if found else None


def check(base, head, body):
    missing = missing_docs(load_map(), git_lines("diff", "--name-only", "-z", "--no-renames", f"{base}...{head}"))
    why = waiver(body)
    for docs, hit in missing:
        line = f"{', '.join(hit[:3])}{' ...' if len(hit) > 3 else ''} changed; its doc is {' or '.join(docs)}"
        print(f"waived ({why}): {line}" if why else f"::error title=A change without its doc::{line}: {HINT}")
    return 1 if missing and not why else 0


def user_text(files):
    return "\n".join(read(ROOT / p) for p in files if p.endswith(".md") and not p.startswith(NOT_USER_DOCS))


def command_gaps(names_by_cli, text):
    out = []
    for cli, names in names_by_cli.items():
        for name in names:
            if not re.search(rf"{cli} {re.escape(name)}(?![\w-])|`{re.escape(name)}`", text):
                out.append(f"command {cli} {name}")
    return out


def file_gaps(kind, paths, text):
    return [f"{kind} {p}" for p in paths if not re.search(rf"(?<![\w-]){re.escape(Path(p).name)}(?![\w-])", text)]


def cli_names():
    ref = load_module("docs_ref")
    parsers = ref.load_parsers()
    return {cli: sorted(ref.subparsers(parsers[i])) for cli, i in CLIS.items()}


def find_gaps(files, names_by_cli, text):
    scripts = [p for p in files if re.fullmatch(r"scripts/[^/]+\.(py|sh|ps1)", p)]
    modules = [p for p in files if re.fullmatch(r"[^/]+\.py", p)]
    return (command_gaps(names_by_cli, text) + file_gaps("script", scripts, text) + file_gaps("module", modules, text))


def read_baseline(path=BASELINE):
    return [line.strip() for line in read(path).splitlines() if line.strip()] if Path(path).exists() else []


def judge(gaps, baseline):
    return [g for g in gaps if g not in baseline], [b for b in baseline if b not in gaps]


def gaps_command(argv):
    files = tracked()
    gaps = find_gaps(files, cli_names(), user_text(files))
    if argv == ["write"]:
        BASELINE.write_bytes("".join(g + "\n" for g in gaps).encode("utf-8"))
        print(f"docs gaps: {len(gaps)} written to the baseline")
        return 0
    if argv:
        print("usage: docs_map.py gaps [write]", file=sys.stderr)
        return 2
    new, stale = judge(gaps, read_baseline())
    for gap in new:
        print(f"::error title=Undocumented::{gap}: no doc names it; name it in docs/usage.md or docs/file-map.md")
    for gap in stale:
        print(f"::error title=Stale docs gap::{gap} is documented now: run `python {FIX} write` and commit the baseline")
    print(f"docs gaps: {len(gaps)} known, {len(new)} new, {len(stale)} stale")
    return 1 if new or stale else 0


def main(argv=None):
    args = sys.argv[1:] if argv is None else argv
    command = args[0] if args else ""
    if command == "lint" and len(args) == 1:
        return lint()
    if command == "check" and len(args) == 3:
        return check(args[1], args[2], os.environ.get("PR_BODY", ""))
    if command == "gaps":
        return gaps_command(args[1:])
    print("usage: docs_map.py lint | check <base> <head> | gaps [write]", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())
