"""The working form a dispatcher job's refusal adds to its message: the call it tried, rewritten the way that passes, with the job's own scratch folder filled in (standard library only; the deny hook loads it on a refusal)."""

import os
import re
import subprocess
from pathlib import Path
from typing import Callable, Dict, Optional

ROOT = Path(__file__).resolve().parents[2].as_posix()
SCRATCH = ".scratch"
TOP_SECONDS = 2
RUN_FIX = "write the script to a file with the Write tool and run the file"
TEST_ROOT = re.compile(r"(?<![\w.-])ctest(?:\.exe)?(?![\w.-])")
VERIFY_ARGS = re.compile(r"(?<![\w.-])verify\.sh(?![\w.-])([^;&|\n]*)")
TESTS_REGEX = re.compile(r"""(?:^|\s)(?:-R|--tests-regex)(?:\s+|=)("[^"\n]*"|'[^'\n]*'|[^\s;&|]+)""")
REDIRECTS = re.compile(r"""("[^"\n]*"|'[^'\n]*')|(?:\d|&)?(?:>>?|<)(?:&\d+|&-|\s*(?:"[^"\n]*"|'[^'\n]*'|[^\s;&|<>]+))""")
VERIFY = "bash scripts/verify-turn.sh"


def scratch_folder(cwd: str) -> str:
    """The scratch folder of the worktree cwd is in (<parent of the worktree>/.scratch/<its name>), or a placeholder when git finds none."""
    try:
        done = subprocess.run(["git", "--no-optional-locks", "-C", cwd or ".", "rev-parse", "--show-toplevel"], capture_output=True,
                              text=True, timeout=TOP_SECONDS)
        top = Path(done.stdout.strip()) if done.returncode == 0 and done.stdout.strip() else None
    except (OSError, subprocess.SubprocessError):
        top = None
    return (top.parent / SCRATCH / top.name).as_posix() if top else "<your scratch folder>"


def script(data: dict) -> str:
    folder = scratch_folder(str(data.get("cwd") or ""))
    return (f"{RUN_FIX}: Write the script to {folder}/<name>.py, then run python {ROOT}/scripts/run_tasks.py scratch-run "
            f"{folder}/<name>.py [args] (it runs from your worktree, with no cd and no sys.path line)")


def verify(data: dict) -> str:
    """The verify-turn command for the ctest or verify.sh call that was tried, its redirects left out (a quoted word kept)."""
    command = str((data.get("tool_input") or {}).get("command") or "")
    ran = TEST_ROOT.search(command)
    if ran:
        pattern = TESTS_REGEX.search(re.split(r"[;&|\n]", command[ran.end():], maxsplit=1)[0])
        return f"run it as {VERIFY} --tests-only" + (f" -R {pattern.group(1)}" if pattern else "")
    found = VERIFY_ARGS.search(REDIRECTS.sub(lambda m: m.group(1) or " ", command))
    args = " ".join((found.group(1) if found else "").split())
    return f"run it as {VERIFY}" + (f" {args}" if args else "") + " (verify.sh itself is refused)"


def sed(data: dict) -> str:
    return "sed -i passes on a file git does not track, named by a plain path (a scratch file, the pull request body file)"


def main_checkout(data: dict) -> str:
    return ("a read of the records or the runtime snapshot passes: ls, cat, grep, head or tail from your worktree, or git "
            "-C <path under mcp_records> log, show, diff or status")


HINTS: Dict[str, Callable[[dict], str]] = {
    "script-in-shell-string": script, "job-python-stdin-bare": script, "verify-and-ctest": verify, "sed-in-place": sed, "job-no-main-checkout-git": main_checkout,
}


def hint(rule_id: str, data: dict) -> Optional[str]:
    """The hint for a rule's refusal, None when the rule has none or the hint cannot be made (a refusal never fails on it)."""
    make = HINTS.get(rule_id)
    if make is None or not os.environ.get("LLMORCH_JOB_DENY_FILE", "").strip():
        return None
    try:
        return make(data)
    except Exception:  # trap: a hint is advice; a fault in it must leave the refusal as it was
        return None
