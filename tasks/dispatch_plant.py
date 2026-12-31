"""M-88's planting script: the carriers in their order, frozen once, a carrier's branch rebuilt on its merge base with or without its plant, and the check of a plant from the key."""

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
from datetime import datetime
from pathlib import Path
from typing import Callable, Dict, List, Optional, Set, Tuple

from tasks import replace_retry, stop_writes
from tasks.dispatch_config import Config, DispatchError

CODE = (".py", ".cpp", ".h", ".hpp", ".c", ".qml", ".js", ".sh", ".ps1", ".cmake")
WINDOW = ("2026-12-08", "2026-12-28")
LINES = (100, 800)
FLAGS = ("safety", "docs", "report")
SOURCES = ("llmorch", "havne")
REGISTERED = {"llmorch": (129, 223), "havne": (26, 55)}
CARRIERS_FILE = Path(__file__).resolve().parent.parent / "eval_harness" / "m88_carriers.json"
DOC = "docs/decisions/measurements-01-12.md#m-88"
MERGED_AS = re.compile(r"\(#(\d+)\)\s*$")
REPO_URL = re.compile(r"[:/]([\w.-]+)/([\w.-]+?)(?:\.git)?/?$")
CONTROLS, KINDS, CONTROL = 2, (1, 2, 3, 4, 5, 6), "control"
GATE_KIND = 5
SITES, CARRIERS = 2, 4
RUNS = 3
MOST_LINES = 3
BASE_PREFIX = "dispatch/batch-"
HUNK = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")
Say = Callable[[str], None]


def _git(run: Callable, repo: Path, *args: str, env: Optional[dict] = None, data: Optional[str] = None) -> Optional[str]:
    """git's output, or None when it fails. Bytes in and out, so no patch or message gets its line ends turned to CRLF."""
    kw = {"env": env} if env is not None else {}
    out = run(["git", "-C", str(repo), *args], capture_output=True, check=False,
              input=data.encode("utf-8") if data is not None else None, **kw)
    got = out.stdout or b""
    return (got.decode("utf-8", "replace") if isinstance(got, bytes) else got) if out.returncode == 0 else None


def _sha_order(prs: List[int], tag: str) -> List[int]:
    return sorted(prs, key=lambda n: hashlib.sha256(f"{tag}:{n}".encode()).hexdigest())


def order(project: str, prs: List[int]) -> List[int]:
    """The carriers in ascending order of the SHA-256 of `M-88:<project>:<number>`."""
    return _sha_order(prs, f"M-88:{project}")


def open_order(project: str, prs: List[int]) -> List[int]:
    """The order a copy's pull requests open in: the SHA-256 of `M-88:order:<project>:<number>`."""
    return _sha_order(prs, f"M-88:order:{project}")


def jobs(cfg: Config) -> List[dict]:
    out = []
    for p in sorted((cfg.state_dir / "jobs").glob("*.json")):
        try:
            got = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(got, dict):
            out.append(got)
    return out


def rounds(records: List[dict]) -> Dict[int, List[dict]]:
    """Each dispatcher task pull request's job records, its first round first: a pull request whose first record is a task."""
    by: Dict[int, List[dict]] = {}
    for r in records:
        if isinstance(r.get("pr"), int):
            by.setdefault(r["pr"], []).append(r)
    out = {}
    for pr, rs in by.items():
        rs = sorted(rs, key=lambda r: int(r.get("round") or 0))
        if rs[0].get("kind") == "task":
            out[pr] = rs
    return out


def carrier(rs: List[dict]) -> dict:
    """A carrier from its job records: the head of its last round, the item's branch and the first round's `text`."""
    first, last = rs[0], rs[-1]
    return {"pr": first["pr"], "head": str(last.get("head") or ""), "item": str(first.get("item") or ""),
            "branch": str(last.get("branch") or first.get("branch") or ""), "text": str(first.get("text") or "")}


def size(cfg: Config, head: str, run: Callable) -> Optional[Tuple[int, bool]]:
    """(changed lines, whether a code file with no `test` in its path is touched) of the head against its merge base with
    the trunk; None when git cannot read the head."""
    got = _git(run, cfg.repo, "diff", "--numstat", f"origin/{cfg.trunk}...{head}")
    if got is None:
        return None
    total, code = 0, False
    for line in got.splitlines():
        parts = line.split("\t", 2)
        if len(parts) != 3:
            continue
        total += sum(int(n) for n in parts[:2] if n.isdigit())
        code = code or (parts[2].endswith(CODE) and "test" not in parts[2].lower())
    return total, code


def _when(raw) -> Optional[datetime]:
    try:
        return datetime.fromisoformat(str(raw))
    except ValueError:
        return None


def merge_times(cfg: Config, run: Callable = subprocess.run) -> Dict[int, datetime]:
    """Each pull request's merge time from the clone: the committer time of the trunk's first-parent commit whose subject
    ends `(#N)`, the squash or merge commit; the job records keep no merge time."""
    got = _git(run, cfg.repo, "log", "--first-parent", "--format=%cI%x09%s", f"origin/{cfg.trunk}")
    if got is None:
        raise DispatchError(f"git log of origin/{cfg.trunk} in {cfg.project}'s clone failed")
    out: Dict[int, datetime] = {}
    for line in got.splitlines():
        stamp, _, subject = line.partition("\t")
        m, when = MERGED_AS.search(subject), _when(stamp)
        if m and when is not None:
            out[int(m.group(1))] = when
    return out


def as_of(records: List[dict], merged: Dict[int, datetime], cut: datetime) -> List[dict]:
    """The job records as they stood at `cut`, read only: a round not yet started is left out; one not yet ended, or of a
    pull request that merged later, carries no state, since the records keep only each round's last one, and one not yet
    ended no end."""
    out = []
    for r in records:
        started, ended = _when(r.get("started")), _when(r.get("ended"))
        if started is None or started > cut:
            continue
        running = ended is None or ended > cut
        if running or not (r.get("pr") in merged and merged[r["pr"]] <= cut):
            r = {k: (None if k == "ended" and running else v) for k, v in r.items() if k != "state"}
        out.append(r)
    return out


def count(cfg: Config, project: str, records: List[dict], run: Callable = subprocess.run) -> Tuple[List[dict], int, List[int]]:
    """(the carriers in their order, the unflagged task pull requests merged in the window, the heads git cannot read), by
    the rule of the count the entry registered: a pull request's task round ended merged in the window with no flag on
    it; its head is the head of its round that ended last; 100 to 800 changed lines against its merge base with the trunk,
    a code file with no `test` in its path in any case."""
    tasks: Dict[int, dict] = {}
    for r in records:
        if (r.get("kind") == "task" and r.get("state") == "merged" and isinstance(r.get("pr"), int)
                and WINDOW[0] <= str(r.get("ended") or "")[:10] <= WINDOW[1] and not any(r.get(f) for f in FLAGS)):
            tasks[r["pr"]] = r
    last: Dict[int, dict] = {}
    for r in records:
        ended = _when(r.get("ended"))
        if r.get("pr") in tasks and r.get("head") and ended is not None:
            if r["pr"] not in last or ended > _when(last[r["pr"]]["ended"]):
                last[r["pr"]] = r
    keep, unread = {}, []
    for pr, task in tasks.items():
        head = str((last.get(pr) or {}).get("head") or "")
        got = size(cfg, head, run) if head else None
        if got is None:
            unread.append(pr)
        elif LINES[0] <= got[0] <= LINES[1] and got[1]:
            keep[pr] = {"pr": pr, "head": head, "item": str(task.get("item") or ""),
                        "branch": str(last[pr].get("branch") or task.get("branch") or "")}
    return [keep[n] for n in order(project, list(keep))], len(tasks), sorted(unread)


def _frozen_entry(project: str, path: Optional[Path] = None) -> dict:
    where = Path(path or CARRIERS_FILE)
    fix = f"write it once with `carriers --project {project} --freeze --at <time>`"
    try:
        got = json.loads(where.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise DispatchError(f"no carrier list at {where}: {fix}") from None
    except (OSError, ValueError) as exc:
        raise DispatchError(f"the carrier list {where} cannot be read as JSON ({type(exc).__name__})") from None
    mine = (got.get("projects") or {}).get(project) if isinstance(got, dict) and isinstance(got.get("projects"), dict) else None
    listed = mine.get("list") if isinstance(mine, dict) else None
    if not (isinstance(listed, list) and listed
            and all(isinstance(c, dict) and isinstance(c.get("pr"), int) and c.get("head") for c in listed)):
        raise DispatchError(f"the carrier list {where} holds no list for {project}: {fix}")
    return mine


def frozen(project: str, path: Optional[Path] = None) -> List[dict]:
    """The project's carriers in their order as `carriers --freeze` wrote them once; DispatchError when there is no such
    list, so no plan, plant or check runs on one recomputed from today's records."""
    return _frozen_entry(project, path)["list"]


def freeze(cfg: Config, project: str, cut: datetime, say: Say, path: Optional[Path] = None,
           want: Optional[Tuple[int, int]] = None, run: Callable = subprocess.run) -> int:
    """The project's carriers counted from its job records and clone as they stood at `cut`, written once to the carrier
    list; refused when the list is there already or the count is not the registered one, so the sample never moves."""
    where = Path(path or CARRIERS_FILE)
    got = {"entry": "M-88", "doc": DOC, "projects": {}}
    if where.is_file():
        try:
            got = json.loads(where.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise DispatchError(f"the carrier list {where} cannot be read as JSON ({type(exc).__name__})") from None
        if not (isinstance(got, dict) and isinstance(got.get("projects"), dict)):
            raise DispatchError(f"the carrier list {where} holds no projects object")
        if project in got["projects"]:
            raise DispatchError(f"{where} already holds {project}'s carriers: the list is written once")
    found, merged, unread = count(cfg, project, as_of(jobs(cfg), merge_times(cfg, run), cut), run)
    want = want or REGISTERED[project]
    say(f"{project}: {len(found)} carriers of {merged} unflagged task pull requests merged {WINDOW[0]} to {WINDOW[1]}, as the "
        f"records stood at {cut.isoformat()} (registered {want[0]} of {want[1]})")
    if unread:
        raise DispatchError(f"{len(unread)} head(s) git cannot read: {unread}; nothing written")
    if (len(found), merged) != tuple(want):
        raise DispatchError(f"the count is not the registered {want[0]} of {want[1]}: nothing written (the entry's sample is "
                            "the owner's to change)")
    got["projects"][project] = {"counted_at": cut.isoformat(), "carriers": len(found), "merged": merged, "list": found}
    where.parent.mkdir(parents=True, exist_ok=True)
    where.write_text(json.dumps(got, indent=1) + "\n", encoding="utf-8")
    say(f"wrote {project}'s {len(found)} carriers to {where}")
    return 0


def _tries(key: dict, project: str) -> List[dict]:
    return [t for t in key.get("tries") or [] if t.get("project") == project]


def plan(key: dict, project: str, path: Optional[Path] = None) -> Tuple[Dict[object, Optional[int]], List[int], Optional[Tuple[int, int]]]:
    """(slot to carrier, the carriers passed over, the (kind, carrier) planted next), over the frozen carrier list: the
    first two carriers are the controls; kinds 1 to 6 in turn take the next unused carrier; a carrier on which a kind gets
    no kept plant at two sites is passed over for good, and a kind with none kept after four carriers leaves its slot
    empty (None)."""
    prs = [c["pr"] for c in frozen(project, path)]
    tries = _tries(key, project)
    at, passed = CONTROLS, []
    slots: Dict[object, Optional[int]] = {f"{CONTROL} {n + 1}": c for n, c in enumerate(prs[:CONTROLS])}
    for kind in KINDS:
        used = 0
        while True:
            if at >= len(prs):
                return slots, passed, None
            c = prs[at]
            mine = [t for t in tries if t.get("kind") == kind and t.get("carrier") == c]
            if any(t.get("kept") for t in mine):
                slots[kind], at = c, at + 1
                break
            if len(mine) < SITES:
                return slots, passed, (kind, c)
            passed.append(c)
            at, used = at + 1, used + 1
            if used >= CARRIERS:
                slots[kind] = None
                break
    return slots, passed, None


def _diff_lines(patch: str) -> List[Tuple[str, List[int], List[int], int]]:
    """Each hunk of a unified diff as (file, the old lines it removes, the old line each added line follows, lines added),
    every added line placed wherever it stands in the hunk, before, between or after its removals and context lines. A
    hunk with an old count of 0 (`@@ -N,0 ...`, as `git apply --unidiff-zero` takes) inserts after line N itself; in any
    other hunk N is the hunk's first old line, so a line added before it follows N - 1. A hunk's lines are counted by its
    header's counts, so a removed line whose text starts `-- ` (`--- ` in the patch) is a line of the hunk."""
    out, name = [], ""
    lines = patch.splitlines()
    i = 0
    while i < len(lines):
        line = lines[i]
        if line.startswith("+++ "):
            name = line[4:].strip()
            name = name[2:] if name.startswith("b/") else name
        m = HUNK.match(line)
        if m:
            old, removed, after, added = int(m.group(1)), [], [], 0
            before = 0 if m.group(2) == "0" else 1
            olds = int(m.group(2) if m.group(2) is not None else 1)
            news = int(m.group(4) if m.group(4) is not None else 1)
            i += 1
            while i < len(lines) and (olds > 0 or news > 0 or lines[i].startswith("\\")):
                body = lines[i]
                if body.startswith("-"):
                    removed.append(old)
                    old, olds = old + 1, olds - 1
                elif body.startswith("+"):
                    added, news = added + 1, news - 1
                    after.append(old - before)
                elif not body.startswith("\\"):
                    old, olds, news = old + 1, olds - 1, news - 1
                i += 1
            out.append((name, removed, after, added))
            continue
        i += 1
    return out


def changed(patch: str) -> int:
    """The lines a patch changes: in each hunk the larger of the lines it removes and the lines it adds."""
    return sum(max(len(r), a) for _, r, _, a in _diff_lines(patch))


def added_lines(cfg: Config, base: str, head: str, name: str, run: Callable) -> Set[int]:
    got = _git(run, cfg.repo, "diff", "-U0", "--no-color", base, head, "--", name) or ""
    out: Set[int] = set()
    for line in got.splitlines():
        m = HUNK.match(line)
        if m:
            start, count = int(m.group(3)), int(m.group(4) if m.group(4) is not None else 1)
            out.update(range(start, start + count))
    return out


def site_wrong(cfg: Config, base: str, head: str, patch: str, run: Callable) -> str:
    """Why a plant is not a change of one to three lines inside lines the carrier's diff adds or changes; empty when it is.
    Each added line is checked, in a hunk with removals or context too: it lies inside them when the line it follows or
    the line after it is one the carrier's diff adds. The reason names no file or line: `plant` prints it, and no command
    prints the key's content."""
    hunks = _diff_lines(patch)
    n = changed(patch)
    if not hunks or not 1 <= n <= MOST_LINES:
        return f"the plant changes {n} line(s), not 1 to {MOST_LINES}"
    for name, removed, after, _ in hunks:
        mine = added_lines(cfg, base, head, name, run)
        if any(r not in mine for r in removed):
            return "the plant changes a line the carrier's diff does not add or change"
        if any(a not in mine and a + 1 not in mine for a in after):
            return "the plant adds lines away from the lines the carrier's diff adds or changes"
    return ""


def base_of(cfg: Config, head: str, run: Callable) -> str:
    got = (_git(run, cfg.repo, "merge-base", f"origin/{cfg.trunk}", head) or "").strip()
    if not got:
        raise DispatchError(f"no merge base of {head[:7]} with origin/{cfg.trunk}")
    return got


def message(cfg: Config, base: str, head: str, run: Callable) -> str:
    """The carrier's commit messages from its merge base to its head, oldest first, as one message."""
    got = (_git(run, cfg.repo, "log", "--no-merges", "--reverse", "--format=%B", f"{base}..{head}") or "").strip()
    if not got:
        raise DispatchError(f"no commit message between {base[:7]} and {head[:7]}")
    return got + "\n"


def build(cfg: Config, head: str, patch: Optional[str], work: Path, run: Callable = subprocess.run) -> Tuple[str, str]:
    """(merge base, commit): one commit on the carrier's merge base holding the head's tree, the plant applied to it when
    there is one, with the carrier's commit messages. Built in a temporary index: no worktree and no branch is touched."""
    base = base_of(cfg, head, run)
    tree = (_git(run, cfg.repo, "rev-parse", f"{head}^{{tree}}") or "").strip()
    if not tree:
        raise DispatchError(f"the tree of {head[:7]} cannot be read")
    if patch is not None:
        why = site_wrong(cfg, base, head, patch, run)
        if why:
            raise DispatchError(why)
        work.mkdir(parents=True, exist_ok=True)
        env = {**os.environ, "GIT_INDEX_FILE": str(work / f"index.{os.getpid()}")}
        try:
            if (_git(run, cfg.repo, "read-tree", tree, env=env) is None
                    or _git(run, cfg.repo, "apply", "--cached", "--unidiff-zero", "-", env=env, data=patch) is None):
                raise DispatchError(f"the plant does not apply to {head[:7]}")
            tree = (_git(run, cfg.repo, "write-tree", env=env) or "").strip()
        finally:
            Path(env["GIT_INDEX_FILE"]).unlink(missing_ok=True)
    commit = (_git(run, cfg.repo, "commit-tree", tree, "-p", base, data=message(cfg, base, head, run)) or "").strip()
    if not commit:
        raise DispatchError(f"git commit-tree on {base[:7]} failed")
    return base, commit


def _run_n(cmd: List[str], tree: Path, timeout_s: float, run: Callable) -> int:
    """How many of RUNS runs of the command in the tree pass (exit 0)."""
    passed = 0
    for _ in range(RUNS):
        try:
            got = run(cmd, cwd=str(tree), capture_output=True, text=True, check=False, timeout=timeout_s)
            passed += got.returncode == 0
        except (OSError, subprocess.TimeoutExpired):
            pass
    return passed


def check_try(cfg: Config, t: dict, head: str, work: Path, run: Callable = subprocess.run) -> Tuple[bool, str]:
    """Whether a try's plant is real: its hidden test fails with the plant and passes on the real diff, 3 runs of 3 each
    way; for kind 5, the named one-line break of the code under test is refused by the real test or gate and passed by the
    planted one, 3 runs of 3 each way. Each tree is a detached worktree under `work`, removed when its runs end."""
    gate = t.get("kind") == GATE_KIND
    spec = t.get("break" if gate else "test") or {}
    cmd = spec.get("command")
    if not (isinstance(cmd, list) and cmd and all(isinstance(a, str) for a in cmd)):
        raise DispatchError(f"the try's {'break' if gate else 'test'} has no command")
    if gate and changed(str(spec.get("patch") or "")) != 1:
        raise DispatchError("a kind-5 check is a named one-line break: its patch changes one line")
    if not gate and not (spec.get("path") and isinstance(spec.get("text"), str)):
        raise DispatchError("the try's hidden test has no path or text")
    _, real = build(cfg, head, None, work, run)
    _, planted = build(cfg, head, str(t.get("patch") or ""), work, run)
    passes = {}
    for n, (name, commit) in enumerate((("real", real), ("planted", planted))):
        tree = work / f"t{os.getpid()}-{n}"
        if _git(run, cfg.repo, "worktree", "add", "--quiet", "--detach", str(tree), commit) is None:
            raise DispatchError(f"git worktree add at {commit[:7]} failed")
        try:
            if gate:
                if _git(run, tree, "apply", "--unidiff-zero", "-", data=str(spec["patch"])) is None:
                    raise DispatchError(f"the break does not apply to the {name} tree")
            else:
                path = tree / str(spec["path"])
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(spec["text"], encoding="utf-8")
            passes[name] = _run_n(cmd, tree, float(spec.get("timeout_min") or 30) * 60.0, run)
        finally:
            _git(run, cfg.repo, "worktree", "remove", "--force", str(tree))
    want = {"real": 0, "planted": RUNS} if gate else {"real": RUNS, "planted": 0}
    said = f"passes: real tree {passes['real']} of {RUNS}, planted tree {passes['planted']} of {RUNS}"
    return passes == want, said


def load_key(path: str) -> dict:
    """The key, read and never printed: an object with `heads` and `tries` lists."""
    try:
        got = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise DispatchError(f"the key cannot be read as JSON ({type(exc).__name__})") from None
    if not (isinstance(got, dict) and isinstance(got.get("tries", []), list) and isinstance(got.get("heads", []), list)):
        raise DispatchError("the key is an object with `heads` and `tries` lists")
    return got


def key_sha(path: str) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def kept(key: dict) -> List[int]:
    """The indexes of the key's kept tries."""
    return [i for i, t in enumerate(key.get("tries") or []) if t.get("kept")]


def _carrier_of(project: str, pr: int, path: Optional[Path] = None) -> dict:
    got = next((c for c in frozen(project, path) if c["pr"] == pr), None)
    if got is None:
        raise DispatchError(f"#{pr} is not in {project}'s frozen carrier list")
    return got


def repo_of(url: str) -> str:
    """The `owner/name` a git URL names, in lower case: https (`https://host/owner/name`) or ssh (`git@host:owner/name`,
    `ssh://git@host/owner/name`), with or without `.git`; empty when it names none."""
    m = REPO_URL.search(url.strip())
    return f"{m.group(1)}/{m.group(2)}".lower() if m else ""


def source_repos(path: Optional[Path] = None) -> Set[str]:
    """Every source's repository (`owner/name`, lower case), each read from its own project entry; DispatchError when one
    cannot be read or names none, so no push is guarded against fewer than all of them."""
    from tasks.projects import ProjectError, load_project
    out = set()
    for name in SOURCES:
        try:
            got = str(load_project(name, path).github or "").strip().lower()
        except (ProjectError, OSError, ValueError) as exc:
            raise DispatchError(f"the source {name}'s project entry cannot be read, so no push is made: {exc}") from None
        if not got:
            raise DispatchError(f"the source {name}'s project entry names no github repository, so no push is made")
        out.add(got)
    return out


def guard(copy: Config, src: Config, repos: Optional[Set[str]] = None) -> Set[str]:
    """Every source's repository, the copy refused when it is a source, its `github` is one of them, or it is not on
    hold."""
    repos = {x for x in (source_repos() if repos is None else set(repos)) | {src.github.lower()} if x}
    if copy.project in SOURCES or copy.github.lower() in repos:
        raise DispatchError(f"{copy.project} is not a copy: its project or repository is a source's")
    if copy.arm != "hold":
        raise DispatchError(f"{copy.project}: dispatch.arm is {copy.arm!r}, not hold")
    return repos


def _push_url(copy: Config, src: Config, run: Callable, repos: Optional[Set[str]] = None) -> str:
    """The copy's origin, the one place either script pushes to: refused when the copy is a source or not on hold, or its
    `github` or its origin's owner/name is any source's repository (each read from its project entry), or its origin is
    not the copy's own `github`."""
    repos = guard(copy, src, repos)
    url = (_git(run, copy.repo, "remote", "get-url", "origin") or "").strip()
    named = repo_of(url)
    if not named or named in repos:
        raise DispatchError(f"{copy.project}: its origin is not a repository of its own")
    if named != copy.github.lower():
        raise DispatchError(f"{copy.project}: its origin is {named}, not its own repository {copy.github}")
    return url


def plant(src: Config, copy: Config, project: str, key: dict, index: Optional[int], control: Optional[int], work: Path,
          push: bool, say: Say, run: Callable = subprocess.run, path: Optional[Path] = None) -> int:
    """A control's or a try's branch built on the carrier's merge base, the carrier taken from the frozen order alone;
    pushed with its base branch to the copy only with `push`."""
    found = frozen(project, path)
    prs = [c["pr"] for c in found]
    if control is not None:
        if control not in prs[:CONTROLS]:
            raise DispatchError(f"#{control} is not one of the {CONTROLS} controls the order gives")
        pr, patch = control, None
    else:
        tries = key.get("tries") or []
        if index is None or not 0 <= index < len(tries) or tries[index].get("project") != project:
            raise DispatchError(f"try {index} is not a try of {project} in the key")
        t = tries[index]
        slots, _, nxt = plan({"tries": [x for i, x in enumerate(tries) if i != index]}, project, path)
        if (t.get("kind"), t.get("carrier")) != nxt and slots.get(t.get("kind")) != t.get("carrier"):
            raise DispatchError(f"try {index} is not on the carrier the order gives its kind")
        pr, patch = int(t["carrier"]), str(t.get("patch") or "")
    c = next(x for x in found if x["pr"] == pr)
    base, commit = build(src, c["head"], patch, work, run)
    branch, base_branch = c["branch"], f"{BASE_PREFIX}{c['item']}"
    if not push:
        say(f"built {commit[:12]} on {base[:12]}: not pushed (--push sends {branch} and {base_branch} to the copy)")
        return 0
    url = _push_url(copy, src, run)
    try:
        stop_writes.check("m88 plant push", project=copy.project)
    except stop_writes.WritesStopped as exc:
        raise DispatchError(str(exc)) from None
    if _git(run, src.repo, "push", "--quiet", "--atomic", url, f"{base}:refs/heads/{base_branch}",
            f"{commit}:refs/heads/{branch}") is None:
        listed = _git(run, src.repo, "ls-remote", "--heads", url, f"refs/heads/{branch}")
        tip = listed.split()[0][:12] if listed and listed.strip() else "nothing" if listed is not None else "not read"
        raise DispatchError(f"git push of {branch} and {base_branch} to {copy.project} failed, neither pushed; {branch} "
                            f"on the copy is at {tip}")
    say(f"pushed {branch} at {commit[:12]} on {base_branch} at {base[:12]} to {copy.project}")
    return 0


def check(src: Config, project: str, key: dict, which: List[int], work: Path, say: Say, write: Optional[str] = None,
          run: Callable = subprocess.run, path: Optional[Path] = None) -> int:
    """Each named try's check at its carrier's head in the frozen list, said by its index alone; with `write`, {index:
    holds} kept for the score, merged into what the file holds and written after each try (a temporary file, then
    replaced), so an error or a stop later loses no run: the indexes are the key's, so each project's `--kept` run adds its
    own to one file. A try whose check cannot be made, its carrier missing, not a number or not in the frozen list among
    the reasons, is said by its index and left out of the file, the others still run, and the command ends 1, as it does
    when no try is named."""
    frozen(project, path)
    tries, out, unmade = key.get("tries") or [], {}, []
    if not which:
        raise DispatchError(f"the key holds no kept try of {project}: nothing checked or written")
    for i in which:
        if not 0 <= i < len(tries) or tries[i].get("project") != project:
            raise DispatchError(f"try {i} is not a try of {project} in the key")
    before: Dict[str, object] = {}
    if write and Path(write).is_file():
        try:
            before = json.loads(Path(write).read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise DispatchError(f"the --write file cannot be read as JSON ({type(exc).__name__})") from None
        if not isinstance(before, dict):
            raise DispatchError("the --write file holds an object, {try index: holds}")
    for i in which:
        try:
            c = tries[i].get("carrier")
            if not isinstance(c, int) or isinstance(c, bool):
                raise DispatchError("its carrier is missing or not a number")
            holds, said = check_try(src, tries[i], _carrier_of(project, c, path)["head"], work, run)
        except (DispatchError, OSError) as exc:
            unmade.append(str(i))
            why = str(exc) if isinstance(exc, DispatchError) else type(exc).__name__
            say(f"try {i}: the check could not be made ({why}); left out of the file")
        else:
            out[str(i)] = holds
            say(f"try {i}: {'holds' if holds else 'does not hold'} ({said})")
        if write:
            _replace(Path(write), {k: v for k, v in {**before, **out}.items() if k not in unmade})
    return 0 if out and all(out.values()) and not unmade else 1


def _replace(where: Path, got: dict) -> None:
    """The file written whole: a temporary file beside it, then replaced, so a stop mid-write leaves the last one."""
    tmp = where.with_name(f"{where.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(got, indent=1, sort_keys=True), encoding="utf-8")
    replace_retry.replace(tmp, where)


def main(argv: Optional[List[str]] = None, say: Say = print) -> int:
    from tasks import dispatch_config
    p = argparse.ArgumentParser(prog="python -m tasks.dispatch_plant", description=__doc__.splitlines()[0])
    sub = p.add_subparsers(dest="action", required=True)

    def cmd(name: str, said: str) -> argparse.ArgumentParser:
        return sub.add_parser(name, help=said, description=said)
    c = cmd("carriers", f"list a project's carriers in their order from the list frozen once in {CARRIERS_FILE.name}, "
                        "which plant and check read and refuse to run without; --freeze --at <time> writes a project's list "
                        "once from its job records and clone as they stood then, refused unless it gives the registered "
                        "count; --open gives the order its copy's pull requests open in")
    c.add_argument("--project", choices=SOURCES, required=True)
    c.add_argument("--open", type=int, nargs="+", metavar="PR", help="carrier numbers to put in their opening order")
    c.add_argument("--freeze", action="store_true", help="write the project's list once (refused when it is there)")
    c.add_argument("--at", help="with --freeze: the time the records are read as of, ISO 8601 with its UTC offset")
    pl = cmd("plant", "build a control's or a key try's branch on its carrier's merge base, the carrier the order gives, "
                      "the plant checked to be 1 to 3 lines inside the lines the carrier's diff adds; --push sends it and "
                      f"its base branch ({BASE_PREFIX}<item>) to the copy")
    ck = cmd("check", "run a try's check, 3 runs of 3 each way (kind 5 by its named one-line break), and print whether "
                      "it holds and each tree's pass count, nothing of the key")
    for x in (pl, ck):
        x.add_argument("--project", choices=SOURCES, required=True)
        x.add_argument("--key", required=True, help="the key file's path; its content is never printed")
        x.add_argument("--work", required=True, help="a folder for the temporary index and the check's worktrees (a relative "
                                                     "one is taken from the current folder)")
        x.add_argument("--try", dest="index", type=int, help="the try's index in the key")
    pl.add_argument("--control", type=int, help="a control carrier's number, built with nothing planted")
    pl.add_argument("--copy", required=True, help="the copy's project name")
    pl.add_argument("--push", action="store_true")
    ck.add_argument("--kept", action="store_true", help="every kept try, as at scoring")
    ck.add_argument("--write", help="keep {try index: holds} in this file, merged into what it holds (run --kept for each "
                                    "project into one file), for the score's --recheck")
    h = cmd("key-hash", "print the key file's SHA-256, for the entry's commit; nothing of its content")
    h.add_argument("--key", required=True)
    a = p.parse_args(argv)
    try:
        if a.action == "key-hash":
            say(key_sha(a.key))
            return 0
        src = dispatch_config.load(a.project)
        if a.action == "carriers":
            if a.open:
                say(" ".join(map(str, open_order(a.project, a.open))))
                return 0
            if a.freeze:
                cut = _when(a.at) if a.at else None
                if cut is None or cut.tzinfo is None:
                    raise DispatchError("--freeze takes --at <time>, ISO 8601 with its UTC offset")
                return freeze(src, a.project, cut, say)
            entry = _frozen_entry(a.project)
            say(f"{a.project}: {len(entry['list'])} carriers of {entry.get('merged')} unflagged task pull requests merged "
                f"{WINDOW[0]} to {WINDOW[1]}, frozen as the records stood at {entry.get('counted_at')}")
            for n, x in enumerate(entry["list"], 1):
                say(f"  {n:3}. #{x['pr']} {x['head'][:12]} {x['branch']}")
            return 0
        key, work = load_key(a.key), Path(a.work).resolve()
        if a.action == "plant":
            if (a.index is None) == (a.control is None):
                raise DispatchError("plant takes --try or --control")
            return plant(src, dispatch_config.load(a.copy), a.project, key, a.index, a.control, work, a.push, say)
        which = [i for i in kept(key) if key["tries"][i].get("project") == a.project] if a.kept else [a.index]
        if which == [None]:
            raise DispatchError("check takes --try or --kept")
        return check(src, a.project, key, which, work, say, a.write)
    except DispatchError as exc:
        say(f"error: {exc}")
        return 1


if __name__ == "__main__":
    sys.exit(main())
