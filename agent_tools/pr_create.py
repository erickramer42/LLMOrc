"""gh pr create behind the prose rules: a title or body a rule hits is refused before anything posts."""

import re
import subprocess
import sys
from typing import List, Optional

from agent_tools import prose_check, prose_tells
from tasks import stop_writes

TEXT_FLAGS = ("-t", "-b", "-F", "-f", "-e", "-w", "-T", "--title", "--body", "--body-file", "--fill", "--editor",
              "--web", "--template")
BUNDLE = re.compile(r"-[A-Za-z]{2,}")
FLAG_FIX = "pass the text with --title and --body-file only, so the rules read what posts"


def own_text_flag(gh_args: List[str]) -> Optional[str]:
    """The first extra flag that would set the title or body (or skip them) outside the checked text."""
    for arg in gh_args:
        flag = arg.split("=", 1)[0]
        bundled = BUNDLE.fullmatch(flag) and any(f"-{c}" in TEXT_FLAGS for c in flag[1:])
        if flag in TEXT_FLAGS or flag.startswith("--fill") or bundled or (len(arg) > 2 and arg[:2] in ("-t", "-b", "-F")):
            return arg
    return None


def create(repo: str, title: str, body: str, gh_args: List[str], run=subprocess.run) -> int:
    """0 and gh's output when the pull request posted; 1 with the findings or gh's error and nothing posted."""
    extra = prose_tells.load_extra(repo)
    lines = prose_check.refusal(title, body, extra)
    bad = own_text_flag(gh_args)
    if bad:
        lines += [f"{bad}: gh would set the text outside the rules", f"fix: {FLAG_FIX}"]
    if lines:
        print("\n".join(lines + ["nothing posted"]), file=sys.stderr)
        return 1
    try:
        stop_writes.check("pr-create")
    except stop_writes.WritesStopped as exc:
        print(f"{exc}\nnothing posted", file=sys.stderr)
        return 1
    done = run(["gh", "pr", "create", "--title", title, "--body-file", "-", *gh_args], input=body.encode("utf-8"),
               capture_output=True, check=False, cwd=repo)
    print((done.stdout or b"").decode("utf-8", "replace").strip())
    if done.returncode:
        print((done.stderr or b"").decode("utf-8", "replace").strip()[:300] or f"gh exited {done.returncode}", file=sys.stderr)
    return 1 if done.returncode else 0
