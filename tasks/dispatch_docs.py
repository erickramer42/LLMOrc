"""A docs job builds nothing: no dispatch.prepare, no build slot, a brief that verifies with the docs lint and precheck only, and an end check that refuses a diff the project's docs-only rule does not pass (ADR-0143)."""

import re
import subprocess
from pathlib import Path
from typing import Callable, Optional

from tasks import dispatch_state
from tasks.dispatch_config import Config

VERDICT = re.compile(r"(?m)^docs_only=(true|false)\s*$")
REASON = re.compile(r"(?m)^reason=(.*?)\s*$")
TAIL_CHARS = 300
NOTE = ("This is a docs job: it builds nothing, so it takes no build slot. Run no build and no test suite; verify with {lint}"
        "`precheck origin/{trunk}..HEAD` only, and change docs only: the end check refuses this job when its diff is not "
        "docs-only by the project's rule. This replaces any build or test step above.")


def active(cfg: Config, rec: dict) -> bool:
    """Whether the job is a docs job the project has a docs-only rule for: its line is tagged docs or sits in area=docs."""
    return cfg.docs is not None and dispatch_state.is_docs(rec)


def note(cfg: Config, rec: dict) -> str:
    """The line a docs job's brief carries in place of its build and test steps; empty for any other job."""
    if not active(cfg, rec):
        return ""
    lint = f"the docs lint (`{' '.join(cfg.docs.lint)}`) and " if cfg.docs.lint else ""
    return NOTE.format(lint=lint, trunk=cfg.trunk)


def _blocked(rec: dict, found: dict, why: str) -> dict:
    return {"state": "blocked", "pr": found.get("pr"), "head": found.get("head"), "note": f"docs job: {why}"}


def refuse(cfg: Config, rec: dict, found: dict, tree: Path, run: Callable = subprocess.run) -> Optional[dict]:
    """The blocked change of a docs job whose draft pull request the project's docs-only rule does not pass or cannot judge;
    None for any other job and for a diff that passes. The rule's command runs in the job's worktree with {base} the trunk and
    {head} the pushed head, and says docs_only=true on a line of its own when the diff is docs alone."""
    if not active(cfg, rec) or found.get("state") != "draft":
        return None
    base, head = f"origin/{cfg.trunk}", found.get("head") or "HEAD"
    words = [w.replace("{base}", base).replace("{head}", head) for w in cfg.docs.only]
    try:
        done = run(words, cwd=str(tree), capture_output=True, text=True, encoding="utf-8", errors="replace",
                   timeout=cfg.docs.timeout_min * 60)
    except subprocess.TimeoutExpired:
        return _blocked(rec, found, f"the docs-only rule ({words[0]}) ran over {cfg.docs.timeout_min} min, so the diff is unjudged")
    except (OSError, subprocess.SubprocessError) as exc:
        return _blocked(rec, found, f"the docs-only rule could not start {words[0]}: {exc}")
    out = done.stdout or ""
    verdict, reason = VERDICT.search(out), REASON.search(out)
    if done.returncode == 0 and verdict and verdict.group(1) == "true":
        return None
    if verdict and reason:
        return _blocked(rec, found, f"its diff is not docs-only ({reason.group(1)[:TAIL_CHARS]}): move the other changes to a job of their own")
    tail = " ".join((out + (done.stderr or "")).split())[-TAIL_CHARS:]
    return _blocked(rec, found, f"the docs-only rule ({words[0]}) exited {done.returncode} with no readable verdict, so the diff is unjudged: {tail}")
