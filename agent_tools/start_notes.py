"""The claims in a notes file's section (shas, branches, pull requests, paths) checked against the repository, GitHub and the disk (ADR-0122)."""

import json
import re
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Optional

from tasks import github_host

SHA = re.compile(r"(?<![\w/.#-])(?=[0-9a-f]*\d)(?=[0-9a-f]*[a-f])[0-9a-f]{7,40}(?![\w-])")
PREFIXES = ("feat", "fix", "test", "docs", "refactor", "chore", "ci", "hotfix", "integ", "land", "perf", "build", "revert")
FILE_END = re.compile(r"\.(?:md|py|json|txt|sh|ps1|yml|yaml|toml|cpp|h|hpp|cmake|ini|log|jsonl)$")
PR_REF = re.compile(r"(?<![\w/#])#(\d+)(?!\d)")
AFTER = re.compile(r"\b(?:since|after|from|by|via|of|before)\s+$")
PATH = re.compile(r"(?<![\w/.])(?:[A-Za-z]:[\\/]|\.\./)[^\s`'\",;()<>*{}|]+")
OPEN = re.compile(r"\bopen\b", re.IGNORECASE)
DONE = re.compile(r"\b(?:merged|closed|landed)\b", re.IGNORECASE)
SEGMENT = re.compile(r";\s*|\.\s+")
HEADING = re.compile(r"^(#+)\s+(.*)$")
DISPATCH = "dispatch/"
MAX_SHAS = 60
PULLS = 200


@dataclass
class Stale:
    kind: str
    claim: str
    why: str
    fix: str


@dataclass
class Checked:
    shas: int = 0
    branches: int = 0
    pulls: int = 0
    paths: int = 0
    unchecked: int = 0
    note: str = ""


def section(text: str, name: str) -> Optional[str]:
    """The lines under the first heading that starts with the name, up to a heading of the same or a higher level."""
    lines, out, level = text.splitlines(), [], 0
    for line in lines:
        head = HEADING.match(line)
        if level:
            if head and len(head.group(1)) <= level:
                break
            out.append(line)
        elif head and head.group(2).lower().startswith(name.lower()):
            level = len(head.group(1))
    return "\n".join(out) if level else None


def _git(root: Path, args: list, data: Optional[str] = None) -> subprocess.CompletedProcess:
    return subprocess.run(["git", "--no-optional-locks", "-C", str(root), *args], input=data, capture_output=True,
                          text=True, encoding="utf-8", errors="replace", check=False)


def _unique(items) -> list:
    return list(dict.fromkeys(items))


def _shas(text: str) -> list:
    return _unique(SHA.findall(text))


def _branches(text: str, root: Path, prefixes: tuple) -> list:
    found = re.finditer(rf"(?<![\w/.-])((?:{'|'.join(map(re.escape, prefixes))})/[\w./-]*[\w])", text)
    names = [m.group(1) for m in found]
    return _unique(n for n in names if not FILE_END.search(n) and not (root / n).exists())


def _paths(text: str, root: Path) -> list:
    out = []
    for m in PATH.finditer(text):
        if text[m.end():m.end() + 1] in ("<", "*", "{", "["):
            continue
        out.append(m.group(0).rstrip(".:"))
    return _unique(out)


def _check_shas(root: Path, trunk: str, shas: list) -> list:
    stale = []
    out = _git(root, ["cat-file", "--batch-check"], "".join(f"{s}^{{commit}}\n" for s in shas)).stdout.splitlines()
    for sha, line in zip(shas, out):
        if line.endswith(" missing") or "ambiguous" in line:
            stale.append(Stale("sha", sha, "not a commit in this clone", "git fetch; if still missing it is not a sha or was rewritten: drop it or cite the sha that replaced it"))
        elif _git(root, ["merge-base", "--is-ancestor", sha, trunk]).returncode == 1:
            stale.append(Stale("sha", sha, f"exists but is not on {trunk}", f"it was rewritten or has not landed: cite the sha on {trunk} or the branch that holds it"))
    return stale


def _check_branches(root: Path, branches: list) -> list:
    refs = _git(root, ["for-each-ref", "--format=%(refname:short)", "refs/heads", "refs/remotes/origin"]).stdout.split()
    known = {r.removeprefix("origin/") for r in refs}
    return [Stale("branch", b, "no such branch locally or on origin", "it was merged or deleted: drop the claim, or cite the merge sha")
            for b in branches if b not in known]


def _check_paths(root: Path, paths: list) -> list:
    return [Stale("path", p, "does not exist", "git worktree list names the live worktrees; update or drop the claim")
            for p in paths if not (root / p).exists()]


def pulls(github: Optional[str], root: Path, run: Callable = subprocess.run, host: str = github_host.DEFAULT_HOST) -> dict:
    """{number: state} of the last PULLS pull requests in any state, from one gh pr list call; raises OSError or ValueError."""
    repo = ["--repo", github] if github else []
    out = run(["gh", "pr", "list", *repo, "--state", "all", "--limit", str(PULLS), "--json", "number,state"],
              capture_output=True, check=False, cwd=root, **github_host.gh_kwargs(host))
    if out.returncode != 0:
        raise ValueError("gh pr list failed: " + (out.stderr or b"").decode("utf-8", "replace").strip()[:200])
    return {p["number"]: p["state"] for p in json.loads(out.stdout.decode("utf-8") or "[]")}


def _check_pulls(text: str, states: dict) -> tuple:
    stale, seen = [], set()
    for segment in SEGMENT.split(text.replace("\n", ". ")):
        open_, done = bool(OPEN.search(segment)), bool(DONE.search(segment))
        for m in PR_REF.finditer(segment):
            number = int(m.group(1))
            if AFTER.search(segment[:m.start()]) or number not in states or number in seen or open_ == done:
                continue
            state = states[number]
            if open_ and state != "OPEN":
                stale.append(Stale("pr", f"#{number}", f"claimed open, GitHub says {state.lower()}", "update the line to merged or closed, or drop it"))
                seen.add(number)
            elif done and state == "OPEN":
                stale.append(Stale("pr", f"#{number}", "claimed merged or closed, GitHub says open", "update the line to open, or drop it"))
                seen.add(number)
    return stale, sorted({int(n) for n in PR_REF.findall(text)} & set(states))


def _trim(text: str, root: Path, trunk: str, max_bytes: Optional[int]) -> list:
    stale, budget = [], MAX_SHAS
    size = len(text.encode("utf-8"))
    if max_bytes and size > max_bytes:
        stale.append(Stale("size", f"{size} bytes", f"over the {max_bytes} byte cap", "move landed history to git, lane rows to the board, open work to the roadmap"))
    for line in text.splitlines():
        if not DONE.search(line):
            continue
        for sha in _shas(line)[:budget]:
            budget -= 1
            if _git(root, ["merge-base", "--is-ancestor", sha, trunk]).returncode == 0:
                stale.append(Stale("landed", sha, f"{sha} is already on {trunk}", "history is in git: drop the line"))
                break
    return stale


def check(text: str, root: Path, trunk: str, states: Optional[dict], prefixes: tuple = PREFIXES, max_bytes: Optional[int] = None) -> tuple:
    """(stale claims, what was checked) for the section's text; states None leaves the pull requests unchecked, max_bytes None sets no size cap."""
    shas, branches, paths = _shas(text), _branches(text, root, prefixes), _paths(text, root)
    stale = _check_shas(root, trunk, shas[:MAX_SHAS]) + _check_branches(root, branches) + _check_paths(root, paths)
    stale += _trim(text, root, trunk, max_bytes)
    done = Checked(min(len(shas), MAX_SHAS), len(branches), 0, len(paths))
    if len(shas) > MAX_SHAS:
        done.note = f"{len(shas) - MAX_SHAS} shas past the first {MAX_SHAS} not checked"
    if states is not None:
        found, checked = _check_pulls(text, states)
        stale += found
        done.pulls = len(checked)
    done.unchecked = len({int(n) for n in PR_REF.findall(text)}) - done.pulls
    return stale, done


def _worktrees(root: Path) -> list:
    out, paths = _git(root, ["worktree", "list", "--porcelain"]).stdout.splitlines(), []
    paths = [Path(line.removeprefix("worktree ")) for line in out if line.startswith("worktree ")]
    return paths[1:]


def _named(text: str, name: str) -> bool:
    """Whether the text names it whole; a dispatch/<name> branch is also named by <name> alone."""
    text = text.replace("\\", "/")
    names = [name, *([name.removeprefix(DISPATCH)] if name.startswith(DISPATCH) else [])]
    return any(re.search(rf"(?<![\w/.-]){re.escape(n)}(?![\w-])", text) for n in names)


def unnamed(text: str, root: Path, trunk: str) -> list:
    """A Stale for each linked worktree and each local or origin branch not merged into the trunk that the text does not name."""
    missing = []
    for path in _worktrees(root):
        if not (_named(text, path.name) or _named(text, path.as_posix())):
            missing.append(Stale("worktree", path.as_posix(), "open and not named in the notes", f"name {path.name} in the notes or git worktree remove it"))
    heads = _git(root, ["for-each-ref", "--no-merged", trunk, "--format=%(refname)", "refs/heads", "refs/remotes/origin"]).stdout.split()
    names = _unique(r.removeprefix("refs/heads/").removeprefix("refs/remotes/origin/") for r in heads)
    for name in names:
        if name not in (trunk.removeprefix("origin/"), "HEAD") and not _named(text, name):
            missing.append(Stale("branch", name, "not landed on " + trunk + " and not named in the notes", f"name {name} in the notes or land/delete it"))
    return missing
