"""The server's copy of the task board's code, loaded afresh between calls when the disk's differs (ADR-0006)."""

import _imp
import ast
import importlib
import sys
import threading
from pathlib import Path
from types import ModuleType
from typing import Callable, NamedTuple, Optional

from tasks import board as started_board
from tasks import projects as started_projects

ROOT = Path(__file__).resolve().parent.parent
PACKAGES = ("llmorch", "tasks")


def _module_file(name: str) -> Optional[Path]:
    path = ROOT.joinpath(*name.split(".")).with_suffix(".py")
    return path if name.split(".")[0] in PACKAGES and path.is_file() else None


def _imports(name: str) -> set:
    """The project modules the file on disk for `name` imports, at any depth of the file."""
    path = _module_file(name)
    if path is None:
        return set()
    package = name.rpartition(".")[0]
    found = set()
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            found.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            base = node.module or ""
            if node.level:
                base = ".".join(package.split(".")[:len(package.split(".")) - node.level + 1] + ([base] if base else []))
            found.add(base)
            found.update(f"{base}.{alias.name}" for alias in node.names)
    return {n for n in found if _module_file(n) is not None}


def modules() -> tuple:
    """Every project module tasks.board imports, directly or not, as the files
    on disk say: a fresh board must not bind an older copy of any of them."""
    seen, todo = set(), ["tasks.board"]
    while todo:
        name = todo.pop()
        if name not in seen:
            seen.add(name)
            todo.extend(_imports(name))
    return tuple(sorted(seen))


class Loaded(NamedTuple):
    board_module: ModuleType
    projects_module: ModuleType
    board: object


def load_fresh() -> dict:
    """A new copy of each module in modules(), by name; sys.modules and the
    tasks package keep the copies the rest of the process uses."""
    # trap: another thread's import during the swap would bind the fresh or a half-built copy
    _imp.acquire_lock()
    try:
        return _swap_and_import()
    finally:
        _imp.release_lock()


def _swap_and_import() -> dict:
    names = modules()
    saved = {name: sys.modules.pop(name, None) for name in names}
    attrs = {name: vars(sys.modules[name.rpartition(".")[0]]).pop(name.rpartition(".")[2], None)
             for name in names}
    try:
        importlib.import_module("tasks.board")
        return {name: sys.modules[name] for name in names if name in sys.modules}
    finally:
        for name, module in saved.items():
            if module is None:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = module
        for name, module in attrs.items():
            owner, _, short = name.rpartition(".")
            if module is None:
                vars(sys.modules[owner]).pop(short, None)
            else:
                setattr(sys.modules[owner], short, module)


class BoardCode:
    """Hands each board tool call the board under the code on disk. A call
    under way keeps the copy it started with; a claim made under other code
    is the board's to refuse (Board.submit_result)."""

    def __init__(self, directory: Path, projects_file: Optional[Path],
                 on_reload: Callable[[dict], None] = lambda entry: None):
        self.directory, self.projects_file, self.on_reload = directory, projects_file, on_reload
        self._lock = threading.Lock()
        self.loaded = Loaded(started_board, started_projects,
                             started_board.Board(directory, projects_file))

    def current(self) -> Loaded:
        with self._lock:
            module = self.loaded.board_module
            try:
                disk = module._code_hash()
            except OSError:
                return self.loaded
            if disk == module.LOADED_CODE:
                return self.loaded
            entry = {"board_reload": {"from": module.LOADED_CODE, "disk": disk}}
            try:
                fresh = load_fresh()
            except Exception as exc:  # noqa: BLE001
                entry["board_reload"]["error"] = f"{type(exc).__name__}: {exc}"
                self.on_reload(entry)
                return self.loaded
            board_module = fresh["tasks.board"]
            entry["board_reload"]["to"] = board_module.LOADED_CODE
            self.loaded = Loaded(board_module, fresh["tasks.projects"],
                                 board_module.Board(self.directory, self.projects_file))
            self.on_reload(entry)
            return self.loaded
