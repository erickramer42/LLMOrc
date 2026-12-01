"""Whether a test binary is older than the code it was built from, read
from a Ninja build tree without running Ninja: the build files give each
link's objects and libraries, `.ninja_deps` gives the headers each object
included, and file times decide. A crash or a link error in a stale binary
is not evidence about the current source.

Read-only on the build tree. Known blind spot: a source restored with its
old time (`cp -p`, some restore tools) looks up to date, as it does to
Ninja itself.
"""

import os
import re
import struct
import time
from dataclasses import dataclass, field
from pathlib import Path

_DEPS_MAGIC = b"# ninjadeps\n"
_BUILD = re.compile(r"^build (.+?)(?<!\$): (\S+)(.*)$")
_INCLUDE = re.compile(r"^(?:include|subninja) (.+)$")
_ADD_TEST = re.compile(
    r"add_test\(\s*(?:\[(=*)\[(?P<b>.*?)\]\1\]|\"(?P<q>[^\"]*)\"|(?P<w>[^\s)]+))\s+"
    r"(?:\"(?P<eq>[^\"]*)\"|(?P<ew>[^\s)]+))")
_TEST_FILES = ("CTestTestfile.cmake", "*_tests.cmake")
_MAX_SHOWN = 3


def _key(path: str) -> str:
    return os.path.normcase(os.path.normpath(path))


def _split(text: str) -> list[str]:
    """Ninja's path list: `$ ` is a space, `$:` a colon, `$$` a dollar."""
    parts, cur, i = [], [], 0
    while i < len(text):
        c = text[i]
        if c == "$" and i + 1 < len(text):
            cur.append(text[i + 1] if text[i + 1] in " :$" else c + text[i + 1])
            i += 2
            continue
        if c == " ":
            if cur:
                parts.append("".join(cur))
            cur = []
        else:
            cur.append(c)
        i += 1
    if cur:
        parts.append("".join(cur))
    return parts


@dataclass
class Edge:
    rule: str
    inputs: list[str]


@dataclass
class BuildTree:
    root: Path
    edges: dict[str, Edge] = field(default_factory=dict)
    deps: dict[str, list[str]] = field(default_factory=dict)
    tests: dict[str, list[str]] = field(default_factory=dict)
    shown: dict[str, str] = field(default_factory=dict)

    def path(self, p: str) -> str:
        full = os.path.normpath(p if os.path.isabs(p) else os.path.join(self.root, p))
        key = os.path.normcase(full)
        self.shown.setdefault(key, full)
        return key


def _read_ninja(tree: BuildTree, file: Path, seen: set) -> None:
    if _key(str(file)) in seen or not file.is_file():
        return
    seen.add(_key(str(file)))
    text = file.read_text(encoding="utf-8", errors="replace").replace("$\n", "")
    for line in text.split("\n"):
        inc = _INCLUDE.match(line)
        if inc:
            _read_ninja(tree, tree.root / inc.group(1).strip().replace("\\", "/"), seen)
            continue
        m = _BUILD.match(line)
        if not m:
            continue
        outs = [o for o in _split(m.group(1).split(" | ")[0]) if "${" not in o]
        ins = [p for p in _split(m.group(3).split(" || ")[0]) if p != "|" and "${" not in p]
        for out in outs:
            tree.edges[tree.path(out)] = Edge(m.group(2), [tree.path(p) for p in ins])


def _read_deps(tree: BuildTree) -> None:
    file = tree.root / ".ninja_deps"
    if not file.is_file():
        return
    data = file.read_bytes()
    if not data.startswith(_DEPS_MAGIC):
        return
    version = struct.unpack_from("<i", data, len(_DEPS_MAGIC))[0]
    head = 12 if version >= 4 else 8
    pos, names = len(_DEPS_MAGIC) + 4, []
    while pos + 4 <= len(data):
        word = struct.unpack_from("<I", data, pos)[0]
        size = word & 0x7FFFFFFF
        record = data[pos + 4:pos + 4 + size]
        pos += 4 + size
        if len(record) < size:
            break
        if word >> 31:
            out = struct.unpack_from("<i", record, 0)[0]
            ids = struct.unpack_from(f"<{(size - head) // 4}i", record, head)
            if out < len(names):
                tree.deps[names[out]] = [names[i] for i in ids if i < len(names)]
        else:
            names.append(tree.path(record[:-4].rstrip(b"\0").decode("utf-8", "replace")))


def _read_tests(tree: BuildTree) -> None:
    for pattern in _TEST_FILES:
        for file in tree.root.rglob(pattern):
            if "_deps" in file.parts:
                continue
            text = file.read_text(encoding="utf-8", errors="replace")
            for m in _ADD_TEST.finditer(text):
                name = m.group("b") or m.group("q") or m.group("w")
                exe = m.group("eq") or m.group("ew")
                tree.tests.setdefault(name, []).append(tree.path(exe))


def load(build_dir) -> BuildTree:
    tree = BuildTree(Path(build_dir))
    seen: set = set()
    for file in sorted(tree.root.glob("*.ninja")):
        _read_ninja(tree, file, seen)
    _read_deps(tree)
    _read_tests(tree)
    return tree


def test_binary(tree: BuildTree, test_name: str, config: str | None) -> str | None:
    """The binary a test runs; a test since renamed falls back to its gtest suite's binary."""
    exes = tree.tests.get(test_name, [])
    if not exes and "." in test_name:
        suite = test_name.split(".")[0] + "."
        exes = [e for name, found in tree.tests.items() if name.startswith(suite) for e in found]
    if config:
        part = f"{os.sep}{os.path.normcase(config)}{os.sep}"
        marked = [e for e in exes if part in e]
        exes = marked or exes
    built = [e for e in exes if e in tree.edges]
    return (built or exes or [None])[0]


@dataclass
class Staleness:
    target: str
    objects: int = 0
    links: int = 0
    stale: list[tuple[str, str, float]] = field(default_factory=list)
    missing: list[str] = field(default_factory=list)
    not_built_here: bool = False


def _mtime(cache: dict, path: str) -> float | None:
    if path not in cache:
        try:
            cache[path] = os.stat(path).st_mtime
        except OSError:
            cache[path] = None
    return cache[path]


def _newest(cache: dict, paths: list[str]) -> tuple[str | None, float | None]:
    best, when = None, None
    for p in paths:
        t = _mtime(cache, p)
        if t is not None and (when is None or t > when):
            best, when = p, t
    return best, when


def check(tree: BuildTree, target: str) -> Staleness:
    """Walk the link graph from `target` and compare each output's time with
    its inputs': compiled objects against source and headers, links against
    objects and libraries."""
    report = Staleness(target)
    if target not in tree.edges:
        report.not_built_here = True
        return report
    cache: dict = {}
    todo, done = [target], set()
    while todo:
        out = todo.pop()
        if out in done or out not in tree.edges:
            continue
        done.add(out)
        edge = tree.edges[out]
        compiled = "COMPILER" in edge.rule
        if not compiled and "LINKER" not in edge.rule:
            continue
        report.objects += compiled
        report.links += not compiled
        inputs = edge.inputs + (tree.deps.get(out, []) if compiled else [])
        built = _mtime(cache, out)
        if built is None:
            report.missing.append(out)
        newer, when = _newest(cache, inputs)
        if built is not None and when is not None and when > built:
            report.stale.append((out, newer, when - built))
        if not compiled:
            todo.extend(i for i in edge.inputs if i in tree.edges)
    return report


def _rel(tree: BuildTree, path: str) -> str:
    shown = Path(tree.shown.get(path, path))
    for base in (tree.root, tree.root.parent):
        try:
            return shown.relative_to(os.path.normpath(base)).as_posix()
        except ValueError:
            continue
    return shown.as_posix()


def build_running(tree: BuildTree, within: float = 60.0) -> bool:
    """Ninja appends to its log as each step ends: a fresh log means a build is running."""
    log = tree.root / ".ninja_log"
    return log.is_file() and time.time() - log.stat().st_mtime < within


def summary(tree: BuildTree, report: Staleness) -> str:
    """One line per binary: its worst reason, for listings of many."""
    name = _rel(tree, report.target)
    reasons = []
    if report.stale:
        out, newer, by = max(report.stale, key=lambda s: s[2])
        reasons.append(f"{_rel(tree, out)} older than {_rel(tree, newer)} by {_age(by)}")
        if len(report.stale) > 1:
            reasons.append(f"{len(report.stale) - 1} more older")
    if report.missing:
        reasons.append(f"{len(report.missing)} inputs not built")
    return f"{name}: " + "; ".join(reasons)


def _age(secs: float) -> str:
    return f"{secs:.0f} s" if secs < 120 else f"{secs / 60:.0f} min" if secs < 7200 \
        else f"{secs / 3600:.0f} h"


def describe(tree: BuildTree, report: Staleness, log_mtime: float | None = None) -> list[str]:
    name = _rel(tree, report.target)
    if report.not_built_here:
        return [f"binary {name}: not a Ninja output in this build tree, not checked"]
    counted = f"{report.objects} objects, {report.links} links checked"
    if not report.stale and not report.missing:
        lines = [f"binary {name}: up to date ({counted})"]
    else:
        lines = [f"binary {name}: STALE, {len(report.stale)} outputs older than an input, "
                 f"{len(report.missing)} not built ({counted})"]
        for out, newer, by in sorted(report.stale, key=lambda s: -s[2])[:_MAX_SHOWN]:
            lines.append(f"  {_rel(tree, out)} is older than {_rel(tree, newer)} by {_age(by)}")
        for out in report.missing[:_MAX_SHOWN]:
            lines.append(f"  not built: {_rel(tree, out)}")
    built = _mtime({}, report.target)
    if log_mtime is not None and built is not None and built > log_mtime:
        lines.append("  relinked after this log was written: the run used an earlier binary")
    return lines
