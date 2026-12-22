"""The projects a task can name, from a local projects.json (git-ignored;
projects.example.json shows the shape), and what a task reads from them:
the checkout at a commit, the rule files whose paths match, the files read
from the working tree, and the denylist.

Reads files and runs git (argument lists, no shell); no network.
"""

import fnmatch
import hashlib
import json
import os
import re
import shlex
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Dict, List, NamedTuple, Optional, Tuple

from tasks import lane_docs as lane_docs_rule
from tasks import projects_ask, route_rules, router, skills_config
from tasks.route_rules import RouteRule
from tasks.router import Rule as RouterRule

if TYPE_CHECKING:
    from llmorch import decisions as decided

REPO_ROOT = Path(__file__).resolve().parent.parent
SHA = re.compile(r"[0-9a-f]{7,40}")
CLAIM_MINUTES = 60
PAIR_WAIT_MINUTES = 60
STALE_READ_MINUTES = 15
PART_FILES = 4
PART_LINES = 600
FOLLOW_UP_PATHS = ("docs/**", "**/*.md", "CHANGELOG*", "tests/**", "test/**")
TEST_PATHS = ("tests/**", "test/**")
CARRY_PATHS = ("docs/**", "changelog.d/**")
REPRO_TIMEOUT_S = 120
REPRO_PASS_S = 300
REPRO_PER_HEAD = 5
MAX_REPRO_TIMEOUT_S = 1_800
GIT_TIMEOUT_S = 300


class ProjectError(ValueError):
    """A project, commit or path a task cannot use; the message says why."""


class PairRule(NamedTuple):
    """Which pull request reads pr-submit posts as a pair, and each side's
    workers; with first_read, each pull request's first full read, whose
    review takes both sides' findings after waiting up to wait_minutes."""
    sides: Tuple[Tuple[str, ...], ...]
    paths: Tuple[str, ...]
    labels: Tuple[str, ...]
    first_read: bool = False
    wait_minutes: int = PAIR_WAIT_MINUTES

    def covers(self, changed: List[str], labels: List[str]) -> bool:
        return (bool(set(labels) & set(self.labels))
                or any(path.startswith(self.paths) for path in changed if self.paths))


BUILD_FILES = ("CMakeLists.txt", "*.cmake", "*.pro", "*.pri", "pyproject.toml", "requirements*.txt",
               "setup.py", "setup.cfg", "package.json", "vcpkg.json", "conanfile.*")
MOVES_CONTEXT = 10
MOVES_MIN_BLOCK = 4


class MovesRule(NamedTuple):
    """How a read of a change over the size cap is cut to what moves leave: the build
    files it keeps whole (globs on the path or the file name), the lines of context kept
    around where moved code landed, and the fewest substantial lines a moved block has."""
    build_files: Tuple[str, ...] = BUILD_FILES
    context: int = MOVES_CONTEXT
    min_block: int = MOVES_MIN_BLOCK

    def is_build(self, path: str) -> bool:
        name = path.rsplit("/", 1)[-1]
        return any(fnmatch.fnmatchcase(path, g) or fnmatch.fnmatchcase(name, g)
                   for g in self.build_files)


class ReproRule(NamedTuple):
    """Which commands a blocker's repro may run (ADR-0105): allow and build are
    token prefixes (a command runs when its tokens start with one of allow's;
    one that also starts with one of build's needs the quiet GPU), timeout_s
    bounds one run, pass_s the runs of one watch pass, per_head the runs of
    one head. programs maps a command's program name to the path that runs
    in its place on this host; args gives, per command prefix, the arguments
    added to a command that starts with it, {root} standing for the project's
    clone."""
    allow: Tuple[Tuple[str, ...], ...]
    build: Tuple[Tuple[str, ...], ...] = ()
    timeout_s: int = REPRO_TIMEOUT_S
    pass_s: int = REPRO_PASS_S
    per_head: int = REPRO_PER_HEAD
    programs: Tuple[Tuple[str, str], ...] = ()
    args: Tuple[Tuple[Tuple[str, ...], Tuple[str, ...]], ...] = ()

    def allows(self, argv: List[str]) -> bool:
        return any(argv[:len(p)] == list(p) for p in self.allow)

    def builds(self, argv: List[str]) -> bool:
        return any(argv[:len(p)] == list(p) for p in self.build)


class CoordinationRule(NamedTuple):
    """What the plugin's coordination hooks read (ADR-0138): lanes are named
    lane_prefix and a number, the coordinator is never gated, state_dir holds
    the board file whose rows say which lane is cleared (status_column names
    the table column that says it, else the row's words do), allowed lists
    the globs of the files kept in state_dir with max_lines, max_bytes and
    file_bytes capping them, deny_file is the project's list of denied
    commands and paths, role_env and role_value name the environment variable
    that marks the coordinator's session, and replaces lists regular
    expressions of a project's own hook commands that an install removes.
    The text half reads report_lines, landing ("lane": the lane lands on the
    coordinator's word; "coordinator": the lane ends merge-ready and the
    coordinator queues the merge; "merge_ready": the lane opens the pull
    request, arms auto-merge on one that is not a safety pull request and
    fixes its own reds, holds and conflicts), scratch_dir (the one folder
    where drafts may live, else none; scratch_command and scratch_env name
    instead a command run in the repository at install, or an environment
    variable read then, that gives the folder), safety_globs and
    safety_label (what marks a safety pull request: a changed file matching
    a glob, or the label) and explain_in_full (an asked-for explanation is
    not cut short), coordinator_hand_check (the coordinator hand-checks every
    diff before it lands) and coordinator_arms_non_safety (under merge_ready,
    the coordinator arms auto-merge on approved non-safety pull requests in
    its sweep and the lane does not) and premise_after (the failures of one
    check on one branch before the premise hook speaks, ADR-0151), start_silent
    (a start and a helper's brief carry the silent-terminal rule) and start_model
    (a start names its model and effort; ADR-0159)."""
    lane_prefix: str
    coordinator: str
    state_dir: Path
    board_file: str = "coordination.md"
    allowed: Tuple[str, ...] = ("coordination.md",)
    max_lines: Tuple[Tuple[str, int], ...] = (("coordination.md", 40),)
    max_bytes: int = 1_000_000
    file_bytes: Tuple[Tuple[str, int], ...] = ()
    status_column: Optional[str] = None
    deny_file: Optional[Path] = None
    role_env: Optional[str] = None
    role_value: Optional[str] = None
    replaces: Tuple[str, ...] = ()
    report_lines: int = 6
    landing: str = "lane"
    scratch_dir: Optional[str] = None
    explain_in_full: bool = False
    scratch_command: Optional[str] = None
    scratch_env: Optional[str] = None
    safety_globs: Tuple[str, ...] = ()
    safety_label: Optional[str] = None
    coordinator_hand_check: bool = False
    coordinator_arms_non_safety: bool = False
    premise_after: int = 3
    start_silent: bool = True
    start_model: bool = False
    clients: Tuple[str, ...] = ()
    ask_first_to: Optional[str] = None
    ask_first: Tuple[str, ...] = ()

    def allows(self, rel: str) -> bool:
        return any(_glob(a).fullmatch(rel) for a in self.allowed)

    def holds(self, parts: Tuple[str, ...]) -> bool:
        """Whether an allowed glob can match a file inside the folder named by parts."""
        for pattern in self.allowed:
            segs = pattern.split("/")
            if "**" not in segs and len(segs) <= len(parts):
                continue
            for seg, part in zip(segs, parts):
                if seg == "**":
                    return True
                if not _glob(seg).fullmatch(part):
                    break
            else:
                return True
        return False

    def line_cap(self, rel: str) -> Optional[int]:
        return dict(self.max_lines).get(rel)

    def byte_cap(self, rel: str) -> int:
        return dict(self.file_bytes).get(rel, self.max_bytes)


STDIO = "stdio"


def worker_matches(worker: str, pattern: str) -> bool:
    """A shell glob on the worker's name, where the pattern stdio also
    matches each local client's name, stdio-<id> (ADR-0029)."""
    return (fnmatch.fnmatchcase(worker, pattern)
            or pattern == STDIO and worker.startswith(STDIO + "-"))


class SplitRule(NamedTuple):
    """Which workers' claims split a pull request read, the size line its
    diff must pass (more changed files than files, or more changed lines
    than lines), and how many files and changed lines a part takes."""
    workers: Tuple[str, ...]
    files: Optional[int]
    lines: Optional[int]
    part_files: int = PART_FILES
    part_lines: int = PART_LINES

    def splits(self, worker: str, files: int, lines: int) -> bool:
        return (any(worker_matches(worker, p) for p in self.workers)
                and (self.files is not None and files > self.files
                     or self.lines is not None and lines > self.lines))


def _main_checkout(root: Path) -> Optional[Path]:
    try:
        out = subprocess.run(["git", "rev-parse", "--path-format=absolute", "--git-common-dir"],
                             cwd=root, capture_output=True, text=True, timeout=10, check=True).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return None
    return Path(out).parent if out else None


def projects_path() -> Path:
    env = os.environ.get("LLMORCH_PROJECTS_FILE")
    if env:
        return Path(env)
    here = REPO_ROOT / "projects.json"
    if here.exists():
        return here
    main = _main_checkout(REPO_ROOT)
    if main is not None and (main / "projects.json").exists():
        return main / "projects.json"
    return here


@dataclass(frozen=True)
class Project:
    name: str
    root: Path
    rules: Optional[Path] = None
    always: Tuple[str, ...] = ()
    denylist: Optional[Path] = None
    never: Tuple[str, ...] = ()
    github: Optional[str] = None
    worktrees: Optional[Path] = None
    workers: Tuple[str, ...] = ()
    unrun_cancels: Tuple[str, ...] = ()
    pair: Optional[PairRule] = None
    split: Optional[SplitRule] = None
    moves: Optional[MovesRule] = MovesRule()
    profile: Optional[Path] = None
    claim_minutes: int = CLAIM_MINUTES
    worker_claim_minutes: Tuple[Tuple[str, int], ...] = ()
    pool_workers: Optional[str] = None
    pool_stale_minutes: int = STALE_READ_MINUTES
    refuse_pr_text: Tuple[str, ...] = ()
    refuse_pr_headings: Tuple[str, ...] = ()
    follow_up_paths: Tuple[str, ...] = FOLLOW_UP_PATHS
    test_paths: Tuple[str, ...] = TEST_PATHS
    carry_paths: Tuple[str, ...] = CARRY_PATHS
    index_reads: bool = False
    tribunal_shadow: bool = False
    shadow_readers: Tuple[str, ...] = ()
    approval_rule: Optional[str] = None
    hand_check_blockers: bool = True
    hosted_release: Tuple[str, ...] = ()
    draft_ready: bool = False
    light_checks: Tuple[Tuple[str, bool], ...] = ()
    owner: Optional[str] = None
    pr_labels: Tuple[Tuple[str, str], ...] = ()
    pr_modes: Tuple[Tuple[str, str], ...] = ()
    repro: Optional[ReproRule] = None
    route: Optional[RouteRule] = None
    router: Optional[RouterRule] = None
    coordination: Optional[CoordinationRule] = None
    decisions: Optional["decided.Rule"] = None
    skills: Tuple[Tuple[str, Tuple[Tuple[str, str], ...]], ...] = ()
    lane_docs: Optional[lane_docs_rule.LaneDocs] = None
    _rule_globs: Dict[str, List[str]] = field(default_factory=dict, compare=False)

    def lease(self, worker: str) -> int:
        """The minutes a claim by the worker lasts with no answer: the first
        worker_claim_minutes pattern it matches, else claim_minutes."""
        return next((m for p, m in self.worker_claim_minutes if worker_matches(worker, p)),
                    self.claim_minutes)

    def read_lease(self, worker: str) -> int:
        """The minutes a claim by the worker on a pull request read lasts with
        no answer (ADR-0096): lease, but for a worker outside the pool that no
        worker_claim_minutes pattern names, at most pool.stale_minutes, so the
        pool takes the read next."""
        named = any(worker_matches(worker, p) for p, _ in self.worker_claim_minutes)
        if named or not self.pool_workers or fnmatch.fnmatchcase(worker, self.pool_workers + "*"):
            return self.lease(worker)
        return min(self.claim_minutes, self.pool_stale_minutes)

    def comments_forbidden(self) -> bool:
        """Whether the profile's profile.json sets comments to forbidden; false when it is unreadable."""
        if self.profile is None:
            return False
        try:
            spec = json.loads((self.profile / "profile.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return False
        return isinstance(spec, dict) and spec.get("comments") == "forbidden"

    def git(self, *args: str, cwd: Optional[Path] = None, ok: Tuple[int, ...] = (0,),
            timeout: float = GIT_TIMEOUT_S) -> str:
        """git's output; an exit status other than 0 and ok's, or a run past
        timeout seconds (the process is killed), is a ProjectError."""
        try:
            # --no-optional-locks: status never rewrites the index of a tree others build in
            out = subprocess.run(["git", "--no-optional-locks", "-C", str(cwd or self.root), *args],
                                 capture_output=True, check=True, timeout=timeout)
        except subprocess.TimeoutExpired:
            raise ProjectError(f"git {' '.join(args[:2])} timed out after {timeout:g} s") from None
        except subprocess.CalledProcessError as exc:
            if exc.returncode in ok:
                return exc.stdout.decode("utf-8", "replace")
            detail = exc.stderr or b""
            raise ProjectError(f"git {' '.join(args[:2])} failed: "
                               f"{detail.decode('utf-8', 'replace').strip() or exc}") from None
        except OSError as exc:
            raise ProjectError(f"git {' '.join(args[:2])} failed: {exc}") from None
        return out.stdout.decode("utf-8", "replace")

    def resolve(self, commit: str) -> str:
        if not SHA.fullmatch(commit or ""):
            raise ProjectError(f"not a commit id: {commit!r}")
        return self.git("rev-parse", "--verify", "--quiet", f"{commit}^{{commit}}").strip()

    def checkout(self, commit: str) -> Path:
        """The worktree (or the main clone) whose HEAD is the commit."""
        for block in self.git("worktree", "list", "--porcelain").split("\n\n"):
            fields = dict(line.split(" ", 1) for line in block.splitlines() if " " in line)
            if fields.get("HEAD") == commit and "worktree" in fields:
                return Path(fields["worktree"])
        raise ProjectError(f"no checkout of {self.name} is at {commit[:12]}: "
                           "check out the work branch's commit in a worktree first")

    def add_worktree(self, commit: str, name: str) -> Path:
        """A detached worktree at the commit in the project's worktree folder."""
        if self.worktrees is None:
            raise ProjectError(f"no checkout of {self.name} is at {commit[:12]} and projects.json "
                               "names no worktrees folder to make one in")
        path = (self.root / self.worktrees / name).resolve()
        self.git("worktree", "add", "--detach", str(path), commit)
        return path

    def remove_worktree(self, path: Path, commit: str) -> bool:
        """Removes a clean worktree still detached at the commit: False when it
        is no longer a worktree, ProjectError when it moved or has changes."""
        for block in self.git("worktree", "list", "--porcelain").split("\n\n"):
            fields = dict(line.split(" ", 1) for line in block.splitlines() if " " in line)
            if not fields.get("worktree") or Path(fields["worktree"]).resolve() != path.resolve():
                continue
            if fields.get("HEAD") != commit or "detached" not in block.splitlines():
                raise ProjectError(f"{path} is no longer detached at {commit[:12]}")
            self.git("worktree", "remove", str(path))
            return True
        return False

    def tracked(self, commit: str, path: str) -> bool:
        try:
            self.git("cat-file", "-e", f"{commit}:{path}")
            return True
        except ProjectError:
            return False

    def show(self, commit: str, path: str) -> str:
        return self.git("show", f"{commit}:{path}")

    def diff(self, base: str, head: str, paths: Optional[List[str]] = None
             ) -> Tuple[str, List[str], int, int]:
        """The change from base to head, to the paths when given, paths tasks
        never list left out: (the diff, the changed paths present at head,
        changed lines, files)."""
        spec = (["--"] + ([f":(literal){p}" for p in paths] if paths is not None else ["."])
                + [f":(exclude){n.rstrip('/')}" for n in self.never])
        stat = self.git("diff", "-M", "--shortstat", base, head, *spec)
        files, lines = (sum(int(n) for n in re.findall(rf"(\d+) {word}", stat))
                        for word in ("files? changed", "(?:insertion|deletion)"))
        names = self.git("diff", "-M", "-z", "--name-only", "--diff-filter=d", base, head, *spec)
        text = self.git("diff", "-M", "--no-color", "--no-ext-diff", base, head, *spec)
        return text, [n for n in names.split("\0") if n], lines, files

    def patch_id(self, base: str, head: str) -> Tuple[str, List[str]]:
        """git patch-id --stable of the change from base to head, and its
        changed paths; ProjectError when the change is empty or git fails."""
        try:
            diff = subprocess.run(["git", "--no-optional-locks", "-C", str(self.root), "diff",
                                   "--no-color", "--no-ext-diff", base, head],
                                  capture_output=True, check=True).stdout
            out = subprocess.run(["git", "-C", str(self.root), "patch-id", "--stable"],
                                 input=diff, capture_output=True, check=True).stdout.split()
        except (subprocess.CalledProcessError, OSError) as exc:
            raise ProjectError(f"git patch-id failed: {exc}") from None
        if not diff.strip() or not out:
            raise ProjectError(f"no change from {base[:12]} to {head[:12]}")
        names = self.git("diff", "-z", "--name-only", base, head)
        return out[0].decode("ascii", "replace"), sorted(n for n in names.split("\0") if n)

    def dirty(self, checkout: Path, paths: List[str]) -> List[str]:
        if not paths:
            return []
        out = self.git("status", "--porcelain", "--", *paths, cwd=checkout)
        return [line[3:] for line in out.splitlines() if line.strip()]

    def check_path(self, path: str) -> str:
        """A task path, relative and inside the project, never a listed one."""
        p = relative_path(path)
        if any(p == n.rstrip("/") or p.startswith(n.rstrip("/") + "/") for n in self.never):
            raise ProjectError(f"{p} is under a path tasks never list")
        return p

    def rule_globs(self) -> Dict[str, List[str]]:
        """Each rule file's paths: globs, read from the working tree."""
        if self._rule_globs or self.rules is None:
            return self._rule_globs
        folder = self.root / self.rules
        for f in sorted(folder.glob("*.md")) if folder.is_dir() else []:
            self._rule_globs[f"{self.rules.as_posix()}/{f.name}"] = _frontmatter_paths(
                f.read_text(encoding="utf-8"))
        return self._rule_globs

    def matching_rules(self, paths: List[str]) -> List[str]:
        return [r["rule"] for r in self.rules_for(paths)]

    def rules_for(self, paths: List[str]) -> List[dict]:
        """Each rule file whose paths: globs match a path, with the paths it
        matched and where to read it."""
        out = []
        for rule, globs in self.rule_globs().items():
            hit = [p for p in paths if any(_glob(g).fullmatch(p) for g in globs)]
            if hit:
                out.append({"rule": rule, "read_from": str(self.root / rule), "paths": hit})
        return out

    def read_working(self, path: str) -> Tuple[str, str]:
        """A working-tree file of the main clone, and its SHA-256."""
        data = (self.root / path).read_bytes()
        return data.decode("utf-8", "replace"), hashlib.sha256(data).hexdigest()

    def deny_patterns(self) -> List[re.Pattern]:
        """One regex per line, case-insensitive; '#' comments and 'allow'
        lines skipped. A configured list that is missing refuses every task."""
        if self.denylist is None:
            return []
        path = self.root / self.denylist
        if not path.is_file():
            raise ProjectError(f"{self.name}'s denylist is missing; no task leaves without it")
        out = []
        for line in path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line and not line.startswith("#") and not line.startswith("allow "):
                out.append(re.compile(line, re.IGNORECASE))
        return out


def relative_path(path: str) -> str:
    """A path relative to a project's root, or ProjectError when it leaves it."""
    p = path.replace("\\", "/").strip()
    while p.startswith("./"):
        p = p[2:]
    if not p or p.startswith("/") or re.match(r"[A-Za-z]:", p) or ".." in p.split("/"):
        raise ProjectError(f"not a path inside the project: {path!r}")
    return p


def rules_for_paths(project: str, paths: List[str], projects_file: Optional[Path] = None) -> dict:
    """The rules a project's files fall under, and the paths no rule covers."""
    proj = load_project(project, projects_file)
    clean = list(dict.fromkeys(relative_path(p) for p in paths))
    rules = proj.rules_for(clean)
    covered = {p for r in rules for p in r["paths"]}
    return {"project": project, "rules": rules,
            "unmatched": [p for p in clean if p not in covered]}


def _frontmatter_paths(text: str) -> List[str]:
    lines = text.splitlines()
    if not lines or lines[0].strip() != "---":
        return []
    globs, inside = [], False
    for line in lines[1:]:
        if line.strip() == "---":
            break
        if re.match(r"paths\s*:", line):
            inside = True
            continue
        item = re.match(r"\s*-\s*(.+)", line)
        if inside and item:
            globs.append(item.group(1).strip().strip("'\""))
        elif line and not line[0].isspace():
            inside = False
    return globs


def _glob(pattern: str) -> re.Pattern:
    """A rules glob: '**' any depth, '*' and '?' within one path part."""
    out, i = [], 0
    while i < len(pattern):
        if pattern.startswith("**/", i):
            out.append("(?:.*/)?")
            i += 3
        elif pattern.startswith("**", i):
            out.append(".*")
            i += 2
        elif pattern[i] == "*":
            out.append("[^/]*")
            i += 1
        elif pattern[i] == "?":
            out.append("[^/]")
            i += 1
        else:
            out.append(re.escape(pattern[i]))
            i += 1
    return re.compile("".join(out))


def load_project(name: str, path: Optional[Path] = None) -> Project:
    path = Path(path or projects_path())
    if not path.is_file():
        raise ProjectError(f"no {path.name}: copy examples/projects.example.json and name your projects")
    entry = json.loads(path.read_text(encoding="utf-8")).get("projects", {}).get(name)
    if not isinstance(entry, dict) or "root" not in entry:
        raise ProjectError(f"no project {name!r} in {path.name}")
    root = Path(entry["root"])
    root = root if root.is_absolute() else (path.parent / root)
    rules, deny, trees = entry.get("rules"), entry.get("denylist"), entry.get("worktrees")
    return Project(name=name, root=root.resolve(), rules=Path(rules) if rules else None,
                   always=tuple(entry.get("always", [])),
                   denylist=Path(deny) if deny else None, never=tuple(entry.get("never", [])),
                   github=entry.get("github"), worktrees=Path(trees) if trees else None,
                   workers=tuple(entry.get("workers", [])),
                   unrun_cancels=tuple(entry.get("unrun_cancels", [])),
                   pair=_pair_rule(entry.get("pair"), name),
                   split=_split_rule(entry.get("split"), name),
                   moves=_moves_rule(entry.get("moves", {}), name),
                   profile=(path.parent / entry["profile"]).resolve()
                   if entry.get("profile") else None,
                   claim_minutes=_claim_minutes(entry.get("claim_minutes", CLAIM_MINUTES), name),
                   worker_claim_minutes=_worker_leases(entry.get("worker_claim_minutes", {}), name),
                   pool_workers=_pool_workers(entry.get("pool")),
                   pool_stale_minutes=_stale_minutes(entry.get("pool"), name),
                   refuse_pr_text=_texts(entry.get("refuse_pr_text", []), "refuse_pr_text", name),
                   refuse_pr_headings=_texts(entry.get("refuse_pr_headings", []),
                                             "refuse_pr_headings", name),
                   follow_up_paths=_texts(entry.get("follow_up_paths", list(FOLLOW_UP_PATHS)),
                                          "follow_up_paths", name),
                   test_paths=_texts(entry.get("test_paths", list(TEST_PATHS)), "test_paths",
                                     name),
                   carry_paths=_texts(entry.get("carry_paths", list(CARRY_PATHS)), "carry_paths",
                                      name),
                   index_reads=_flag(entry.get("index_reads", False), "index_reads", name),
                   tribunal_shadow=_flag(entry.get("tribunal_shadow", False), "tribunal_shadow",
                                         name),
                   shadow_readers=_shadow_readers(entry, name),
                   approval_rule=_approval_rule(entry.get("approval_rule"), name),
                   hand_check_blockers=_flag(entry.get("hand_check_blockers", True),
                                             "hand_check_blockers", name),
                   hosted_release=_texts(entry.get("hosted_release", []), "hosted_release", name),
                   draft_ready=_drafts(entry, name),
                   light_checks=_light_checks(entry, name),
                   owner=_login(entry.get("owner"), name),
                   pr_labels=_pr_labels(entry.get("pr_labels"), name),
                   pr_modes=_pr_modes(entry.get("pr_modes"), entry.get("pr_labels"), name),
                   repro=_repro_rule(entry.get("repro"), name),
                   route=_route_rule(entry.get("route"), name),
                   router=_router_rule(entry.get("router"), name),
                   coordination=_coordination_rule(entry.get("coordination"), name, path.parent),
                   decisions=_decisions_rule(entry.get("decisions"), name, path.parent),
                   skills=_skills(entry.get("skills"), name),
                   lane_docs=_lane_docs(entry.get("lane_docs"), name))


def _lane_docs(entry, name: str):
    try:
        return lane_docs_rule.parse(entry, name)
    except ValueError as exc:
        raise ProjectError(str(exc)) from None


def _skills(entry, name: str):
    try:
        return skills_config.parse(entry, name)
    except ValueError as exc:
        raise ProjectError(str(exc)) from None


def _decisions_rule(entry, name: str, base: Path) -> Optional["decided.Rule"]:
    """The project's decided rules (ADR-0158): a source file, read as sections or lines or as the
    board's Owner section, and the byte cap of what a read carries; None sends none."""
    if entry is None:
        return None
    from llmorch import decisions as decided
    why = (f"project {name!r}: decisions takes source (a file path), kind ({', '.join(decided.KINDS)}), "
           f"max_bytes ({decided.MIN_MAX_BYTES} or more) and, for a board, section")
    if not isinstance(entry, dict) or not isinstance(entry.get("source"), str) or not entry["source"]:
        raise ProjectError(why)
    kind, size, section = entry.get("kind", "file"), entry.get("max_bytes", decided.DEFAULT_MAX_BYTES),         entry.get("section", decided.BOARD_SECTION)
    if (set(entry) - {"source", "kind", "max_bytes", "section"} or kind not in decided.KINDS
            or not isinstance(size, int) or isinstance(size, bool) or size < decided.MIN_MAX_BYTES
            or not isinstance(section, str) or not section):
        raise ProjectError(why)
    source = Path(entry["source"])
    return decided.Rule(source if source.is_absolute() else base / source, kind, size, section)


def _route_rule(value, name: str) -> Optional[RouteRule]:
    """The diff classes of a pull request (ADR-0112): the default rule's sections that the
    object replaces; None keeps the default."""
    if value is None:
        return None
    try:
        return route_rules.merged(value)
    except ValueError as exc:
        raise ProjectError(f"project {name!r}: route: {exc}") from None


def _router_rule(value, name: str) -> Optional[RouterRule]:
    """The reader router's mode and margins (ADR-0128); None leaves it off."""
    if value is None:
        return None
    try:
        return router.merged(value)
    except ValueError as exc:
        raise ProjectError(f"project {name!r}: router: {exc}") from None


PR_LABEL_ACTIONS = ("release", "hold", "reread", "reread_full")


def _pr_labels(value, name: str) -> Tuple[Tuple[str, str], ...]:
    """The pull request labels pr-watch acts on (ADR-0101): an action (release, hold,
    reread, reread_full) to a label name, each name its own and none a full-read label."""
    if value is None:
        return ()
    if not isinstance(value, dict) or set(value) - set(PR_LABEL_ACTIONS):
        raise ProjectError(f"project {name!r}: pr_labels maps {', '.join(PR_LABEL_ACTIONS)} "
                           "to label names")
    names = list(value.values())
    if (not all(isinstance(v, str) and v.strip() == v and v for v in names)
            or len(set(names)) != len(names) or {"safety", "abi"} & set(names)):
        raise ProjectError(f"project {name!r}: pr_labels names each action's label once, "
                           "apart from safety and abi")
    return tuple((a, value[a]) for a in PR_LABEL_ACTIONS if a in value)


PR_MODES = ("check", "threads_only", "drive")


def _pr_modes(value, labels, name: str) -> Tuple[Tuple[str, str], ...]:
    """The labels that pick pr-watch's mode for a pull request (ADR-0129): a mode (check,
    threads_only, drive) to a label name, apart from the action labels and from safety and abi."""
    if value is None:
        return ()
    if not isinstance(value, dict) or set(value) - set(PR_MODES):
        raise ProjectError(f"project {name!r}: pr_modes maps {', '.join(PR_MODES)} to label names")
    names = list(value.values()) + list(labels.values() if isinstance(labels, dict) else [])
    if (not all(isinstance(v, str) and v.strip() == v and v for v in names)
            or len({n.casefold() for n in names}) != len(names) or {"safety", "abi"} & set(names)):
        raise ProjectError(f"project {name!r}: pr_modes names each mode's label once, apart from "
                           "pr_labels, safety and abi")
    return tuple((m, value[m]) for m in PR_MODES if m in value)


def _moves_rule(value, name: str) -> Optional[MovesRule]:
    """The moves-aware cut of an over-cap read (ADR-0102): false turns it off, an object
    sets build_files, context and min_block."""
    if value is False:
        return None
    if not isinstance(value, dict) or set(value) - {"build_files", "context", "min_block"}:
        raise ProjectError(f"project {name!r}: moves takes false or an object of build_files, "
                           "context and min_block")
    for key in ("context", "min_block"):
        if key in value and (isinstance(value[key], bool) or not isinstance(value[key], int)
                             or value[key] < (0 if key == "context" else 1)):
            raise ProjectError(f"project {name!r}: moves {key} takes a whole number")
    return MovesRule(_texts(value.get("build_files", list(BUILD_FILES)), "moves build_files",
                            name), value.get("context", MOVES_CONTEXT),
                     value.get("min_block", MOVES_MIN_BLOCK))


def _approval_rule(value, name: str) -> Optional[str]:
    """The standing approval rule's path in this repository (ADR-0063)."""
    if value is None:
        return None
    if not isinstance(value, str):
        raise ProjectError(f"project {name!r}: approval_rule takes a path in this repository")
    return relative_path(value)


def _login(value, name: str) -> Optional[str]:
    """The GitHub login whose `settled ...: accepted` comments settle a blocker (ADR-0094)."""
    if value is None:
        return None
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9-]*", value):
        raise ProjectError(f"project {name!r}: owner takes a GitHub login")
    return value


def _flag(value, key: str, name: str) -> bool:
    if not isinstance(value, bool):
        raise ProjectError(f"project {name!r}: {key} takes true or false")
    return value


def _drafts(entry: dict, name: str) -> bool:
    """Whether pull requests stay draft until a clean review (ADR-0135); it needs light_checks."""
    value = entry.get("drafts")
    if value is None:
        return False
    if value != "review_then_ready":
        raise ProjectError(f"project {name!r}: drafts takes \"review_then_ready\"")
    if not entry.get("light_checks"):
        raise ProjectError(f"project {name!r}: drafts needs light_checks, the checks a draft must pass")
    return True


def _light_checks(entry: dict, name: str) -> Tuple[Tuple[str, bool], ...]:
    """The checks a draft must pass before it is made ready, each a name or {"name", "skipped_ok"}."""
    out = []
    for item in entry.get("light_checks", []):
        if isinstance(item, str):
            item = {"name": item}
        extra = set(item) - {"name", "skipped_ok"} if isinstance(item, dict) else {"?"}
        ok = isinstance(item, dict) and isinstance(item.get("name"), str) and item["name"].strip()
        if extra or not ok or not isinstance(item.get("skipped_ok", False), bool):
            raise ProjectError(f"project {name!r}: light_checks takes names or "
                               "{\"name\", \"skipped_ok\"} objects")
        out.append((item["name"], item.get("skipped_ok", False)))
    return tuple(out)


def _shadow_readers(entry: dict, name: str) -> Tuple[str, ...]:
    """The worker patterns that get a shadow copy of each read (ADR-0056); the
    older tribunal_shadow switch and this list name one way, not both."""
    readers = _texts(entry.get("shadow_readers", []), "shadow_readers", name)
    if readers and entry.get("tribunal_shadow"):
        raise ProjectError(f"project {name!r}: set shadow_readers or tribunal_shadow, not both")
    return readers


def _texts(value, key: str, name: str) -> Tuple[str, ...]:
    if not isinstance(value, list) or not all(isinstance(t, str) and t.strip() for t in value):
        raise ProjectError(f"project {name!r}: {key} takes a list of non-empty strings")
    return tuple(value)


def _claim_minutes(value, name: str, key: str = "claim_minutes") -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise ProjectError(f"project {name!r}: {key} takes a whole number, 1 or more")
    return value


def _worker_leases(value, name: str) -> Tuple[Tuple[str, int], ...]:
    if not isinstance(value, dict) or not all(isinstance(k, str) and k.strip() for k in value):
        raise ProjectError(f"project {name!r}: worker_claim_minutes maps worker patterns "
                           "to whole numbers, 1 or more")
    return tuple((k, _claim_minutes(v, name, f"worker_claim_minutes[{k!r}]"))
                 for k, v in value.items())


def _pool_workers(entry) -> Optional[str]:
    """The prefix of the pool's worker names, or None with no pool; the
    pool's other fields are checked where it runs (tasks.pool_budget)."""
    workers = entry.get("workers") if isinstance(entry, dict) else None
    return workers if isinstance(workers, str) and workers.strip() else None


def _stale_minutes(entry, name: str) -> int:
    """The minutes an open pull request read waits before the pool may claim it
    whatever its hold (ADR-0050); pool.stale_minutes, else STALE_READ_MINUTES."""
    if not isinstance(entry, dict) or "stale_minutes" not in entry:
        return STALE_READ_MINUTES
    return _claim_minutes(entry["stale_minutes"], name, "pool.stale_minutes")


def _pair_rule(entry, name: str) -> Optional[PairRule]:
    if entry is None:
        return None
    sides = entry.get("sides") if isinstance(entry, dict) else None
    if (not isinstance(sides, list) or len(sides) != 2
            or not all(isinstance(side, list) and side for side in sides)):
        raise ProjectError(f"project {name!r}: pair.sides takes two lists of worker patterns")
    rule = PairRule(tuple(tuple(str(w) for w in side) for side in sides),
                    tuple(str(p) for p in entry.get("paths", [])),
                    tuple(str(label) for label in entry.get("labels", [])))
    first, wait = entry.get("first_read", False), entry.get("wait_minutes", PAIR_WAIT_MINUTES)
    if not isinstance(first, bool):
        raise ProjectError(f"project {name!r}: pair.first_read takes true or false")
    if first and (rule.paths or rule.labels):
        raise ProjectError(f"project {name!r}: pair.first_read pairs every first full read; "
                           "drop pair.paths and pair.labels")
    if isinstance(wait, bool) or not isinstance(wait, int) or wait < 1:
        raise ProjectError(f"project {name!r}: pair.wait_minutes takes a whole number, 1 or more")
    return rule._replace(first_read=first, wait_minutes=wait)


def _prefixes(value, key: str, name: str) -> Tuple[Tuple[str, ...], ...]:
    out = []
    for text in _texts(value, f"repro.{key}", name):
        try:
            tokens = tuple(shlex.split(text))
        except ValueError:
            tokens = ()
        if not tokens:
            raise ProjectError(f"project {name!r}: repro.{key} entry {text!r} is no command prefix")
        out.append(tokens)
    return tuple(out)


def _repro_rule(entry, name: str) -> Optional[ReproRule]:
    if entry is None:
        return None
    why = (f"project {name!r}: repro takes allow (a non-empty list of command prefixes), "
           "optional build (command prefixes that need a quiet GPU), timeout_s, pass_s and "
           "per_head, each a whole number, 1 or more")
    if not isinstance(entry, dict) or set(entry) - set(ReproRule._fields) or not entry.get("allow"):
        raise ProjectError(why)
    numbers = {k: entry.get(k, d) for k, d in (("timeout_s", REPRO_TIMEOUT_S),
                                               ("pass_s", REPRO_PASS_S),
                                               ("per_head", REPRO_PER_HEAD))}
    if any(isinstance(v, bool) or not isinstance(v, int) or v < 1 for v in numbers.values()):
        raise ProjectError(why)
    if numbers["timeout_s"] > MAX_REPRO_TIMEOUT_S:
        raise ProjectError(f"project {name!r}: repro.timeout_s is at most {MAX_REPRO_TIMEOUT_S}")
    return ReproRule(_prefixes(entry["allow"], "allow", name),
                     _prefixes(entry.get("build", []), "build", name), **numbers,
                     programs=_programs(entry.get("programs", {}), name),
                     args=_added_args(entry.get("args", []), name))


def _programs(value, name: str) -> Tuple[Tuple[str, str], ...]:
    if not isinstance(value, dict) or any(not isinstance(k, str) or not k or not isinstance(v, str) or not v
                                          for k, v in value.items()):
        raise ProjectError(f"project {name!r}: repro.programs maps a program name to the path that runs in its place")
    return tuple(value.items())


def _added_args(value, name: str) -> Tuple[Tuple[Tuple[str, ...], Tuple[str, ...]], ...]:
    why = f"project {name!r}: repro.args is a list of {{after: a command prefix, add: a list of arguments}}"
    if not isinstance(value, list) or any(not isinstance(e, dict) or set(e) != {"after", "add"} for e in value):
        raise ProjectError(why)
    return tuple((_prefixes([e["after"]], "args", name)[0], tuple(_texts(e["add"], "repro.args.add", name)))
                 for e in value)


def _board_names(value, board_file: str, name: str) -> Tuple[str, ...]:
    why = (f"project {name!r}: coordination.board.allowed takes a list of globs of the files kept in the "
           "state folder (* within a folder, ** across folders, no leading / or ..) and must list "
           f"board.file ({board_file!r}) because the start gate reads it")
    if not isinstance(value, list) or not all(
            isinstance(n, str) and n and "\\" not in n and not n.startswith("/") and not n.endswith("/")
            and ".." not in n.split("/") for n in value) or board_file not in value:
        raise ProjectError(why)
    return tuple(dict.fromkeys(value))


def _sizes(value, key: str, allowed: Tuple[str, ...], name: str) -> Tuple[Tuple[str, int], ...]:
    if not isinstance(value, dict) or any(
            not isinstance(k, str) or not any(_glob(a).fullmatch(k) for a in allowed)
            or isinstance(v, bool) or not isinstance(v, int) or v < 1 for k, v in value.items()):
        raise ProjectError(f"project {name!r}: coordination.board.{key} maps a file the board.allowed "
                           "globs match to a whole number, 1 or more")
    return tuple(value.items())


def _board_limits(board, name: str) -> dict:
    keys = ("file", "allowed", "status_column", "max_lines", "max_bytes", "file_bytes")
    if not isinstance(board, dict) or set(board) - set(keys):
        raise ProjectError(f"project {name!r}: coordination.board takes {', '.join(keys)}, each optional")
    file = board.get("file", "coordination.md")
    if not isinstance(file, str) or not file.endswith(".md") or "/" in file or "\\" in file:
        raise ProjectError(f"project {name!r}: coordination.board.file takes the board's file name in "
                           "the state folder, ending .md")
    allowed = _board_names(board.get("allowed", [file]), file, name)
    column = board.get("status_column")
    if column is not None and (not isinstance(column, str) or not column.strip()):
        raise ProjectError(f"project {name!r}: coordination.board.status_column takes the board table's "
                           "header name for the column that says cleared")
    size = board.get("max_bytes", 1_000_000)
    if isinstance(size, bool) or not isinstance(size, int) or size < 1:
        raise ProjectError(f"project {name!r}: coordination.board.max_bytes takes a whole number, 1 or more")
    return {"board_file": file, "allowed": allowed, "status_column": column and column.strip(),
            "max_lines": _sizes(board.get("max_lines", {file: 40}), "max_lines", allowed, name),
            "max_bytes": size, "file_bytes": _sizes(board.get("file_bytes", {}), "file_bytes", allowed, name)}


def _role(entry: dict, coordinator: str, name: str) -> dict:
    env, value = entry.get("role_env"), entry.get("role_value", coordinator)
    if env is None and "role_value" not in entry:
        return {}
    if not isinstance(env, str) or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", env) \
            or not isinstance(value, str) or not value:
        raise ProjectError(f"project {name!r}: coordination.role_env takes the name of an environment "
                           "variable and role_value the text it holds in the coordinator's session "
                           "(default: coordinator); role_value needs role_env")
    return {"role_env": env, "role_value": value}


def _replaces(value, name: str) -> Tuple[str, ...]:
    out = _texts(value, "coordination.replaces", name)
    for pattern in out:
        try:
            re.compile(pattern)
        except re.error as exc:
            raise ProjectError(f"project {name!r}: coordination.replaces entry {pattern!r} is not a "
                               f"regular expression ({exc}); it matches a hook command to remove") from None
    return out


def _coordination_rule(entry, name: str, base: Path) -> Optional[CoordinationRule]:
    if entry is None:
        return None
    keys = ("lane_prefix", "coordinator", "state_dir", "board", "deny_file", "role_env", "role_value", "replaces",
            "report_lines", "landing", "scratch_dir", "explain_in_full", "safety_globs", "safety_label",
            "coordinator_hand_check", "coordinator_arms_non_safety", "premise_after", "start_silent", "start_model", "clients", "ask_first")
    if not isinstance(entry, dict) or set(entry) - set(keys) or not {"lane_prefix", "coordinator", "state_dir"} <= set(entry):
        raise ProjectError(f"project {name!r}: coordination takes lane_prefix, coordinator and state_dir, "
                           "and optional board, deny_file, role_env, role_value, replaces, report_lines, landing, "
                           "scratch_dir, explain_in_full, safety_globs, safety_label, coordinator_hand_check, "
                           "coordinator_arms_non_safety, premise_after, start_silent, start_model, clients and ask_first")
    clients = entry.get("clients", [])
    if not isinstance(clients, list) or not all(isinstance(c, str) and c for c in clients):
        raise ProjectError(f"project {name!r}: coordination.clients takes a list of client names, for example [\"mcp-json\"]; "
                           "the coordinator and lane skills are written only into those clients' skill folders (default: every client's)")
    after = entry.get("premise_after", 3)
    if isinstance(after, bool) or not isinstance(after, int) or after < 2:
        raise ProjectError(f"project {name!r}: coordination.premise_after takes a whole number, 2 or more, "
                           "the failures of one check on one branch before the premise hook speaks (default 3)")
    lines = entry.get("report_lines", 6)
    if isinstance(lines, bool) or not isinstance(lines, int) or lines < 1:
        raise ProjectError(f"project {name!r}: coordination.report_lines takes a whole number, 1 or more, "
                           "the most lines a lane's report to the coordinator has (default 6)")
    texts = _coordination_text_options(entry, name)
    prefix, coordinator = entry["lane_prefix"], entry["coordinator"]
    if not isinstance(prefix, str) or not re.fullmatch(r"[a-z]+", prefix):
        raise ProjectError(f"project {name!r}: coordination.lane_prefix takes lower-case letters, "
                           "\"lane\" for lanes named lane1, lane2")
    if not isinstance(coordinator, str) or not re.fullmatch(prefix + r"\d*", coordinator):
        raise ProjectError(f"project {name!r}: coordination.coordinator takes the coordinator's lane "
                           f"name, {prefix!r} and an optional number, for example \"{prefix}1\"")
    for key in ("state_dir", "deny_file"):
        value = entry.get(key, "x")
        if not isinstance(value, str) or not value.strip():
            raise ProjectError(f"project {name!r}: coordination.{key} takes a path, relative to the "
                               "projects file or absolute")
    deny = entry.get("deny_file")
    return CoordinationRule(prefix, coordinator, (base / Path(entry["state_dir"]).expanduser()).resolve(),
                            **_board_limits(entry.get("board", {}), name),
                            deny_file=(base / Path(deny).expanduser()).resolve() if deny else None,
                            replaces=_replaces(entry.get("replaces", []), name), report_lines=lines, premise_after=after, clients=tuple(dict.fromkeys(clients)), **texts, **projects_ask.parse(entry, name),
                            **_role(entry, coordinator, name))


def _coordination_text_options(entry: dict, name: str) -> dict:
    landing, scratch, full = entry.get("landing", "lane"), entry.get("scratch_dir"), entry.get("explain_in_full", False)
    if landing not in ("lane", "coordinator", "merge_ready"):
        raise ProjectError(f"project {name!r}: coordination.landing takes \"lane\" (the lane lands on the "
                           "coordinator's word), \"coordinator\" (the lane ends merge-ready) or \"merge_ready\" "
                           "(the lane opens the pull request and arms auto-merge on a non-safety one)")
    if not isinstance(full, bool):
        raise ProjectError(f"project {name!r}: coordination.explain_in_full takes true or false")
    return {"landing": landing, "explain_in_full": full, **_scratch_option(scratch, name), **_safety_options(entry, name),
            **_coordinator_knobs(entry, landing, name)}


def _coordinator_knobs(entry: dict, landing: str, name: str) -> dict:
    out = {}
    for key, default in (("coordinator_hand_check", False), ("coordinator_arms_non_safety", False),
                         ("start_silent", True), ("start_model", False)):
        value = entry.get(key, default)
        if not isinstance(value, bool):
            raise ProjectError(f"project {name!r}: coordination.{key} takes true or false")
        out[key] = value
    if out["coordinator_arms_non_safety"] and landing != "merge_ready":
        raise ProjectError(f"project {name!r}: coordination.coordinator_arms_non_safety takes true only with "
                           "landing \"merge_ready\"; set landing to \"merge_ready\" or leave the knob out")
    return out


def _scratch_option(scratch, name: str) -> dict:
    why = (f"project {name!r}: coordination.scratch_dir takes the one folder where drafts may live, "
           "{\"command\": \"<shell command run in the repository at install, whose last output line is the "
           "folder>\"} or {\"env\": \"<variable read at install>\"}, or is left out for none")
    if scratch is None:
        return {}
    if isinstance(scratch, dict):
        kind, value = next(iter(scratch.items())) if len(scratch) == 1 else (None, None)
        if kind not in ("command", "env") or not isinstance(value, str) or not value.strip():
            raise ProjectError(why)
        return {"scratch_command" if kind == "command" else "scratch_env": value.strip()}
    if not isinstance(scratch, str) or not scratch.strip():
        raise ProjectError(why)
    return {"scratch_dir": scratch}


def _safety_options(entry: dict, name: str) -> dict:
    globs, label = entry.get("safety_globs", []), entry.get("safety_label")
    if not isinstance(globs, list) or not all(isinstance(g, str) and g.strip() for g in globs):
        raise ProjectError(f"project {name!r}: coordination.safety_globs takes a list of globs, each a path "
                           "pattern that marks a pull request touching it as a safety pull request")
    if label is not None and (not isinstance(label, str) or not label.strip()):
        raise ProjectError(f"project {name!r}: coordination.safety_label takes the pull request label that "
                           "marks a safety pull request, or is left out")
    return {"safety_globs": tuple(globs), "safety_label": label}


def _split_rule(entry, name: str) -> Optional[SplitRule]:
    if entry is None:
        return None
    why = (f"project {name!r}: split takes workers (a list of worker patterns), files or "
           "lines (the size line), and optional part_files and part_lines, each a whole "
           "number, 1 or more")
    if not isinstance(entry, dict) or set(entry) - set(SplitRule._fields):
        raise ProjectError(why)
    workers = entry.get("workers")
    numbers = {k: entry.get(k) for k in ("files", "lines", "part_files", "part_lines")}
    if (not isinstance(workers, list) or not workers
            or not all(isinstance(w, str) and w.strip() for w in workers)
            or numbers["files"] is None and numbers["lines"] is None
            or any(v is not None and (isinstance(v, bool) or not isinstance(v, int) or v < 1)
                   for v in numbers.values())):
        raise ProjectError(why)
    return SplitRule(tuple(workers), numbers["files"], numbers["lines"],
                     numbers["part_files"] or PART_FILES, numbers["part_lines"] or PART_LINES)
