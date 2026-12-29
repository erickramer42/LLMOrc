"""A dispatcher job's scratch scripts: the folder one lives in and the command that runs it from the job's worktree."""

import argparse
import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Callable, List, Optional, TextIO

from tasks.dispatch_unpushed import BODY_FILE

FOLDER = ".scratch"
GIT_TIMEOUT_S = 20
REPO_ROOT = Path(__file__).resolve().parent.parent
RUN_FIX = "write the script to a file with the Write tool and run the file"
EDIT_FIX = "change files with the Edit tool (replace_all for a repeated change)"
SCRATCH_NOTE = ("Your scratch folder is {dir}. To run a script of your own, " + RUN_FIX + ": write it there and run "
                "`python {root}/scripts/run_tasks.py scratch-run {dir}/<name>.py [args]`, which runs it with {tree} as the working "
                "directory and on the import path, so it needs no cd and no sys.path line; an inline Python script (python -c or "
                "a heredoc) is denied, and so is a sed -i (" + EDIT_FIX + "). For a check against the parent, git -C {tree} worktree add -q --detach {dir}/parent "
                "HEAD~1 and later git -C {tree} worktree remove --force {dir}/parent, each as a call of its own (a worktree "
                "remove anywhere else is denied, and a shell variable such as W=<path> chained with it hits the same rule). "
                "Read and search files with the Read and Grep tools: a shell command naming eval_harness, orchestrator, "
                "pr-review or tribunal is denied as a live model run, and no cd or git goes into the main checkout.")
PR_NOTE = (" Write the pull request text with the Write tool to {tree}/{body} (untracked; the runner ignores it) and open the "
           "pull request with gh pr create --body-file {tree}/{body}, never an inline --body.")
PR_NOTE_GATED = (" Write the pull request text with the Write tool to {tree}/{body} (untracked; the runner ignores it) and open the "
                 "pull request with python {root}/agent_tools pr-create --repo {tree} --title \"<type(scope): verb ...>\" --body-file "
                 "{tree}/{body} -- --draft --base <branch>; change its text later with pr-create --edit [N] and the same flags: gh pr create "
                 "and gh pr edit are denied, and pr-create refuses a text the PR text workflow would (first-person narration, a "
                 "changed command-line file with no doc and no Docs: none line), naming the line and the fix, before anything posts.")


def note(tree: Path, opens_pr: bool = True, root: Optional[str] = None, gated: bool = False) -> str:
    """The brief's line on the job's scratch folder (made empty here): where a script and a parent-check worktree go, the
    command that runs a script, and the calls the hook refuses that the job would otherwise try; with opens_pr, how the job
    writes its pull request text (a safety, batch or fix job's runner opens none, or the pull request is already open); with
    gated, it opens and edits the pull request through agent_tools pr-create, as the job's deny rules require."""
    fields = {"dir": prepare(tree).as_posix(), "root": root or REPO_ROOT.as_posix(), "tree": tree.as_posix(), "body": BODY_FILE}
    return (SCRATCH_NOTE + ((PR_NOTE_GATED if gated else PR_NOTE) if opens_pr else "")).format(**fields)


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
