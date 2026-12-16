"""A repository's tracked files, its legibility config and the Markdown reading the metrics share."""

import json
import re
import subprocess
from dataclasses import dataclass
from pathlib import Path

DEFAULT_CONFIG = Path(__file__).with_name("legibility.json")
REPO_CONFIG = ".legibility.json"
FENCE = re.compile(r"^\s*(```|~~~)")
HEADING = re.compile(r"^(#{1,6})\s+(.*?)\s*#*\s*$")


class LegibilityError(Exception):
    """The repository or a config cannot be read; the message names the fix."""


def _git(root: str, args: list[str]) -> str:
    try:
        out = subprocess.run(["git", "--no-optional-locks", "-C", root, *args], capture_output=True, check=False)
    except OSError as exc:
        raise LegibilityError(f"git could not run: {exc}") from None
    if out.returncode:
        detail = out.stderr.decode("utf-8", "replace").strip()
        raise LegibilityError(f"git {args[0]} failed in {root}: {detail[:300] or out.returncode}")
    return out.stdout.decode("utf-8", "replace")


def glob_re(pattern: str) -> re.Pattern:
    """A path glob: * and ? stay inside one folder, **/ spans any number of folders."""
    out, i = [], 0
    while i < len(pattern):
        if pattern.startswith("**/", i):
            out.append("(?:.*/)?")
            i += 3
        elif pattern.startswith("**", i):
            out.append(".*")
            i += 2
        else:
            out.append({"*": "[^/]*", "?": "[^/]"}.get(pattern[i], re.escape(pattern[i])))
            i += 1
    return re.compile("".join(out) + r"\Z")


@dataclass
class Tree:
    """The files git tracks in a checkout, read from the working tree."""
    root: Path
    head: str
    files: tuple[str, ...]

    def __post_init__(self):
        self._set = frozenset(self.files)
        self._texts = {}

    def has(self, path: str) -> bool:
        return path in self._set

    def glob(self, pattern: str) -> list[str]:
        rx = glob_re(pattern)
        return [f for f in self.files if rx.match(f)]

    def first(self, candidates: list[str]) -> str | None:
        return next((f for c in candidates for f in self.glob(c)), None)

    def text(self, path: str) -> str:
        if path not in self._texts:
            try:
                self._texts[path] = (self.root / path).read_text(encoding="utf-8", errors="replace")
            except OSError:
                self._texts[path] = ""
        return self._texts[path]

    def has_dir(self, path: str) -> bool:
        prefix = path.rstrip("/") + "/"
        return any(f.startswith(prefix) for f in self.files)


def load_tree(repo: str) -> Tree:
    """The checkout holding repo: its top folder, HEAD and the tracked files present on disk."""
    root = Path(_git(repo, ["rev-parse", "--show-toplevel"]).strip())
    try:
        head = _git(str(root), ["rev-parse", "HEAD"]).strip()
    except LegibilityError:
        head = ""
    listed = _git(str(root), ["-c", "core.quotepath=off", "ls-files", "-z"]).split("\0")
    files = tuple(sorted(f for f in listed if f and (root / f).is_file()))
    return Tree(root, head, files)


def _read_config(path: Path) -> dict:
    try:
        config = json.loads(path.read_text(encoding="utf-8"))
    except OSError as exc:
        raise LegibilityError(f"cannot read the config {path}: {exc.strerror or exc}") from None
    except json.JSONDecodeError as exc:
        raise LegibilityError(f"{path} is not JSON: {exc}") from None
    if not isinstance(config, dict):
        raise LegibilityError(f"{path} is an object of layout keys")
    return config


def load_config(tree: Tree, given: str | None = None) -> tuple[dict, list[str]]:
    """The default layout, then the repository's .legibility.json, then --config, each key replacing the last."""
    config = _read_config(DEFAULT_CONFIG)
    sources = [str(DEFAULT_CONFIG)]
    for path in (tree.root / REPO_CONFIG if tree.has(REPO_CONFIG) else None, Path(given) if given else None):
        if path is None:
            continue
        layer = _read_config(path)
        unknown = sorted(set(layer) - set(config))
        if unknown:
            raise LegibilityError(f"{path}: unknown key {unknown[0]}; the keys are {', '.join(sorted(config))}")
        config |= layer
        sources.append(str(path))
    return config, sources


def headings(text: str) -> list[tuple[int, int, str]]:
    """(index of the line, level, title) of each heading outside a fenced block."""
    out, fenced = [], False
    for i, line in enumerate(text.splitlines()):
        if FENCE.match(line):
            fenced = not fenced
        elif not fenced and (m := HEADING.match(line)):
            out.append((i, len(m.group(1)), m.group(2)))
    return out


def section_blocks(text: str, start: int, level: int) -> list[tuple[int, list[str]]]:
    """(index of the opening fence, lines) of each fenced block from heading start to the next heading at level
    or above."""
    lines = text.splitlines()
    out, block, opened = [], None, 0
    for i in range(start + 1, len(lines)):
        line = lines[i]
        if FENCE.match(line):
            if block is None:
                block, opened = [], i
            else:
                out.append((opened, block))
                block = None
            continue
        if block is not None:
            block.append(line)
        elif (m := HEADING.match(line)) and len(m.group(1)) <= level:
            break
    return out


def commands(block: list[str]) -> list[str]:
    """A shell block's commands: no blank or comment lines, no prompt, no trailing comment."""
    out = []
    for line in block:
        line = re.sub(r"^\s*[$>]\s+", "", line).strip()
        line = re.split(r"\s{2,}#", line, maxsplit=1)[0].strip()
        if line and not line.startswith(("#", "//", "REM ")):
            out.append(line)
    return out


def mentions(text: str, name: str) -> bool:
    """Whether text names name as a whole token, not inside a longer word or path piece."""
    return re.search(rf"(?<![\w-]){re.escape(name)}(?![\w-])", text) is not None
