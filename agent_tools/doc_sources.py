"""The doc claims that name code: symbols, commands and flags, versions and counts, each checked against the project's tracked source."""

import ast
import builtins
import keyword
import re
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path

from agent_tools.doc_claims import Ctx, Finding, Line, close, matches, moved_to, prose, spans

CODE_EXTS = (".py", ".cpp", ".cc", ".c", ".h", ".hpp", ".cmake", ".json", ".yml", ".yaml", ".toml", ".txt", ".sh", ".ps1",
             ".ts", ".js", ".ini", ".cfg", ".qml", ".ui", ".in", ".rs", ".go")
MAX_BYTES = 2_000_000
CALL = re.compile(r"([A-Za-z_][\w.:]*)\(.*\)")
CONSTANT = re.compile(r"[A-Z][A-Z0-9]*(?:_[A-Z0-9]+)+")
PYTHON = re.compile(r"python3?\s+(?:-[A-Za-z]\s+)*(?:-m\s+([\w.]+)|([\w./\\-]+\.py))(.*)")
LONG_FLAG = re.compile(r"(?<![\w-])(--[A-Za-z][\w-]*)")
PLACEHOLDER = re.compile(r"[a-z][\w-]*")
STOP = re.compile(r"\s#|&&|;|\||>")


@dataclass
class Cli:
    subs: dict = field(default_factory=dict)
    flags: set = field(default_factory=set)
    argparse: bool = False
    literals: set = field(default_factory=set)


def _str(node):
    return node.value if isinstance(node, ast.Constant) and isinstance(node.value, str) else None


def _options(call: ast.Call) -> set[str]:
    names = {s for s in map(_str, call.args) if s and s.startswith("-")}
    if any(k.arg == "action" and "BooleanOptional" in ast.unparse(k.value) for k in call.keywords):
        names |= {"--no-" + n[2:] for n in names if n.startswith("--")}
    return names


def hand_parsed(tree) -> set[str]:
    """The string literals a module compares or matches by hand: all but the ones add_argument and add_parser declare."""
    declared = {id(a) for n in ast.walk(tree) if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)
                and n.func.attr in ("add_argument", "add_parser") for a in n.args}
    return {n.value for n in ast.walk(tree) if isinstance(n, ast.Constant) and isinstance(n.value, str) and id(n) not in declared}


def read_cli(files: list[Path]) -> Cli:
    cli, var_sub, calls = Cli(), {}, []
    for path in files:
        try:
            tree = ast.parse(path.read_text(encoding="utf-8"))
        except (OSError, SyntaxError, ValueError):
            continue
        calls += [n for n in ast.walk(tree) if isinstance(n, (ast.Assign, ast.Expr))]
        cli.literals |= hand_parsed(tree)
    for node in calls:
        value = node.value
        if not (isinstance(value, ast.Call) and isinstance(value.func, ast.Attribute) and value.func.attr == "add_parser" and value.args):
            continue
        name = _str(value.args[0])
        if name is None:
            continue
        nested = isinstance(value.func.value, ast.Attribute) and value.func.value.attr == "nested"
        target = node.targets[0] if isinstance(node, ast.Assign) else None
        if nested:
            parent = value.func.value.value
            if isinstance(parent, ast.Name) and parent.id in var_sub:
                cli.subs[var_sub[parent.id]] = None
            if isinstance(target, ast.Name):
                var_sub[target.id] = f"{name}"
            continue
        cli.subs.setdefault(name, set())
        if isinstance(target, ast.Name):
            var_sub[target.id] = name
        else:
            cli.subs[name] = None
    for node in calls:
        value = node.value
        if not (isinstance(value, ast.Call) and isinstance(value.func, ast.Attribute) and value.func.attr == "add_argument"):
            continue
        cli.argparse = True
        flags = _options(value)
        owner = value.func.value
        sub = var_sub.get(owner.id) if isinstance(owner, ast.Name) else None
        if sub is not None and cli.subs.get(sub) is not None:
            cli.subs[sub] |= flags
        else:
            cli.flags |= flags
    return cli


def command_target(ctx: Ctx, module: str | None, script: str | None):
    """The files a `python -m <module>` or `python <script>.py` runs, or None when they are not this project's."""
    if script:
        path = ctx.root / script
        return ("script", script, [path]) if path.is_file() else ("gone", script, [])
    base = ctx.root / module.replace(".", "/")
    if base.is_dir():
        return ("package", module, sorted(base.glob("*.py")))
    if base.with_suffix(".py").is_file():
        return ("module", module, [base.with_suffix(".py")])
    return None


def check_command(ctx: Ctx, rel: str, number: int, text: str) -> list[Finding]:
    found = PYTHON.search(text)
    module, script, rest = found.groups()
    target = command_target(ctx, module, script)
    if target is None:
        return []
    kind, name, files = target
    if kind == "gone":
        there = moved_to(ctx, name)
        return [Finding(rel, number, "command", text.strip(), f"{name} does not exist" + (f"; a file of that name is {there}" if there else ""),
                        f"write {there}" if there else "name a script that exists or remove the command")]
    key = f"cli:{name}"
    if key not in ctx.cache:
        ctx.cache[key] = read_cli(files)
    cli: Cli = ctx.cache[key]
    rest = STOP.split(rest, maxsplit=1)[0]
    out, claim = [], text.strip()
    token = rest.split()[0] if rest.split() else ""
    if cli.subs and PLACEHOLDER.fullmatch(token) and token not in cli.subs and token not in cli.literals:
        near = close(token, cli.subs)
        out.append(Finding(rel, number, "command", claim, f"{name} has no subcommand {token}",
                           f"use {near}" if near else f"use one of: {', '.join(sorted(cli.subs))}"))
        return out
    allowed = set(cli.flags) | cli.literals | {"--help"}
    if cli.subs and token in cli.subs:
        if cli.subs[token] is None:
            return out
        allowed |= cli.subs[token]
    elif cli.subs:
        allowed |= set().union(*(f for f in cli.subs.values() if f))
    if not cli.argparse:
        return out
    for flag in LONG_FLAG.findall(rest):
        if flag not in allowed:
            near = close(flag, allowed, 0.7)
            where = f"`{name} {token}`" if token in cli.subs else f"{name}"
            out.append(Finding(rel, number, "flag", claim, f"{where} has no flag {flag}",
                               f"use {near}" if near else "remove the flag or add it to the parser"))
    return out


def check_commands(ctx: Ctx, rel: str, lines: list[Line]) -> list[Finding]:
    out = []
    for ln in lines:
        texts = [ln.text.strip().lstrip("$>").strip()] if ln.fenced else spans(ln)
        for text in texts:
            if PYTHON.match(text):
                out += check_command(ctx, rel, ln.number, text)
    return out


@dataclass
class Corpus:
    tokens: set
    modules: dict
    packages: set


def build_corpus(ctx: Ctx) -> Corpus:
    tokens, modules, packages = set(), {}, set()
    for rel in ctx.tracked:
        path = ctx.root / rel
        if not rel.endswith(CODE_EXTS):
            continue
        try:
            if path.stat().st_size > MAX_BYTES:
                continue
            words = set(re.findall(r"\w+", path.read_text(encoding="utf-8", errors="replace")))
        except OSError:
            continue
        tokens |= words
        if rel.endswith(".py"):
            modules.setdefault(path.stem, set()).update(words)
            packages.update(Path(rel).parts[:-1])
    return Corpus(tokens, modules, packages)


def corpus(ctx: Ctx) -> Corpus:
    if "corpus" not in ctx.cache:
        ctx.cache["corpus"] = build_corpus(ctx)
    return ctx.cache["corpus"]


def symbol_gap(ctx: Ctx, span: str) -> tuple[str, str] | None:
    """What is missing and where it was looked for, for a code span that names a call or a constant the source lacks."""
    call = CALL.fullmatch(span)
    if call:
        name = call.group(1)
        parts = re.split(r"\.|::", name)
    elif CONSTANT.fullmatch(span) and ctx.cfg.get("constants"):
        name, parts = span, [span]
    else:
        return None
    last = parts[-1]
    known = corpus(ctx)
    if len(parts) == 1 and (hasattr(builtins, last) or keyword.iskeyword(last) or len(last) < 3):
        return None
    if "::" not in name and len(parts) > 1:
        owner = parts[-2]
        if owner in known.modules:
            return None if last in known.modules[owner] else (last, f"{owner}.py has no {last}")
        if owner not in known.packages:
            return None
    if last in known.tokens:
        return None
    return last, f"no tracked source file has {last}"


def check_symbols(ctx: Ctx, rel: str, lines: list[Line]) -> list[Finding]:
    out = []
    for ln in prose(lines):
        for span in spans(ln):
            gap = symbol_gap(ctx, span)
            if gap:
                name, now = gap
                near = close(name, corpus(ctx).tokens, 0.8)
                out.append(Finding(rel, ln.number, "symbol", span, now,
                                   f"use {near}" if near else "rename it to a symbol that exists or remove the claim"))
    return out


def source_value(ctx: Ctx, entry: dict) -> str | None:
    text = ctx.read(entry["file"])
    pattern = entry.get("pattern") or rf"\b{re.escape(entry['name'])}\s*=\s*[\"']([^\"']+)[\"']"
    found = re.search(pattern, text, re.MULTILINE)
    return found.group(1) if found else None


def check_versions(ctx: Ctx, rel: str, lines: list[Line]) -> list[Finding]:
    out = []
    for entry in ctx.cfg.get("versions", ()):
        value = source_value(ctx, entry)
        shape = re.match(r"([A-Za-z]+)\d", value or "")
        if not shape:
            continue
        family = re.compile(rf"(?<![\w.-]){re.escape(shape.group(1))}\d+(?:\.\d+)*(?:-[A-Za-z][\w.-]*)?")
        for ln in prose(lines):
            at = re.search(rf"\b{re.escape(entry['name'])}\b", ln.text)
            hit = family.search(ln.text[at.end():at.end() + 80]) if at else None
            if hit and hit.group(0) != value and not value.startswith(hit.group(0)):
                out.append(Finding(rel, ln.number, "version", f"{entry['name']} {hit.group(0)}",
                                   f"{entry['name']} is {value} in {entry['file']}", f"write {value}"))
    return out


def unittest_count(ctx: Ctx, start: str) -> int | None:
    code = "import sys, unittest; print(unittest.TestLoader().discover(sys.argv[1]).countTestCases())"
    done = subprocess.run([sys.executable, "-c", code, start], cwd=ctx.root, capture_output=True, text=True, check=False)
    try:
        return int(done.stdout.strip().splitlines()[-1])
    except (ValueError, IndexError):
        return None


def count_source(ctx: Ctx, entry: dict) -> tuple[int | None, str]:
    """The number the tree gives for a count claim and what it counts: files by glob, headings that match a pattern in globbed files, or the tests unittest discovers in a folder."""
    if entry.get("count") == "files":
        return sum(matches(p, entry["paths"]) for p in ctx.tracked), f"files under {', '.join(entry['paths'])}"
    if entry.get("count") == "headings":
        rx = re.compile(entry["pattern"], re.MULTILINE)
        files = [p for p in ctx.tracked if matches(p, entry["paths"])]
        return sum(len(rx.findall(ctx.read(p))) for p in files), f"headings matching {entry['pattern']} under {', '.join(entry['paths'])}"
    key = f"unittest:{entry['dir']}"
    if key not in ctx.cache:
        ctx.cache[key] = unittest_count(ctx, entry["dir"])
    return ctx.cache[key], f"tests unittest discovers in {entry['dir']}"


def check_counts(ctx: Ctx, rel: str, lines: list[Line]) -> list[Finding]:
    out = []
    for entry in ctx.cfg.get("counts", ()):
        claim = re.compile(rf"(?<![\w.,])(\d[\d,]*)\s+{re.escape(entry['label'])}\b", re.IGNORECASE)
        hits = [(ln, h) for ln in prose(lines) for h in claim.finditer(ln.text)]
        if not hits:
            continue
        now, what = count_source(ctx, entry)
        for ln, hit in hits:
            if now is None:
                out.append(Finding(rel, ln.number, "count", hit.group(0), f"the {what} could not be counted", "run the discovery by hand and fix the config"))
            elif int(hit.group(1).replace(",", "")) != now:
                out.append(Finding(rel, ln.number, "count", hit.group(0), f"the tree has {now:,} {what}", f"write {now}"))
    return out
