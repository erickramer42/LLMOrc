"""A dispatcher job's scratch scripts: the folder one lives in and the command that runs it from the job's worktree."""

import argparse
import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Callable, List, Optional, TextIO

FOLDER = ".scratch"
GIT_TIMEOUT_S = 20


def folder(tree: Path) -> Path:
    """The scratch folder of a worktree: beside the worktree's own folder, outside the repository, so no git command sees it."""
    return tree.parent / FOLDER / tree.name


def prepare(tree: Path) -> Path:
    """The worktree's scratch folder, emptied and made: nothing a job left in an earlier run stays for the next."""
    path = folder(tree)
    shutil.rmtree(path, ignore_errors=True)
    path.mkdir(parents=True, exist_ok=True)
    return path


def toplevel(cwd: Path, run: Callable = subprocess.run) -> Optional[Path]:
    """The worktree the working directory is in, or None when it is in none."""
    try:
        out = run(["git", "-C", str(cwd), "rev-parse", "--show-toplevel"], capture_output=True, text=True,
                  encoding="utf-8", timeout=GIT_TIMEOUT_S)
    except (OSError, subprocess.SubprocessError):
        return None
    return Path(out.stdout.strip()) if out.returncode == 0 and out.stdout.strip() else None


def add_parser(sub) -> None:
    sr = sub.add_parser("scratch-run", help="Run a .py file from this worktree's scratch folder, with the worktree as working "
                                            "directory and first on the import path (a dispatcher job's way to run a script of its own)")
    sr.add_argument("script", help="the .py file, in the scratch folder the job's brief names")
    sr.add_argument("args", nargs=argparse.REMAINDER, help="passed to the script")


def _real(path: Path) -> str:
    return os.path.normcase(os.path.realpath(path))


def command(script: str, args: List[str], cwd: Optional[Path] = None, run: Callable = subprocess.run,
            err: Optional[TextIO] = None) -> int:
    """Runs a script from the scratch folder of the worktree the working directory is in: that worktree as the working
    directory and first on the import path, the script's own output and exit code passed through. 2 when there is no such
    worktree, the script is not a file in its scratch folder, or it is not a .py file."""
    err = err or sys.stderr
    tree = toplevel(cwd or Path.cwd(), run)
    if tree is None:
        print("scratch-run: run it from your worktree", file=err)
        return 2
    scratch = folder(tree)
    target = Path(script) if Path(script).is_absolute() else Path(cwd or Path.cwd()) / script
    inside = _real(target).startswith(_real(scratch) + os.sep)
    if not inside or target.suffix != ".py" or not target.is_file():
        print(f"scratch-run: runs only a .py file in your scratch folder {scratch.as_posix()}: write it there with the Write tool",
              file=err)
        return 2
    env = {**os.environ, "PYTHONPATH": os.pathsep.join(x for x in (str(tree), os.environ.get("PYTHONPATH", "")) if x)}
    return run([sys.executable, str(target), *args], cwd=str(tree), env=env).returncode
