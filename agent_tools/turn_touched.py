"""A non-safety dispatcher job's `--changed` turn narrowed to the targets owning its changed files and the cases citing them (ADR-0243); no model."""

import os
import re
from dataclasses import dataclass
from pathlib import Path

from agent_tools import affected, build_paths, doc_claims, ninja_state, precheck, trunk

JOB_ENV = "AGENT_TOOLS_TURN_JOB"
SAFETY = "safety"
PLAIN = "plain"
CHANGED = ["--changed"]
MODES = ("split", "build", "tests")
TARGET_DIR = re.compile(r"CMakeFiles[/\\]([^/\\]+)\.dir[/\\]")
PLACE = re.compile(r"\{(\w+)\}")
SHOWN = 6


class TouchedError(ValueError):
    """A turn.queues.<q>.touched value that cannot be used; the message names the fix."""


@dataclass(frozen=True)
class Config:
    test: tuple
    build: tuple = ()
    build_dir: str = "build"


@dataclass
class Narrowed:
    build: list
    test: list
    plan: str
    left: str


def parse(value, queue: str) -> Config | None:
    """turn.queues.<q>.touched checked: `test`, the words after the test command, `{ctest}` the cases' regex; `build`,
    optional, the words after the build command for each target, `{target}` its name (absent: the build half is the
    queue's own); `build_dir`, the Ninja tree read for the targets (default `build`). None when the key is absent."""
    if value is None:
        return None
    key = f"turn.queues.{queue}.touched"
    if not isinstance(value, dict):
        raise TouchedError(f"{key} is an object: test (words with {{ctest}}), build (words with {{target}}), build_dir")
    for name, place in (("test", "ctest"), ("build", "target")):
        words = value.get(name)
        if words is None and name == "build":
            continue
        if not (isinstance(words, list) and words and all(isinstance(w, str) and w for w in words)) \
                or not any(f"{{{place}}}" in w for w in words) \
                or any(p != place for w in words for p in PLACE.findall(w)):
            raise TouchedError(f"{key}.{name} is a non-empty list of strings naming {{{place}}} and no other placeholder")
    tree = value.get("build_dir", "build")
    if not (isinstance(tree, str) and tree):
        raise TouchedError(f"{key}.build_dir is the Ninja build tree's path from the checkout")
    return Config(tuple(value["test"]), tuple(value.get("build") or ()), tree)


def _list(items: list) -> str:
    shown = ", ".join(items[:SHOWN])
    return shown + (f" and {len(items) - SHOWN} more" if len(items) > SHOWN else "")


def _read(top: str, path: str) -> tuple[str, str]:
    """(status, text) of a changed file in the working tree: a deleted one is D with no text."""
    try:
        return "M", (Path(top) / path).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return "D", ""


def _owner(tree: ninja_state.BuildTree, key: str) -> str:
    """The target an object's path names, read from the path as the build files spell it (a key is case-folded)."""
    found = TARGET_DIR.search(tree.shown.get(key, key))
    return found.group(1) if found else ""


def owners(tree: ninja_state.BuildTree, top: str, path: str) -> list:
    """The targets whose objects compile the file or include it (the tree's recorded headers)."""
    key = os.path.normcase(os.path.normpath(os.path.join(top, path)))
    return list(dict.fromkeys(t for out, edge in tree.edges.items()
                              if (key in edge.inputs or key in tree.deps.get(out, ())) and (t := _owner(tree, out))))


def runners(tree: ninja_state.BuildTree, regex: str) -> list:
    """The targets of the test binaries whose registered cases the regex names."""
    rx = re.compile(regex)
    exes = dict.fromkeys(e for name, found in tree.tests.items() if rx.search(name) for e in found)
    found = []
    for exe in exes:
        own = [_owner(tree, i) for i in (tree.edges[exe].inputs if exe in tree.edges else [])]
        found += [t for t in own if t][:1]
    return list(dict.fromkeys(found))


def narrow(cfg: Config | None, mode: str, extra: list, top: str, env: dict, globs: tuple | None = None,
           paths=build_paths.changed, run=precheck.run_process, load=ninja_state.load, say=print) -> Narrowed | None:
    """The narrowed words for a non-safety job's `--changed` turn of the queue's build and test commands; None, the
    queue's plan kept, with the line saying why for a job's run: no touched config, another mode or other arguments,
    a run outside the dispatcher (no JOB_ENV), a safety job, a diff git cannot give, no registered case cited, or
    with `build` a changed build input (`globs`, turn.build_paths) no target of the tree compiles."""
    job = env.get(JOB_ENV, "")
    if cfg is None or mode not in MODES or list(extra) != CHANGED or job not in (SAFETY, PLAIN):
        return None

    def kept(why: str) -> None:
        say(f"turn: the plan stays verify.sh's --changed one: {why}")

    if job == SAFETY:
        return kept("a safety job keeps its plan")
    try:
        base, _ = trunk.base(run, top)
    except precheck.PrecheckError as exc:
        return kept(f"no trunk to diff against ({exc})")
    files = paths(top, base)
    if not files:
        return kept(f"no changed file git can name since {base}")
    try:
        reg = affected.registry(top, "HEAD")
    except affected.AffectedError as exc:
        return kept(f"the tests cannot be read ({exc})")
    maps = [affected.map_file(p, *_read(top, p), reg) for p in files]
    names = list(dict.fromkeys(c.name for m in maps for c in m.cites
                               if not c.pytest and c.name.split(".", 1)[0] in reg.suites))
    regex = affected.ctest_regex(names)
    if not regex:
        return kept("no registered ctest case cites the changed files")
    left = [f"the suite outside '{regex}'"]
    build, built = [], "the queue's build"
    if cfg.build:
        tree = load(Path(top) / cfg.build_dir)
        inputs = [p for p in files if globs is None or doc_claims.matches(p, globs)]
        found = {p: owners(tree, top, p) for p in inputs}
        lost = [p for p, got in found.items() if not got]
        if lost:
            return kept(f"no target of {cfg.build_dir} compiles {_list(lost)}")
        targets = list(dict.fromkeys([t for got in found.values() for t in got] + runners(tree, regex)))
        if not targets:
            return kept(f"no target of {cfg.build_dir} builds the changed files or the cases' binaries")
        build = [w.replace("{target}", t) for t in targets for w in cfg.build]
        built = f"targets {_list(targets)}"
        left.append("every other target")
    pytest = list(dict.fromkeys(c.name for m in maps for c in m.cites if c.pytest))
    none = [m.path for m in maps if not m.cites]
    left += [f"pytest {_list(pytest)}"] if pytest else []
    left += [f"the tests of {_list(none)}, which no test cites"] if none else []
    return Narrowed(build, [w.replace("{ctest}", regex) for w in cfg.test],
                    f"turn: a non-safety job's run narrowed to its {len(files)} changed file"
                    f"{'' if len(files) == 1 else 's'}: build {built}, ctest -R '{regex}'",
                    f"turn: left to the pull request's CI: {'; '.join(left)}")
