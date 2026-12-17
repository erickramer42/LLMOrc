"""A project's user-facing entry points read from its tree: command table, pages, controls, core files, tests and docs, no model."""

import json
import re
from dataclasses import dataclass, field
from typing import Protocol

CPP_SUFFIXES = (".cpp", ".cc", ".c", ".h", ".hpp")
TABLE_ROW = re.compile(r'\{\s*"([A-Za-z][\w-]*)"\s*,\s*([A-Za-z_]\w*)\s*\}')
LITERAL = re.compile(r'\bcommand\s*(?:==|!=)\s*"([A-Za-z][\w-]*)"')
INCLUDE = re.compile(r'^\s*#\s*include\s+"([^"]+)"', re.M)
REACH = re.compile(r'^\s*#\s*include\s+[<"]([^">]+)[">]', re.M)
SOURCES = (".cpp", ".cc", ".c")
CORE_DEPTH = 3
CORE_IMPL = 8
CORE_HUB = 30
CORE_CAP = 60
TEST_NAME = re.compile(r"\b([A-Z][A-Za-z0-9]*Test)\b(?:\.[\w*]+)?")
TEST_PATH = re.compile(r"\b(tests/[\w./-]*\w)")
ADR = re.compile(r"\bADR-(\d{4})\b")
QML_TYPE = re.compile(r"^\s*([A-Z]\w*)\s*\{", re.M)
WORDS = re.compile(r"[A-Z]+(?![a-z])|[A-Z][a-z0-9]*|[a-z0-9]+")


@dataclass(frozen=True)
class Layout:
    cli_main: str = "cli/main.cpp"
    cli_dir: str = "cli"
    qml_dir: str = "app/qml"
    page_suffix: str = "Page.qml"
    controls: str = "app/feature_map.json"
    docs_dir: str = "docs"
    skip_docs: tuple = ("docs/adr/", "docs/releases/")
    tests_dir: str = "tests"
    cli_binary: str = "havne-cli"
    cli_tests: str = "cli_{name}"
    core_dirs: tuple = ("core/src", "core/include")


class Tree(Protocol):
    paths: list[str]

    def read(self, path: str) -> str: ...

    def preload(self, paths: list[str]) -> None: ...

    def mentions(self, prefix: str, needles: list[str], word: bool) -> list[tuple[str, str]]: ...


@dataclass
class Feature:
    id: str
    name: str
    kind: str
    entry: str
    files: list[str] = field(default_factory=list)
    tests: list[str] = field(default_factory=list)
    docs: list[str] = field(default_factory=list)
    adrs: list[str] = field(default_factory=list)
    controls: list[str] = field(default_factory=list)
    core: list[str] = field(default_factory=list)


def header(text: str) -> str:
    """The leading comment block of a source file, one line per row."""
    rows = []
    for line in text.splitlines():
        if not line.startswith("//"):
            break
        rows.append(line[2:].strip())
    return "\n".join(rows)


def testing(text: str) -> tuple[list[str], list[str], list[str]]:
    """The test classes, test file paths and ADR numbers a file's header names."""
    head = header(text)
    classes: list[str] = []
    paths: list[str] = []
    if "Testing:" in head:
        block = head.split("Testing:", 1)[1].split("\n\n", 1)[0]
        classes = sorted(set(TEST_NAME.findall(block)))
        paths = sorted(set(TEST_PATH.findall(block)))
    adrs = sorted(set(ADR.findall(head.split("Testing:", 1)[0])))
    return classes, paths, adrs


def words(name: str) -> str:
    return " ".join(w.lower() for w in WORDS.findall(name))


def commands(layout: Layout, tree: Tree) -> list[tuple[str, list[str]]]:
    """Each command word the dispatcher takes with the handler names that may define it."""
    if layout.cli_main not in tree.paths:
        return []
    text = tree.read(layout.cli_main)
    found: dict[str, list[str]] = {}
    for name, handler in TABLE_ROW.findall(text):
        found.setdefault(name, []).insert(0, handler)
    for name in LITERAL.findall(text):
        found.setdefault(name, [])
    out = []
    for name, handlers in sorted(found.items()):
        flat = name.replace("-", "_")
        out.append((name, [*handlers, f"cmd_{flat}", f"run_{flat}"]))
    return out


def defining(tree: Tree, directory: str, handlers: list[str]) -> str:
    for handler in handlers:
        pattern = re.compile(rf"^[A-Za-z_][\w:<>\s*&]*\b{re.escape(handler)}\(", re.M)
        for path in tree.paths:
            if path.startswith(directory + "/") and path.endswith(SOURCES) and pattern.search(tree.read(path)):
                return path
    return ""


def local_includes(tree: Tree, path: str, directory: str) -> list[str]:
    here = path.rsplit("/", 1)[0]
    found = []
    for name in INCLUDE.findall(tree.read(path)):
        for base in (here, directory):
            candidate = f"{base}/{name}"
            if candidate in tree.paths and candidate not in found:
                found.append(candidate)
                break
    return found


def resolve_tests(tree: Tree, layout: Layout, classes: list[str], paths: list[str]) -> list[str]:
    where: dict[str, list[str]] = {}
    for path, needle in tree.mentions(layout.tests_dir, [f"({name}," for name in classes], False):
        where.setdefault(needle[1:-1], []).append(path)
    out = [p for p in paths if p in tree.paths]
    for name in classes:
        out += [f"{p}::{name}" for p in sorted(set(where.get(name, [])))] or [name]
    return sorted(set(out))


def doc_mentions(tree: Tree, layout: Layout, needle: str) -> list[str]:
    out = []
    for path in tree.paths:
        if path.startswith(layout.docs_dir + "/") and path.endswith(".md") and not path.startswith(layout.skip_docs):
            if needle in tree.read(path):
                out.append(path)
    return sorted(out)


def shared_includes(tree: Tree, homes: list[str], directory: str) -> set[str]:
    """Headers most handler files include: they say nothing about one command."""
    count: dict[str, int] = {}
    for home in set(homes):
        for inc in local_includes(tree, home, directory):
            count[inc] = count.get(inc, 0) + 1
    return {inc for inc, n in count.items() if n * 5 > len(set(homes)) * 2}


def sibling(tree: Tree, header_path: str) -> list[str]:
    stem = header_path.rsplit(".", 1)[0]
    return [p for p in (f"{stem}.cpp", f"{stem}.cc") if p in tree.paths]


def include_graph(layout: Layout, tree: Tree) -> tuple[dict[str, list[str]], dict[str, list[str]]]:
    """Who includes whom among the C++ files of the command and core directories: (forward, reverse), both sorted."""
    roots = (layout.cli_dir, *layout.core_dirs)
    known = set(tree.paths)
    tree.preload([p for p in tree.paths if p.endswith(CPP_SUFFIXES) and p.startswith(tuple(f"{r}/" for r in roots))])
    forward: dict[str, list[str]] = {}
    reverse: dict[str, list[str]] = {}
    for path in tree.paths:
        if not (path.endswith(CPP_SUFFIXES) and path.startswith(tuple(f"{r}/" for r in roots))):
            continue
        hits = set()
        for name in REACH.findall(tree.read(path)):
            hit = next((c for c in (f"{b}/{name}" for b in (path.rsplit("/", 1)[0], *roots)) if c in known), "")
            if hit:
                hits.add(hit)
        forward[path] = sorted(hits)
        for hit in forward[path]:
            reverse.setdefault(hit, []).append(path)
    return forward, reverse


def reach(layout: Layout, tree: Tree, graph: tuple[dict[str, list[str]], dict[str, list[str]]], start: list[str], common: set[str]) -> list[str]:
    """The core files within CORE_DEPTH include hops of the start files, nearest first, at most CORE_CAP."""
    forward, reverse = graph
    core = tuple(f"{d}/" for d in layout.core_dirs)
    seen = {p: 0 for p in start}
    frontier = sorted(start)
    for depth in range(1, CORE_DEPTH + 1):
        found: set[str] = set()
        for path in frontier:
            for hit in forward.get(path, ()):
                if hit in common or len(reverse.get(hit, ())) > CORE_HUB:
                    continue
                found.update([hit, *sibling(tree, hit)])
                if len(reverse.get(hit, ())) <= CORE_IMPL:
                    found.update(p for p in reverse.get(hit, ()) if p.endswith(SOURCES) and p.startswith(core))
        found -= seen.keys()
        seen.update({p: depth for p in found})
        frontier = sorted(found)
    near = sorted((d, p) for p, d in seen.items() if d and p.startswith(core))[:CORE_CAP]
    return sorted(p for _, p in near)


def command_features(layout: Layout, tree: Tree) -> list[Feature]:
    rows = [(name, defining(tree, layout.cli_dir, handlers)) for name, handlers in commands(layout, tree)]
    common = shared_includes(tree, [home for _, home in rows if home], layout.cli_dir)
    graph = include_graph(layout, tree)
    out = []
    for name, home in rows:
        flat = name.replace("-", "_")
        group = []
        if home:
            own = f"{layout.cli_dir}/cmd_{flat}.cpp"
            heads = [i for i in local_includes(tree, home, layout.cli_dir) if i not in common]
            group = [home, *([own] if own in tree.paths else []), *heads, *(s for h in heads for s in sibling(tree, h))]
        classes: list[str] = []
        paths: list[str] = []
        adrs: list[str] = []
        for path in dict.fromkeys(group):
            c, p, a = testing(tree.read(path))
            classes, paths, adrs = classes + c, paths + p, adrs + a
        stem = f"{layout.tests_dir}/{layout.cli_tests.format(name=flat)}"
        paths += [p for p in tree.paths if p.rsplit(".", 1)[0] == stem]
        files = sorted(set(group))
        out.append(Feature(f"cli:{name}", name, "cli", f"{layout.cli_binary} {name}", files,
                           resolve_tests(tree, layout, sorted(set(classes)), sorted(set(paths))),
                           doc_mentions(tree, layout, f"{layout.cli_binary} {name}"), sorted(set(adrs)),
                           core=reach(layout, tree, graph, files, common)))
    return out


def feature_map(layout: Layout, tree: Tree) -> tuple[dict[str, str], dict[str, list[str]]]:
    """The project's own map of pages (file to name) and controls (file to names), when it keeps one."""
    if layout.controls not in tree.paths:
        return {}, {}
    try:
        data = json.loads(tree.read(layout.controls))
    except ValueError:
        return {}, {}
    pages: dict[str, str] = {}
    controls: dict[str, list[str]] = {}
    for key, into in (("pages", None), ("controls", controls)):
        rows = data.get(key, []) if isinstance(data, dict) else []
        for row in rows if isinstance(rows, list) else []:
            if isinstance(row, dict) and isinstance(row.get("file"), str) and isinstance(row.get("name"), str):
                if into is None:
                    pages[row["file"]] = row["name"]
                else:
                    into.setdefault(row["file"], []).append(row["name"])
    return pages, controls


def page_features(layout: Layout, tree: Tree) -> list[Feature]:
    qml = {p.rsplit("/", 1)[1]: p for p in tree.paths if p.startswith(layout.qml_dir + "/") and p.endswith(".qml")
           and p.count("/") == layout.qml_dir.count("/") + 1}
    names, controls = feature_map(layout, tree)
    out = []
    for file, path in sorted(qml.items()):
        if not file.endswith(layout.page_suffix):
            continue
        stem = file[: -len(".qml")]
        used = sorted({f"{t}.qml" for t in QML_TYPE.findall(tree.read(path))} & set(qml) - {file})
        shown = [path, *(qml[u] for u in used)]
        shown_controls = sorted({n for f in [file, *used] for n in controls.get(f, [])})
        tests = sorted({p for p, _ in tree.mentions(layout.tests_dir, [stem], True)})
        label = names.get(file) or words(stem[: -len(layout.page_suffix[:-len(".qml")])] or stem)
        out.append(Feature(f"page:{stem}", label, "page", path, shown, tests,
                           doc_mentions(tree, layout, stem), [], shown_controls))
    return out


def build(layout: Layout, tree: Tree) -> list[Feature]:
    return command_features(layout, tree) + page_features(layout, tree)
