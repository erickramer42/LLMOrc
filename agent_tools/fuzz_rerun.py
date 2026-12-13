"""Reruns a CI fuzz crash's unit on a local Linux toolchain (WSL on Windows); reports what is missing instead of building one."""

import shlex
import subprocess
import sys

from agent_tools import fuzz, fuzz_log
from agent_tools.logtext import clean_lines, shorten

TOOLS = ("clang", "clang++", "cmake", "make")
LINK_CHECK = ("printf 'extern \"C\" int LLVMFuzzerTestOneInput(const unsigned char*, unsigned long)"
              "{return 0;}\n' | clang++ -fsanitize=fuzzer -x c++ - -o /dev/null")
TAIL = 6
TIMEOUT = 1800


def _shell(script: str) -> list[str]:
    return ["wsl", "--", "bash", "-c", script] if sys.platform == "win32" else ["bash", "-c", script]


def _path(path: str, run) -> str:
    """The path as the Linux side sees it: WSL's wslpath on Windows, unchanged elsewhere."""
    if sys.platform != "win32":
        return path
    out = run(["wsl", "--", "wslpath", "-a", path], capture_output=True, check=False)
    text = (out.stdout or b"").decode("utf-8", "replace").strip()
    if out.returncode != 0 or not text:
        raise fuzz.FuzzError(f"WSL cannot map {path}: wslpath said {(out.stderr or b'')[:120]!r}")
    return text


def head_of(checkout: str, run) -> str:
    out = run(["git", "-C", checkout, "rev-parse", "HEAD"], capture_output=True, check=False)
    return (out.stdout or b"").decode("utf-8", "replace").strip() if out.returncode == 0 else ""


def missing(run) -> list[str]:
    """The tools and the libFuzzer runtime the Linux side lacks; empty when it can build and run a harness."""
    probe = " ".join(f"command -v {t} >/dev/null || echo {t};" for t in TOOLS) + f" {LINK_CHECK} 2>/dev/null " \
            "|| echo libFuzzer-runtime"
    if sys.platform == "win32" and not _has_wsl(run):
        return ["WSL (wsl.exe)"]
    out = run(_shell(probe), capture_output=True, check=False)
    return (out.stdout or b"").decode("utf-8", "replace").split()


def _has_wsl(run) -> bool:
    try:
        return run(["wsl", "--status"], capture_output=True, check=False).returncode == 0
    except OSError:
        return False


def rerun(rep: fuzz.Report, checkout: str, timeout: int = TIMEOUT, run=subprocess.run) -> list[str]:
    """Builds the harness in the checkout's build tree and runs the saved unit; the result's lines."""
    found = rep.founds[0]
    if not found.saved:
        raise fuzz.FuzzError(f"{found.harness} has no unit saved to rerun: --harness names another")
    sha = rep.run.get("head_sha") or ""
    here = head_of(checkout, run)
    if not sha or not here.startswith(sha[:12]):
        raise fuzz.FuzzError(f"{checkout} is at {here[:8] or 'no commit'}, the run's commit is {sha[:8]}: "
                             f"check that commit out there (a worktree of it) and pass --checkout")
    lacking = missing(run)
    if lacking:
        raise fuzz.FuzzError(f"cannot rerun here, missing: {', '.join(lacking)}; no toolchain is built "
                             "by the tool: install them or run the repro command on a Linux machine")
    unit = _path(found.saved, run)
    script = f"cd {shlex.quote(_path(checkout, run))} && " + " && ".join(
        [x.format(harness=found.harness) for x in rep.config["build"]]
        + [rep.config["run"].format(harness=found.harness, unit=shlex.quote(unit))]) + " 2>&1"
    try:
        out = run(_shell(script), capture_output=True, check=False, timeout=timeout or None)
    except subprocess.TimeoutExpired:
        raise fuzz.FuzzError(f"the rerun took more than {timeout} s and was stopped: raise --timeout") from None
    lines = clean_lines((out.stdout or b"").decode("utf-8", "replace"))
    crash = fuzz_log.parse(lines)
    if out.returncode == 0:
        return [f"rerun {found.harness}: not reproduced, the unit passes at {sha[:8]}"]
    if not crash.found:
        tail = [shorten(x.strip(), 160) for x in lines if x.strip()][-TAIL:]
        return [f"rerun {found.harness}: exit {out.returncode} with no verdict (the build or the start failed)"] + [
            f"  {x}" for x in tail]
    return [f"rerun {found.harness}: reproduced at {sha[:8]}: {crash.kind}"] + [f"  {x}" for x in crash.detail +
                                                                                 crash.frames]
