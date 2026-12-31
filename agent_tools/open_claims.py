"""What other open pull requests claim, read through gh and the project's clone: ADR numbers and docs near the docs-size cap."""

import ast
import json
import re
import subprocess
import sys
from pathlib import Path
from typing import Callable, Dict, List, NamedTuple, Optional, Set, Tuple, Union

from agent_tools import ci, trunk
from agent_tools.precheck import PrecheckError, Result, Runner, changed_files, resolve_range, run_process
from tasks import github_host

ADR_DIR = ("docs/decisions/", "docs/adr/")
MAIN_HEADING = re.compile(r"^## ADR-(\d{4})\b", re.M)
CLAIM = re.compile(r"^([+-])## ADR-(\d{4}):")
DOCS_SIZE = "scripts/docs_size.py"
NEAR = 10
CAP_SECONDS = 30
PAGE = 100
MAX_PAGES = 30


class ClaimsError(Exception):
    """gh, git or the project's files could not answer; the message says why and the fix."""


class Pull(NamedTuple):
    number: int
    title: str
    branch: str
    head: str
    files: List[dict]


class CapRule(NamedTuple):
    lines: int
    exempt: Tuple[str, ...]
    ratchet: Dict[str, int]
    per_path: Dict[str, int] = {}

    def counted(self, path: str) -> bool:
        return path.endswith(".md") and not path.startswith(self.exempt)

    def limit(self, path: str) -> int:
        if path in self.per_path:
            return self.per_path[path]
        return self.ratchet.get(path, self.lines)


class AdrAnswer(NamedTuple):
    branch: str
    main_sha: str
    on_main: Set[int]
    claims: Dict[int, List[Tuple[Pull, str]]]
    unread: List[str]
    local: Set[int] = frozenset()
    @property
    def next(self) -> int:
        return max(self.on_main | set(self.local) | set(self.claims) | {0}) + 1


def pull_files(gh, number: int) -> List[dict]:
    files: List[dict] = []
    for page in range(1, MAX_PAGES + 1):
        got = gh.json(f"pulls/{number}/files?per_page={PAGE}&page={page}") or []
        files += got
        if len(got) < PAGE:
            break
    return files


def open_pulls(gh, keep: Callable[[str], bool]) -> List[Pull]:
    """Each open pull request with a file `keep` holds, lowest number first, with its files."""
    listed = sorted(gh.json(f"pulls?state=open&per_page={PAGE}") or [], key=lambda p: p["number"])
    pulls = [Pull(p["number"], p["title"], p["head"]["ref"], p["head"]["sha"], pull_files(gh, p["number"]))
             for p in listed]
    return [p for p in pulls if any(keep(f["filename"]) for f in p.files)]


def adr_claims(pull: Pull, adr_dir: Union[str, Tuple[str, ...]] = ADR_DIR) -> Tuple[Dict[int, str], List[str]]:
    """The numbers the pull request's ADR headings add that it does not also remove (a move or a retitle), by file."""
    added: Dict[int, str] = {}
    removed: Set[int] = set()
    unread = []
    for f in pull.files:
        name = f["filename"]
        if not (name.startswith(as_dirs(adr_dir)) and name.endswith(".md")):
            continue
        if "patch" not in f:
            if f.get("additions"):
                unread.append(f"#{pull.number} {name}: GitHub sent no patch (too large to inline): read gh pr diff "
                              f"{pull.number} for its ADR headings")
            continue
        for line in f["patch"].splitlines():
            match = CLAIM.match(line)
            if match and match.group(1) == "+":
                added.setdefault(int(match.group(2)), name)
            elif match:
                removed.add(int(match.group(2)))
    return {n: name for n, name in added.items() if n not in removed}, unread


def as_dirs(adr_dir: Union[str, Tuple[str, ...]]) -> Tuple[str, ...]:
    return (adr_dir,) if isinstance(adr_dir, str) else tuple(adr_dir)


def local_numbers(run: Runner, repo: str, adr_dir: Union[str, Tuple[str, ...]] = ADR_DIR) -> Set[int]:
    """The ADR numbers on the checked-out branch's tree (empty when unreadable): a branch not yet pushed holds its own."""
    code, out = run(["git", "-C", repo, "grep", "-h", "-E", r"^## ADR-[0-9]{4}", "HEAD", "--", *as_dirs(adr_dir)],
                    repo, None)
    return {int(n) for n in MAIN_HEADING.findall(out)} if code == 0 else set()


def main_numbers(run: Runner, repo: str, sha: str, adr_dir: Union[str, Tuple[str, ...]] = ADR_DIR) -> Set[int]:
    code, _ = run(["git", "-C", repo, "cat-file", "-e", f"{sha}^{{commit}}"], repo, None)
    if code != 0:
        raise ClaimsError(f"the clone at {repo} lacks GitHub's main {sha[:12]}: git -C {repo} fetch origin, "
                          "then run again")
    code, out = run(["git", "-C", repo, "grep", "-h", "-E", r"^## ADR-[0-9]{4}", sha, "--", *as_dirs(adr_dir)], repo, None)
    numbers = {int(n) for n in MAIN_HEADING.findall(out)} if code == 0 else set()
    if not numbers:
        raise ClaimsError(f"no '## ADR-NNNN' heading under {' or '.join(as_dirs(adr_dir))} at {sha[:12]} in {repo}: pass the project's "
                          "clone with --repo, or its ADR folder with --dir")
    return numbers


def adr_next(gh, repo: str, branch: str = "main",
             adr_dir: Union[str, Tuple[str, ...]] = ADR_DIR, run: Runner = run_process) -> AdrAnswer:
    sha = (gh.json(f"git/ref/heads/{branch}") or {}).get("object", {}).get("sha", "")
    if not sha:
        raise ClaimsError(f"GitHub has no branch {branch}")
    on_main = main_numbers(run, repo, sha, adr_dir)
    local = local_numbers(run, repo, adr_dir) - on_main
    claims: Dict[int, List[Tuple[Pull, str]]] = {}
    unread: List[str] = []
    for pull in open_pulls(gh, lambda name: name.startswith(as_dirs(adr_dir))):
        found, missed = adr_claims(pull, adr_dir)
        unread += missed
        for number, name in sorted(found.items()):
            claims.setdefault(number, []).append((pull, name))
    return AdrAnswer(branch, sha, on_main, claims, unread, local)


def collisions(answer: AdrAnswer) -> List[str]:
    out = []
    for number, holders in sorted(answer.claims.items()):
        named = " and ".join(f"#{p.number} {p.branch}" for p, _ in holders)
        if number in answer.on_main:
            out.append(f"collision: ADR-{number:04d} is on {answer.branch} and {named} adds it: renumber it to "
                       f"ADR-{answer.next:04d}")
        elif len(holders) > 1:
            out.append(f"collision: ADR-{number:04d} is claimed by {named}: all but one renumber, from "
                       f"ADR-{answer.next:04d}")
    return out


def describe_adr(answer: AdrAnswer) -> List[str]:
    pending = {n: h for n, h in answer.claims.items() if n not in answer.on_main}
    here = f"; this branch holds ADR-{max(answer.local):04d}" if answer.local else ""
    out = [f"adr-next: ADR-{answer.next:04d} (trunk {answer.branch} {answer.main_sha[:12]} ends at "
           f"ADR-{max(answer.on_main):04d}{here}; {len(pending)} more claimed by open pull requests)"]
    out += [f"  ADR-{n:04d}: " + ", ".join(f"#{p.number} {p.branch} ({name})" for p, name in holders)
            for n, holders in sorted(pending.items())]
    out += [f"  {line}" for line in collisions(answer)]
    out += [f"  not read: {line}" for line in answer.unread]
    return out


def adr_status(answer: AdrAnswer) -> int:
    return 1 if collisions(answer) or answer.unread else 0


def adr_json(answer: AdrAnswer) -> dict:
    return {"next": answer.next, "branch": answer.branch, "main_sha": answer.main_sha,
            "main_highest": max(answer.on_main),
            "branch_highest": max(answer.local) if answer.local else None,
            "claims": [{"adr": n, "pull": p.number, "branch": p.branch, "file": name}
                       for n, holders in sorted(answer.claims.items()) for p, name in holders],
            "collisions": collisions(answer), "unread": answer.unread}


CAP_CHILD = (
    "import importlib.util, json, sys\n"
    "spec = importlib.util.spec_from_file_location('docs_size_cap', sys.argv[1])\n"
    "module = importlib.util.module_from_spec(spec)\n"
    "spec.loader.exec_module(module)\n"
    "print(json.dumps({p: int(module.cap(p)) for p in sys.argv[2:]}))\n"
)


def script_caps(repo: str, paths: List[str]) -> Dict[str, int]:
    """The script's cap(path) for each path, read in an isolated child so its code never runs in this process."""
    argv = [sys.executable, "-I", "-c", CAP_CHILD, str(Path(repo) / DOCS_SIZE), *paths]
    try:
        done = subprocess.run(argv, cwd=repo, capture_output=True, text=True, check=False, timeout=CAP_SECONDS)
        if done.returncode != 0:
            raise ValueError(done.stderr.strip().splitlines()[-1] if done.stderr.strip() else "exit " + str(done.returncode))
        found = json.loads(done.stdout.strip().splitlines()[-1])
    except (OSError, subprocess.SubprocessError, ValueError, IndexError) as exc:
        raise ClaimsError(f"{DOCS_SIZE} cap(path) could not be read in {repo}: {exc}") from None
    return {p: n for p, n in found.items() if isinstance(n, int)}


def cap_rule(repo: str, paths: Tuple[str, ...] = ()) -> CapRule:
    """The project's own docs-size cap: LINES, EXEMPT and any RATCHET, read from its script's assignments, and
    its cap(path) for each of `paths` when it defines one."""
    try:
        tree = ast.parse((Path(repo) / DOCS_SIZE).read_text(encoding="utf-8"))
    except (OSError, SyntaxError, ValueError) as exc:
        raise ClaimsError(f"cannot read {DOCS_SIZE} in {repo}: {exc}") from None
    values = {}
    has_cap = any(isinstance(n, ast.FunctionDef) and n.name == "cap" for n in tree.body)
    for node in tree.body:
        if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
            try:
                values[node.targets[0].id] = ast.literal_eval(node.value)
            except ValueError:
                continue
    lines, exempt, ratchet = values.get("LINES"), values.get("EXEMPT", ()), values.get("RATCHET", {})
    if not isinstance(lines, int) or not isinstance(ratchet, dict):
        raise ClaimsError(f"{DOCS_SIZE} has no LINES = <number>: update cap_rule in agent_tools/open_claims.py")
    rule = CapRule(lines, (exempt,) if isinstance(exempt, str) else tuple(exempt), ratchet)
    counted = [p for p in paths if rule.counted(p)]
    if has_cap and counted:
        rule = rule._replace(per_path=script_caps(repo, counted))
    return rule


def line_count(repo: str, path: str) -> Optional[int]:
    try:
        return (Path(repo) / path).read_bytes().count(b"\n")
    except OSError:
        return None


def cap_collisions(repo: str, changed: List[str], pulls: List[Pull], rule: CapRule, own: Tuple[str, str]
                   ) -> List[str]:
    """A line for each counted doc the range changes, near or past its cap, that another open pull request edits."""
    out = []
    for path in (p for p in changed if rule.counted(p)):
        lines, limit = line_count(repo, path), rule.limit(path)
        if lines is None:
            continue
        for pull in pulls:
            if pull.head == own[0] or pull.branch == own[1]:
                continue
            for f in (f for f in pull.files if f["filename"] == path):
                both = lines + f["additions"] - f["deletions"]
                if lines >= limit - NEAR or both > limit:
                    out.append(f"{path}: {lines} lines here, the cap is {limit} ({DOCS_SIZE}); #{pull.number} "
                               f"{pull.branch} also edits it (+{f['additions']} -{f['deletions']}, about {both} "
                               "with both): the second to merge cuts it back to the cap")
    return out


def precheck_results(repo: str, spec: str, github: str, run: Runner = run_process, gh=None,
                     host: str = github_host.DEFAULT_HOST) -> List[Result]:
    """The docs-cap warning precheck prints, or one note saying the open pull requests were not read."""
    if not (Path(repo) / DOCS_SIZE).is_file():
        return []
    try:
        base, head, _ = resolve_range(run, repo, spec)
        changed = changed_files(run, repo, base, head)
        rule = cap_rule(repo, tuple(changed))
        changed = [p for p in changed if rule.counted(p)]
        if not changed:
            return []
        code, branch = run(["git", "-C", repo, "symbolic-ref", "--short", "-q", "HEAD"], repo, None)
        if gh is None and not trunk.has_remote(run, repo):
            raise ClaimsError("no origin remote")
        pulls = open_pulls(gh or ci.Gh(github, host=host), changed.__contains__)
        found = cap_collisions(repo, changed, pulls, rule, (head, branch.strip() if code == 0 else ""))
    except (PrecheckError, ClaimsError, ci.CiError, ValueError, KeyError, TypeError) as exc:
        return [Result("docs-cap", "note", [f"other open pull requests not read: {exc}"])]
    return [Result("docs-cap", "warn", found)] if found else []
