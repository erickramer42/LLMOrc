"""gh pr create and gh pr edit behind the prose rules and, where the repository has scripts/docs_map.py, its docs map check: a title or body a rule hits, or a changed command-line file with no doc, is refused before anything posts."""

import os
import re
import subprocess
import sys
from pathlib import Path
from typing import List, Optional

from agent_tools import prose_check, prose_tells
from tasks import github_host, job_guard, stop_writes

DOCS_SCRIPT = "scripts/docs_map.py"
ERROR_MARK = re.compile(r"^::error[^:]*::")

TEXT_FLAGS = ("-t", "-b", "-F", "-f", "-e", "-w", "-T", "--title", "--body", "--body-file", "--fill", "--editor",
              "--web", "--template")
VALUE_SHORTS = "aBHlmprR"
FLAG_FIX = "pass the text with --title and --body-file only, so the rules read what posts"


def _short_text(arg: str) -> bool:
    """Whether a short-flag group sets text, read as gh reads it: each letter is a flag until one that takes a value,
    whose value is the rest of the group, so `-dtNew` is -d -t New and `-Bdev` is -B dev."""
    for c in arg[1:]:
        if f"-{c}" in TEXT_FLAGS:
            return True
        if c in VALUE_SHORTS or not c.isalpha():
            return False
    return False


def own_text_flag(gh_args: List[str]) -> Optional[str]:
    """The first extra flag that would set the title or body (or skip them) outside the checked text."""
    for arg in gh_args:
        flag = arg.split("=", 1)[0]
        short = arg.startswith("-") and not arg.startswith("--") and _short_text(arg)
        if flag in TEXT_FLAGS or flag.startswith("--fill") or short:
            return arg
    return None


def bases_of(gh_args: List[str]) -> List[str]:
    """Every branch the extra flags name as the base, in order: --base X, --base=X, -B X, -BX, -B=X, and -B inside a
    short-flag group as gh reads it (`-dBX` is -d -B X); empty when none."""
    out, skip = [], False
    for i, arg in enumerate(gh_args):
        if skip:
            skip = False
        elif arg == "--base" and i + 1 < len(gh_args):
            out.append(gh_args[i + 1])
            skip = True
        elif arg.startswith("--base="):
            out.append(arg.split("=", 1)[1])
        elif arg.startswith("-") and not arg.startswith("--"):
            for j, c in enumerate(arg[1:], 1):
                if c == "B":
                    rest = arg[j + 1:].removeprefix("=")
                    if rest:
                        out.append(rest)
                    elif i + 1 < len(gh_args):
                        out.append(gh_args[i + 1])
                        skip = True
                    break
                if c in VALUE_SHORTS or not c.isalpha():
                    break
    return out


def base_of(gh_args: List[str]) -> Optional[str]:
    """The branch the extra flags name as the base (--base X, --base=X, -B X, -BX), the first one; None when none."""
    return next(iter(bases_of(gh_args)), None)


def base_lines(gh_args: List[str], allowed: List[str]) -> List[str]:
    """The refusal lines for a job's pull request whose --base is not one of `allowed` (the right one first), empty when every
    base given is allowed or none is."""
    bad = next((b for b in bases_of(gh_args) if b not in allowed), None)
    if bad is None:
        return []
    return [f"--base {bad}: a dispatcher job's pull request targets {allowed[0]}"
            + (f" (or {', '.join(allowed[1:])})" if len(allowed) > 1 else "") + f", never {bad}",
            f"fix: pass --base {allowed[0]}, or leave --base out"]


def _git(repo: str, args: List[str], run) -> Optional[str]:
    done = run(["git", "-C", repo, *args], capture_output=True, check=False)
    out = (done.stdout or b"").decode("utf-8", "replace").strip()
    return out if done.returncode == 0 and out else None


def base_ref(repo: str, base: Optional[str], run=subprocess.run) -> Optional[str]:
    """The ref the branch is compared with: origin/<base>, else <base>, else the remote's default branch."""
    names = [base] if base else [(_git(repo, ["symbolic-ref", "--short", "refs/remotes/origin/HEAD"], run) or "").split("/", 1)[-1]]
    for name in filter(None, names):
        for ref in (f"origin/{name}", name):
            if _git(repo, ["rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}"], run):
                return ref
    return None


def docs_refusal(repo: str, body: str, base: Optional[str], run=subprocess.run) -> List[str]:
    """The lines refusing a branch whose changed command-line file has no doc touched and no Docs: none line in the body,
    from the repository's own scripts/docs_map.py check; empty when it passes or the repository has no such script."""
    script = (Path(repo) / DOCS_SCRIPT).resolve()
    if not script.is_file():
        return []
    ref = base_ref(repo, base, run)
    if ref is None:
        return [f"docs map: no base branch to compare with ({base or 'the default branch'})",
                f"fix: git fetch origin {base or '<base>'}, or pass --base <branch>"]
    done = run([sys.executable, str(script), "check", ref, "HEAD"], capture_output=True, check=False, cwd=repo,
               env={**os.environ, "PR_BODY": body})
    text = (done.stdout or b"").decode("utf-8", "replace") + (done.stderr or b"").decode("utf-8", "replace")
    return docs_lines(done.returncode, text)


def docs_lines(code: int, text: str) -> List[str]:
    """The refusal lines of a docs_map.py check that exited `code` with output `text`; empty when it passed."""
    if code == 0:
        return []
    lines = [ERROR_MARK.sub("", line).strip() for line in text.splitlines() if line.strip()]
    return ["pull request docs map refused: " + (lines[0] if lines else f"docs_map.py exited {code}"),
            *lines[1:], "fix: touch the mapped doc, or add a line `Docs: none (<why>)` to the body, then rerun"]


def _pr_base(repo: str, edit: str, run, host: str = github_host.DEFAULT_HOST) -> Optional[str]:
    """The base branch of the pull request an edit changes, through gh: pull request N, or with no number the current
    branch's (which gh resolves); None when gh cannot say."""
    done = run(["gh", "pr", "view", *([edit] if edit else []), "--json", "baseRefName", "--jq", ".baseRefName"],
               capture_output=True, check=False, cwd=repo, **github_host.gh_kwargs(host))
    return (done.stdout or b"").decode("utf-8", "replace").strip() or None if done.returncode == 0 else None


def create(repo: str, title: str, body: str, gh_args: List[str], run=subprocess.run, edit: Optional[str] = None,
           host: str = github_host.DEFAULT_HOST) -> int:
    """0 and gh's output when the pull request posted (or, with edit, was edited: edit is its number or "" for the current
    branch's) on the host (the project's github_host); 1 with the findings or gh's error and nothing posted. In a dispatcher job whose runner named its bases
    (job_guard.own_bases), a --base outside them is refused, naming the right one, a create with no --base gets the right one
    (gh's default is the repository's default branch), and an edit that names a base outside them is refused too."""
    extra = prose_tells.load_extra(repo)
    lines = prose_check.refusal(title, body, extra)
    bad = own_text_flag(gh_args)
    if bad:
        lines += [f"{bad}: gh would set the text outside the rules", f"fix: {FLAG_FIX}"]
    allowed = job_guard.own_bases()
    wrong = base_lines(gh_args, allowed) if allowed else []
    lines += wrong
    if allowed and edit is None and not bases_of(gh_args):
        gh_args = [*gh_args, "--base", allowed[0]]
    if (Path(repo) / DOCS_SCRIPT).is_file() and not wrong:
        base = base_of(gh_args)
        if edit is not None and not base:
            base = _pr_base(repo, edit, run, host)
            if base is None:
                label = f"pull request {edit}" if edit else "this branch's pull request"
                lines.append(f"docs map: cannot read {label}'s base; pass --base <branch>")
        if edit is None or base:
            lines += docs_refusal(repo, body, base)
    if lines:
        print("\n".join(lines + ["nothing posted"]), file=sys.stderr)
        return 1
    try:
        stop_writes.check("pr-create")
    except stop_writes.WritesStopped as exc:
        print(f"{exc}\nnothing posted", file=sys.stderr)
        return 1
    verb = ["gh", "pr", "create"] if edit is None else ["gh", "pr", "edit", *([edit] if edit else [])]
    done = run([*verb, "--title", title, "--body-file", "-", *gh_args], input=body.encode("utf-8"),
               capture_output=True, check=False, cwd=repo, **github_host.gh_kwargs(host))
    print((done.stdout or b"").decode("utf-8", "replace").strip())
    if done.returncode:
        print((done.stderr or b"").decode("utf-8", "replace").strip()[:300] or f"gh exited {done.returncode}", file=sys.stderr)
    return 1 if done.returncode else 0
