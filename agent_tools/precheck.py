"""A project's cheap CI checks run locally on a git range: its scripts from ci.yml's lines and clang-tidy on the changed C++; no model."""

import json
import os
import re
import shlex
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Callable, Dict, List, NamedTuple, Optional, Set, Tuple

from agent_tools import (
    generated_files,
    mutants,
    precheck_caps,
    precheck_checks,
    precheck_syntax,
    precheck_tidy,
    precheck_types,
    proc_tree,
    stale_pins,
    ui_screens,
    weakened_tests,
)
from tasks import github_host

WORKFLOW = ".github/workflows/ci.yml"
NOT_READ = "not read: git diff failed"
TIDY_SCRIPT = "scripts/tidy.sh"
TIDY_PIN = ".github/clang-tidy-requirements.txt"
TREES = ("build-tidy-qt", "build-tidy")
DATABASE = "compile_commands.json"
VENV_TIDY = ("build-tidy-venv/Scripts/clang-tidy.exe", "build-tidy-venv/bin/clang-tidy")
SELECT = (("scope", "docs_size.py"), ("scope", "filelength_check.py"), ("cited-tests", "docs_lint.py"),
          ("cited-tests", "docs_only.py"), ("cited-tests", "docs_map.py"), ("workflow-check", "comment_check.py"))
DOC_SELECT = (("comments", "adr_check.py"),)
TRUNK_WORD = '${TRUNK:+--trunk "$TRUNK"}'
SOURCE_EXT = (".c", ".cc", ".cpp", ".cxx")
HEADER_EXT = (".h", ".hh", ".hpp", ".hxx")
MAX_PER_HEADER = 12
TIMEOUT = 900
FIRST_LINES = 6
LINE_CHARS = 160
SIZE_CHECK = re.compile(r"\[readability-function-(size|cognitive-complexity)\]$")
DIAGNOSTIC = re.compile(r"(warning|error): ")
DIAGNOSTIC_AT = re.compile(r"^(.+?):(\d+):\d+: (warning|error): ")
HUNK = re.compile(r"^@@ -\S+ \+(\d+)(?:,(\d+))? @@")
JOB = re.compile(r"^  ([A-Za-z0-9_-]+):\s*$")
COMMIT_ID = re.compile(r"[0-9a-f]{40}(?:[0-9a-f]{24})?")
INCLUDE = re.compile(r'#\s*include\s*[<"]([^>"]+)[>"]')
CI_LINE = re.compile(r"python3? (?:(-[PI]) )?(scripts/\w+\.py)([^|)&;\n]*)")
Runner = Callable[[List[str], str, Optional[dict]], Tuple[int, str]]


class PrecheckError(Exception):
    """A repository or range that cannot be read; the message says why."""


class Result(NamedTuple):
    name: str
    status: str
    detail: List[str]


def run_process(argv: List[str], cwd: str, env: Optional[dict] = None) -> Tuple[int, str]:
    """Exit status (127 when the program is missing, 124 on a timeout) and stdout and stderr together; a timeout, an
    interrupt or a stop signal ends the command's whole tree, a wsl.exe script's Linux processes too."""
    full = {**os.environ, "PYTHONDONTWRITEBYTECODE": "1", **(env or {})}
    try:
        done = proc_tree.run(mutants.with_git_bash(argv), cwd, full, TIMEOUT)
    except FileNotFoundError:
        return 127, f"{argv[0]}: not found"
    except mutants.PlanError as exc:
        return 127, str(exc)
    except subprocess.TimeoutExpired:
        return 124, f"{' '.join(argv[:3])}: no answer in {TIMEOUT} s"
    return done.returncode, (done.stdout + done.stderr).decode("utf-8", "replace")


def _git(run: Runner, repo: str, args: List[str]) -> str:
    code, out = run(["git", "--no-optional-locks", "-C", repo, *args], repo, None)
    if code != 0:
        raise PrecheckError(f"git {' '.join(args[:2])} failed in {repo}: {out.strip()[:200]}")
    return out


def _try(run: Runner, repo: str, args: List[str]) -> Optional[str]:
    code, out = run(["git", "--no-optional-locks", "-C", repo, *args], repo, None)
    return out.strip() if code == 0 else None


def _origin(run: Runner, repo: str) -> str:
    url = (_try(run, repo, ["config", "--get", "remote.origin.url"]) or "").rstrip("/")
    tail = re.sub(r"\.git$", "", url).replace(":", "/").split("/")[-2:]
    return "/".join(tail).lower() if len(tail) == 2 and all(tail) else ""


def _common_dir(run: Runner, repo: str) -> str:
    found = _try(run, repo, ["rev-parse", "--path-format=absolute", "--git-common-dir"])
    return os.path.normcase(str(Path(found).resolve())) if found else ""


def checkout_here(root, github: str = "", here: str = ".", run: Runner = run_process) -> str:
    """The checkout holding `here` when it is the project's (a worktree of its root, or a clone of its origin), else the root."""
    top = _try(run, here, ["rev-parse", "--show-toplevel"])
    if not top:
        return str(root)
    common = _common_dir(run, top)
    if common and common == _common_dir(run, str(root)):
        return str(Path(top))
    origin = _origin(run, top)
    return str(Path(top)) if origin and origin in {github.lower(), _origin(run, str(root))} else str(root)


def _fresher(run: Runner, repo: str, ref: str) -> Optional[Tuple[str, int]]:
    """(origin/ref, commits it is ahead) when the local branch ref is strictly behind it; no fetch."""
    remote = f"origin/{ref}"
    local = _try(run, repo, ["rev-parse", "--verify", "--quiet", f"refs/heads/{ref}"])
    there = _try(run, repo, ["rev-parse", "--verify", "--quiet", f"refs/remotes/{remote}"])
    if not local or not there or local == there:
        return None
    if _try(run, repo, ["merge-base", "--is-ancestor", local, there]) is None:
        return None
    ahead = _try(run, repo, ["rev-list", "--count", f"{local}..{there}"])
    return remote, int(ahead or 0)


def commits(run: Runner, repo: str, refs: List[str]) -> List[str]:
    """The commit id of each ref, read in one rev-parse; when that does not answer one id each, a
    `rev-parse --verify` of each in turn, so a ref that does not resolve fails with that error."""
    if not any(ref.startswith("-") for ref in refs):
        code, out = run(["git", "--no-optional-locks", "-C", repo, "rev-parse", *(f"{r}^{{commit}}" for r in refs)],
                        repo, None)
        found = out.split()
        if code == 0 and len(found) == len(refs) and all(COMMIT_ID.fullmatch(f) for f in found):
            return found
    return [_git(run, repo, ["rev-parse", "--verify", f"{r}^{{commit}}"]).strip() for r in refs]


def resolve_range(run: Runner, repo: str, spec: str) -> Tuple[str, str, List[str]]:
    """(base, head, notes): the commit ids of A..B, A read from origin/A when the local branch A is behind it,
    then from the merge-base of A and B, so files a merge brought in from A are not the change's.

    The head must be the checkout's HEAD, since the scripts read the tree.
    """
    parts = spec.split("..")
    if len(parts) != 2 or not all(parts):
        raise PrecheckError(f"not a range: {spec!r} (base..head)")
    notes = []
    fresher = _fresher(run, repo, parts[0])
    if fresher:
        notes.append(f"{parts[0]} is {fresher[1]} commits behind {fresher[0]}: read {fresher[0]} as the base "
                     "(no fetch: fetch to refresh it)")
        parts[0] = fresher[0]
    base, head, here = commits(run, repo, [*parts, "HEAD"])
    if head != here:
        raise PrecheckError(f"{parts[1]} is not the checkout's HEAD in {repo}: check it out, or pass the "
                            "worktree that has it with --repo")
    fork = _try(run, repo, ["merge-base", base, head])
    if fork and fork != base:
        notes.append(f"{parts[0]} is not an ancestor of {parts[1]}: read their merge-base {fork[:12]} as the base, "
                     "as CI does")
        base = fork
    return base, head, notes


def changed_files(run: Runner, repo: str, base: str, head: str) -> List[str]:
    out = _git(run, repo, ["diff", "--name-only", "--no-renames", "--diff-filter=ACMR", "-z", base, head])
    return [p for p in out.split("\0") if p]


def _job_lines(text: str, job: str) -> List[str]:
    lines, inside = [], False
    for line in text.splitlines():
        match = JOB.match(line)
        if match:
            inside = match.group(1) == job
        elif inside:
            lines.append(line)
    return lines


def is_doc(path: str) -> bool:
    return path.startswith("docs/") or path.endswith(".md")


def ci_commands(text: str, base: str, head: str, present: Callable[[str], bool] = lambda script: True,
                changed: Optional[List[str]] = None, trunk: str = ""
                ) -> Tuple[List[Tuple[str, List[str]]], List[Result]]:
    """(name, argv) of each selected script's lines in ci.yml (its named job first, any job else); a script the repo has with no line is a failure.
    The DOC_SELECT scripts (the ADR check) run when `changed` holds a doc, and a project whose ci.yml has no line for one does without it;
    the line's `--trunk` option reads `trunk` (none when empty)."""
    found: List[Tuple[str, List[str]]] = []
    lost: List[Result] = []
    docs = any(is_doc(p) for p in changed or [])
    for job, script in SELECT + (DOC_SELECT if docs else ()):
        if not present(script):
            continue
        hits = [m for line in _job_lines(text, job) for m in CI_LINE.finditer(line) if m.group(2) == f"scripts/{script}"]
        hits = hits or [m for m in CI_LINE.finditer(text) if m.group(2) == f"scripts/{script}" and m.group(3).count('"') % 2 == 0]
        if not hits and (job, script) not in DOC_SELECT:
            lost.append(Result(script, "fail", [f"{WORKFLOW} job {job} has no python3 line for "
                                                f"scripts/{script}: update SELECT in agent_tools/precheck.py"]))
        for m in hits:
            words = m.group(3).replace(TRUNK_WORD, f"--trunk {trunk}" if trunk else "")
            args = [_substitute(a, base, head) for a in shlex.split(words)]
            found.append((f"{script[:-3]} {' '.join(args[:1])}".strip(),
                          [sys.executable, *([m.group(1)] if m.group(1) else []), m.group(2), *args]))
    return found, lost


def _substitute(word: str, base: str, head: str) -> str:
    if word in ("$base", "$BASE"):
        return base
    if word == "HEAD":
        return head
    if "$" in word:
        raise PrecheckError(f"{WORKFLOW} passes {word}: teach agent_tools/precheck.py what it is")
    return word


def _first_lines(out: str) -> List[str]:
    lines = [ln.rstrip()[:LINE_CHARS] for ln in out.splitlines() if ln.strip()]
    return lines[:FIRST_LINES] + ([f"... {len(lines) - FIRST_LINES} more lines"] if len(lines) > FIRST_LINES else [])


def script_result(name: str, code: int, out: str) -> Result:
    """pass on exit 0; fail with the output's first lines; error, never a pass, on a nonzero exit with nothing to read."""
    if code == 0:
        return Result(name, "pass", [])
    shown = _first_lines(out)
    if not shown:
        return Result(name, "error", [f"did not run: exit {code}; no output"])
    return Result(name, "fail", shown)


def tidy_dirs(text: str) -> Tuple[str, ...]:
    """The folders scripts/tidy.sh checks, read from its file filter."""
    match = re.search(r"grep -E '/\(([\w|]+)\)/", text)
    if not match:
        raise PrecheckError(f"{TIDY_SCRIPT} has no folder filter precheck can read: update tidy_dirs")
    return tuple(match.group(1).split("|"))


def tidy_pin(text: str) -> str:
    match = re.search(r"^clang-tidy==([0-9.]+)", text, re.M)
    return match.group(1) if match else ""


def _tidy_binary(repo: str, env: dict, run: Runner) -> Optional[str]:
    """$CLANG_TIDY, the checkout's venv, the main worktree's venv (a lane's linked worktree has none), else PATH's."""
    if env.get("CLANG_TIDY"):
        return env["CLANG_TIDY"]
    common = _try(run, repo, ["rev-parse", "--path-format=absolute", "--git-common-dir"])
    roots = [Path(repo)] + ([Path(common).parent] if common and Path(common).is_absolute() else [])
    for root in roots:
        for rel in VENV_TIDY:
            if (root / rel).is_file():
                return str(root / rel)
    return shutil.which("clang-tidy", path=env.get("PATH"))


def changed_lines(run: Runner, repo: str, base: str, head: str) -> Dict[str, Set[int]]:
    """Each changed file's head line numbers that base..head adds or rewrites, read from its -U0 hunks."""
    out = _git(run, repo, ["diff", "-U0", "--no-renames", "--diff-filter=ACMR", "--no-color", base, head])
    lines: Dict[str, Set[int]] = {}
    path = ""
    for line in out.splitlines():
        if line.startswith("+++ "):
            path = "" if line.endswith("/dev/null") else line[4:].removeprefix("b/")
            continue
        hunk = HUNK.match(line)
        if hunk and path:
            start, count = int(hunk.group(1)), int(hunk.group(2) or "1")
            lines.setdefault(path, set()).update(range(start, start + count))
    return lines


def _trees(repo: str) -> List[str]:
    """The folders holding a compile_commands.json: the repo's own tidy trees first, then each other build*/ one."""
    found = [t for t in sorted(p.name for p in Path(repo).glob("build*") if (p / DATABASE).is_file())]
    return sorted(found, key=lambda t: (t not in TREES, TREES.index(t) if t in TREES else 0, t))


def _external_database(repo: str, db_path: str) -> Dict[str, str]:
    """Each source in a compile database kept outside the checkout (a WSL build), by its repo-relative path, with its folder."""
    path = Path(db_path).expanduser()
    path = path if path.is_absolute() else Path(repo) / path
    try:
        entries = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    files: Dict[str, str] = {}
    for entry in entries:
        name = str(entry.get("file", "")).replace("\\", "/")
        parts = name.split("/")
        for i in range(len(parts)):
            rel = "/".join(parts[i:])
            if i and (Path(repo) / rel).is_file():
                files[rel] = str(path.parent)
                break
    return files


def _database(repo: str) -> Dict[str, str]:
    """Each source file's repo-relative path in the first compile database under the repo that lists it, with its tree."""
    root = Path(repo).resolve().as_posix().lower().rstrip("/") + "/"
    files: Dict[str, str] = {}
    for tree in reversed(_trees(repo)):
        path = Path(repo) / tree / DATABASE
        try:
            entries = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        for entry in entries:
            name = str(entry.get("file", "")).replace("\\", "/")
            if not Path(name).is_absolute():
                name = (Path(repo) / tree / name).resolve().as_posix()
            if name.lower().startswith(root):
                files[name[len(root):]] = tree
    return files


def _main_worktree(run: Runner, repo: str) -> str:
    """The main worktree's folder (the first `git worktree list` entry) when `repo` is a linked one, else empty."""
    listed = _try(run, repo, ["worktree", "list", "--porcelain"]) or ""
    first = next((ln[len("worktree "):] for ln in listed.splitlines() if ln.startswith("worktree ")), "")
    if not first or Path(first).resolve() == Path(repo).resolve():
        return ""
    return first


def _main_database(repo: str, run: Runner) -> Tuple[Dict[str, str], List[str]]:
    """A linked worktree's fallback: the main worktree's database mapped to this worktree's files by repo-relative path,
    each with its absolute tree, and the note saying whose it is."""
    main = _main_worktree(run, repo)
    found = _database(main) if main else {}
    files = {rel: str(Path(main) / tree) for rel, tree in found.items() if (Path(repo) / rel).is_file()}
    if not files:
        return {}, []
    trees = ", ".join(sorted({Path(t).as_posix() for t in files.values()}))
    return files, [f"compile database {trees} is the main worktree's: this worktree has none, and its include paths "
                   "point at the main worktree, so a header changed only in this worktree is read from main's copy"]


def _texts(repo: str, database: Dict[str, str], dirs: Tuple[str, ...]) -> Dict[str, str]:
    paths = [s for s in database if s.endswith(SOURCE_EXT)]
    for folder in dirs:
        paths += [p.relative_to(repo).as_posix() for p in (Path(repo) / folder).rglob("*")
                  if p.suffix in HEADER_EXT and p.is_file()]
    return {p: _read(repo, p) for p in sorted(set(paths))}


def _includers(header: str, texts: Dict[str, str]) -> List[str]:
    """Sources in the database that include the header, directly or through headers that do, the same stem first."""
    names, seen = {Path(header).name}, {header}
    sources: List[str] = []
    grew = True
    while grew:
        grew = False
        for path, body in texts.items():
            if path in seen or not names & {Path(i).name for i in INCLUDE.findall(body)}:
                continue
            seen.add(path)
            if path.endswith(SOURCE_EXT):
                sources.append(path)
            else:
                names.add(Path(path).name)
                grew = True
    stem = Path(header).stem
    return sorted(sources, key=lambda s: (Path(s).stem != stem, s))


def _read(repo: str, rel: str) -> str:
    try:
        return (Path(repo) / rel).read_text(encoding="utf-8")
    except OSError:
        return ""


def tidy_targets(repo: str, files: List[str], dirs: Tuple[str, ...], database: Dict[str, str]
                 ) -> Tuple[List[str], List[str], List[str]]:
    """(sources to run, sources missing from the database, header notes) for the changed C++."""
    covered = [f for f in files if f.split("/", 1)[0] in dirs and f.endswith(SOURCE_EXT + HEADER_EXT)]
    run, missing, notes = [], [], []
    texts = _texts(repo, database, dirs) if any(p.endswith(HEADER_EXT) for p in covered) else {}
    for path in covered:
        if path.endswith(SOURCE_EXT):
            (run if path in database else missing).append(path)
            continue
        sources = _includers(path, texts)
        if not sources:
            notes.append(f"{path}: no source in the compile database includes it")
            continue
        if len(sources) > MAX_PER_HEADER:
            notes.append(f"{path}: {MAX_PER_HEADER} of {len(sources)} sources including it")
        run += sources[:MAX_PER_HEADER]
    return list(dict.fromkeys(run)), missing, notes


class Tidied(NamedTuple):
    """What clang-tidy's run on one machine gave: the result, and whether that machine could run it at all (a
    clang-tidy found, at CI's pin or newer, and a compile database)."""
    result: Result
    ran: bool = True


def tidy_check(repo: str, base: str, head: str, run: Runner, env: dict, compile_db: str = "", soft: bool = False,
               lanes: Optional[Path] = None, project: str = "") -> Result:
    """clang-tidy on the range's changed C++; with lanes.json's `hosts.steps.tidy`, on a hosts.json host first (or,
    with prefer local, only when this machine cannot run it), this machine taking it when no host does (ADR-0242)."""
    name = "clang-tidy"
    files = changed_files(run, repo, base, head)
    try:
        dirs = tidy_dirs(_read(repo, TIDY_SCRIPT))
    except PrecheckError as exc:
        return Result(name, "fail", [str(exc)])
    covered = [f for f in files if f.split("/", 1)[0] in dirs and f.endswith(SOURCE_EXT + HEADER_EXT)]
    if not covered:
        return Result(name, "skipped", [f"no changed C or C++ under {', '.join(d + '/' for d in dirs)}"])
    from agent_tools import precheck_tidy_host
    placement, said = precheck_tidy_host.placement(lanes, env, project)
    if placement is not None and placement.spec.prefer == "remote":
        got = precheck_tidy_host.serve(placement, repo, base, head, files, dirs, covered, run, env, project, said)
        if got is not None:
            return got
    here = _tidy_here(repo, base, head, run, env, compile_db, soft, files, dirs, covered)
    if placement is not None and placement.spec.prefer == "local" and not here.ran:
        got = precheck_tidy_host.serve(placement, repo, base, head, files, dirs, covered, run, env, project, said)
        if got is not None:
            return got
    return here.result._replace(detail=said + here.result.detail) if said else here.result


def tidy_admit(binary: str, run: Runner, repo: str, pin: str, env: dict, cannot: str,
               hint: Callable[[str], str] = lambda why: why, shown: str = "") -> Tuple[Optional[Result], List[str]]:
    """(the refusal when the binary cannot judge the range, else None; the warning for one newer than CI's pin);
    `shown` names where the binary is, the binary itself by default."""
    code, out = run([binary, "--version"], repo, None)
    version = re.search(r"version ([0-9.]+)", out)
    if code != 0 or not version:
        return Result("clang-tidy", "fail", [f"{shown or binary} does not run: {out.strip()[:120]}"]), []
    if version.group(1) != pin and env.get("CLANG_TIDY_ANY") != "1":
        if _major(version.group(1)) <= _major(pin):
            return Result("clang-tidy", cannot,
                          [hint(f"clang-tidy at {shown or binary} is {version.group(1)}; CI pins {pin}")]), []
        return None, [f"warning: clang-tidy {version.group(1)} is newer than CI's {pin}: a pass here is not "
                      "proof CI passes"]
    return None, []


def tidy_notes(repo: str, covered: List[str]) -> List[str]:
    if not precheck_tidy.has_ratchet(repo):
        return []
    return [f"{h}: a header's size baseline lines are judged by an unsharded tidy run alone: left to CI"
            for h in covered if h.endswith(HEADER_EXT)]


def _tidy_here(repo: str, base: str, head: str, run: Runner, env: dict, compile_db: str, soft: bool, files: List[str],
               dirs: Tuple[str, ...], covered: List[str]) -> Tidied:
    cannot = "skipped" if soft else "fail"
    binary = _tidy_binary(repo, env, run)
    pin = tidy_pin(_read(repo, TIDY_PIN))
    if not binary:
        return Tidied(_not_run(repo, run, soft, _install_hint("clang-tidy is not installed"), "fail"), False)
    refused, warning = tidy_admit(binary, run, repo, pin, env, cannot, _install_hint)
    if refused is not None:
        return Tidied(refused, False)
    database, borrowed = _external_database(repo, compile_db) if compile_db else _database(repo), []
    if not database and not compile_db:
        database, borrowed = _main_database(repo, run)
    if not database:
        return Tidied(_not_run(repo, run, soft, _no_database(repo, compile_db), "skipped"), False)
    if soft:
        precheck_tidy.reset(_common_dir(run, repo))
    targets, missing, notes = tidy_targets(repo, files, dirs, database)
    changed = changed_lines(run, repo, base, head) if warning else None
    return Tidied(_run_tidy(repo, binary, database, targets, missing, warning + borrowed + notes + tidy_notes(repo, covered),
                            run, changed, bool(borrowed)))


def _not_run(repo: str, run: Runner, soft: bool, reason: str, status: str) -> Result:
    """clang-tidy that cannot run here: in the pre-push hook a warning with the fix that counts this clone's pushes
    it skipped, elsewhere `status` with the fix."""
    if not soft:
        return Result("clang-tidy", status, [reason])
    count, since = precheck_tidy.count_skip(_common_dir(run, repo))
    return Result("clang-tidy", "warn", precheck_tidy.skip_warning(reason, count, since))


def _no_database(repo: str, compile_db: str) -> str:
    if compile_db:
        return (f"no usable {DATABASE} at {compile_db} (the project's compile_db): configure the WSL build with "
                "-DCMAKE_EXPORT_COMPILE_COMMANDS=ON and point compile_db at its folder's file")
    return (f"no {DATABASE} under {Path(repo).resolve().as_posix()}/build*/ with this checkout's paths: configure "
            "one with -DCMAKE_EXPORT_COMPILE_COMMANDS=ON (Havne's CMakeLists and presets don't set it), or run "
            "scripts/tidy.sh --qt <Qt kit> build-tidy-qt here once")


def _major(version: str) -> int:
    return int(version.split(".")[0]) if version[:1].isdigit() else 0


def _install_hint(why: str) -> str:
    return (f"{why}: python -m venv build-tidy-venv, then build-tidy-venv/Scripts/pip install "
            f"--require-hashes -r {TIDY_PIN} (bin/pip off Windows), or set CLANG_TIDY")


def _unchanged(line: str, changed: Optional[Dict[str, Set[int]]]) -> bool:
    """True when a newer clang-tidy than CI's flags a line the range does not change: CI's version is the judge."""
    where = DIAGNOSTIC_AT.match(line)
    if changed is None or not where:
        return False
    path, number = where.group(1), int(where.group(2))
    return not any(number in rows and (path == f or path.endswith("/" + f)) for f, rows in changed.items())


def _borrowed_error(code: int, out: str, lines: List[str]) -> str:
    """Why a run against a borrowed database cannot be judged: a compile error, a missing file, or a bare nonzero exit."""
    broken = [ln for ln in lines if "[clang-diagnostic-error]" in ln or "file not found" in ln]
    if broken:
        return broken[0][:LINE_CHARS]
    if code != 0 and not lines:
        return f"clang-tidy exited {code}: {out.strip()[:120]}"
    return ""


def _run_tidy(repo: str, binary: str, database: Dict[str, str], targets: List[str], missing: List[str],
              notes: List[str], run: Runner, changed: Optional[Dict[str, Set[int]]] = None,
              borrowed: bool = False) -> Result:
    found: List[str] = []
    skipped: List[str] = []
    checked: List[str] = []
    sized: List[str] = []
    measures: List[str] = []
    unchanged = 0
    for path in targets:
        code, out = run([binary, "-p", database[path], "--quiet", path], repo, None)
        lines = sorted({ln.replace("\\", "/") for ln in out.splitlines() if DIAGNOSTIC.search(ln)})
        reason = _borrowed_error(code, out, lines) if borrowed else ""
        if reason:
            skipped.append(f"{path}: skipped, the main worktree's compile database cannot build it: {reason}")
            continue
        checked.append(path)
        sized += [ln for ln in lines if SIZE_CHECK.search(ln)]
        measures += [ln for ln in out.splitlines() if precheck_tidy.SIZE_NOTE.search(ln)]
        judged = [ln for ln in lines if not SIZE_CHECK.search(ln)]
        unchanged += sum(1 for ln in judged if _unchanged(ln, changed))
        found += [f"{ln[:LINE_CHARS]}" for ln in judged if not _unchanged(ln, changed)]
        if code != 0 and not lines:
            found.append(f"{path}: clang-tidy exited {code}: {out.strip()[:120]}")
    shown = skipped[:FIRST_LINES] + ([f"... {len(skipped) - FIRST_LINES} more files skipped the same way"]
                                     if len(skipped) > FIRST_LINES else [])
    notes = notes + shown + [f"{m}: not in the compile database, skipped (a platform CI's tidy does not compile)"
                               for m in missing]
    if skipped and len(skipped) == len(targets):
        return Result("clang-tidy", "skipped", shown + [n for n in notes if n not in shown])
    failed_size, said = _size_verdict(repo, database, sized, measures, checked, run, changed is not None)
    detail = list(dict.fromkeys(found))[:FIRST_LINES] + failed_size
    tail = [f"{len(checked)} files" + (f"; {said}" if said else "")]
    if unchanged:
        tail.append(f"{unchanged} diagnostics on lines the range does not change not judged: this clang-tidy is newer "
                    "than CI's, so run CI's pinned version to see them")
    if detail:
        return Result("clang-tidy", "fail", detail + notes + tail)
    return Result("clang-tidy", "pass", notes + tail)


def _size_verdict(repo: str, database: Dict[str, str], sized: List[str], measures: List[str], checked: List[str],
                  run: Runner, newer: bool) -> Tuple[List[str], str]:
    """(failures, summary) for the size and complexity lines: the project's ratchet judges them as one CI shard on the
    sources checked here, paths cut to the checkout's (or the borrowed database's) root; without a ratchet, or with a
    clang-tidy newer than CI's, they are only counted."""
    if not precheck_tidy.has_ratchet(repo):
        return [], f"size checks not judged here ({len(sized)} lines): CI's baseline ratchet does that"
    if newer:
        return [], (f"size checks not judged here ({len(sized)} lines): this clang-tidy is newer than CI's, whose "
                    "ratchet judges them")
    trees = {Path(database[p]).parent.as_posix() for p in checked} - {"."}
    roots = [Path(repo).resolve().as_posix()] + sorted(trees)
    return precheck_tidy.judge(repo, precheck_tidy.rows(sized, roots), precheck_tidy.rows(measures, roots), checked,
                               run)


def stale_check(repo: str, base: str, head: str, run: Runner) -> Optional[Result]:
    """A warning naming each test line that still holds a literal the range removed; None when none does."""
    stale = stale_pins.find(lambda args: run(["git", "--no-optional-locks", "-C", repo, *args], repo, None), base, head)
    if stale.unread:
        return Result("stale-pins", "note", [NOT_READ])
    return Result("stale-pins", "warn", stale_pins.describe(stale)) if stale.hits else None


def weakened_check(repo: str, base: str, head: str, run: Runner, test_paths: Tuple[str, ...] = ()) -> Optional[Result]:
    """A warning for each test case the range deletes or assertion it loosens, a note when a Tests-pruned trailer
    accepts them; None when there is none."""
    def git(args: List[str]) -> Tuple[int, str]:
        return run(["git", "--no-optional-locks", "-C", repo, *args], repo, None)

    found = weakened_tests.find(git, base, head, test_paths)
    if found is None:
        return Result("weakened-tests", "note", [NOT_READ])
    if not found:
        return None
    reasons = weakened_tests.pruned(git, base, head)
    return Result("weakened-tests", "note" if reasons else "warn", weakened_tests.describe(found, reasons))


def generated_check(repo: str, base: str, head: str, run: Runner, generated: dict) -> List[Result]:
    """One result per generated file the range touches: its check command passes, or the file is stale (a warning,
    a failure when the project sets generated.fail), or cannot be checked here (a warning or a skip)."""
    files = changed_files(run, repo, base, head) if generated.get("files") else []
    return [_generated_result(repo, spec, generated.get("fail", False), run)
            for spec in generated_files.touched(files, generated.get("files", []))]


def _generated_result(repo: str, spec: dict, strict: bool, run: Runner) -> Result:
    name = f"generated-{spec['name']}"
    missing = [p for p in spec.get("requires", ()) if not (Path(repo) / p).exists()]
    if missing:
        return Result(name, "skipped", [f"needs {missing[0]}: build it, then rerun"])
    argv = [sys.executable if word == "python3" else word for word in spec["check"]]
    code, out = run(argv, repo, None)
    if code == 0:
        return Result(name, "pass", [])
    fix = [f"regenerate with: {spec['fix']}"] if "fix" in spec else []
    if code in (124, 127):
        return Result(name, "warn", [f"cannot run {spec['check'][0]}: {(_first_lines(out) or ['no output'])[0]}"])
    return Result(name, "fail" if strict else "warn",
                  [f"{spec['name']} is stale against its generator"] + fix + _first_lines(out))


def check(repo: str, spec: str, run: Runner = run_process, env: Optional[dict] = None, tidy: bool = True,
          compile_db: str = "", soft: bool = False, test_paths: Tuple[str, ...] = (),
          generated: Optional[dict] = None, checks: Optional[List[dict]] = None,
          ui_sources: Optional[List[dict]] = None, ui_flows: Optional[List[dict]] = None, screens: Optional[List[dict]] = None, caps: Optional[dict] = None,
          trunk: str = "", host: str = github_host.DEFAULT_HOST, lanes: Optional[Path] = None,
          project: str = "") -> List[Result]:
    """Each cheap check of the range; `trunk` is the ref of the project's dispatch trunk (see trunk_ref), which the ADR
    check reads as `--trunk` and the prose result reads to tell the branch's own commits and lines from landed ones;
    `host` is the project's github_host, the server its pull request text is read from; `lanes` the project's
    lanes.json, whose `hosts.steps.tidy` may put clang-tidy on a hosts.json host."""
    env = dict(os.environ) if env is None else env
    base, head, notes = resolve_range(run, repo, spec)
    workflow = _read(repo, WORKFLOW)
    results = [Result("range", "note", [n]) for n in notes]
    if workflow:
        commands, lost = ci_commands(workflow, base, head, lambda script: (Path(repo) / "scripts" / script).is_file(),
                                     changed_files(run, repo, base, head), trunk)
        results += lost
        for name, argv in commands:
            code, out = run(argv, repo, None)
            results.append(script_result(name, code, out))
    else:
        results += _without_workflow(repo, base, head, run, checks)
    pins = stale_check(repo, base, head, run)
    if pins:
        results.append(pins)
    weakened = weakened_check(repo, base, head, run, test_paths)
    if weakened:
        results.append(weakened)
    sized = caps_check(repo, base, head, run, caps)
    if sized:
        results.append(sized)
    prose = precheck_checks.prose_check_result(repo, base, head, run, Result, trunk, host)
    if prose:
        results.append(prose)
    results += precheck_checks.fix_cause_results(repo, base, head, run, Result, (caps or {}).get("off", ()),
                                                 changed_lines(run, repo, base, head),
                                                 changed_files(run, repo, base, head), (caps or {}).get("false_docs"))
    results += precheck_checks.ui_copy_check(repo, base, head, ui_sources, Result, ui_flows)
    if screens:
        results += ui_screens.check(repo, head, screens, changed_files(run, repo, base, head), Result)
    results += generated_check(repo, base, head, run, generated or {})
    types = precheck_types.check(repo, base, head, run, Result)
    if types:
        results.append(types)
    if tidy and _read(repo, TIDY_SCRIPT):
        results.append(tidy_check(repo, base, head, run, env, compile_db, soft, lanes, project))
    if tidy:
        syntax = precheck_syntax.check(repo, changed_files(run, repo, base, head), _databases(repo, compile_db), run,
                                       env, Result)
        if syntax:
            results.append(syntax)
    return results


def trunk_ref(run: Runner, repo: str, trunk: str) -> str:
    """origin/<trunk> for the project's dispatch trunk branch when it is not main (CI reads the ADR trunk only for a dev
    base) and origin has it; empty otherwise."""
    if not trunk or trunk == "main":
        return ""
    ref = f"origin/{trunk}"
    code, _ = run(["git", "--no-optional-locks", "-C", repo, "rev-parse", "--verify", "--quiet", f"refs/remotes/{ref}"], repo, None)
    return ref if code == 0 else ""


def _databases(repo: str, compile_db: str) -> List[Path]:
    """The project's compile_db file when it names one, else each compile database under the repo's build folders."""
    if compile_db:
        path = Path(compile_db).expanduser()
        return [path if path.is_absolute() else Path(repo) / path]
    return [Path(repo) / tree / DATABASE for tree in _trees(repo)]


def caps_check(repo: str, base: str, head: str, run: Runner, opts: Optional[dict] = None) -> Optional[Result]:
    """A failure (a warning when the project sets caps to warn) for each file, doc page or function the range adds or
    grows past a size cap; a note when the range cannot be read."""
    def show(rev: str, path: str) -> Optional[str]:
        code, out = run(["git", "--no-optional-locks", "-C", repo, "show", f"{rev}:{path}"], repo, None)
        return out if code == 0 else None

    try:
        files = changed_files(run, repo, base, head)
    except PrecheckError:
        return Result("size-caps", "note", [NOT_READ])
    return precheck_caps.check(repo, files, base, head, show, opts, Result)


def _without_workflow(repo: str, base: str, head: str, run: Runner, checks: Optional[List[dict]]) -> List[Result]:
    """The project's precheck.checks, and unslop on the range, in place of ci.yml's lines; a warning when there are no checks."""
    if checks:
        found = precheck_checks.run_checks(repo, checks, run, Result, changed_files(run, repo, base, head))
    else:
        found = [Result("checks", "warn", [f"no {WORKFLOW} and no precheck.checks in the project's lanes.json: only "
                                           "the checks that need neither ran; add checks, a list of {name, argv}"])]
    tells = precheck_checks.unslop_check(repo, base, head, Result)
    return found + ([tells] if tells else [])


def failed(results: List[Result]) -> bool:
    return any(r.status in ("fail", "error") for r in results)


def describe(results: List[Result]) -> List[str]:
    out = []
    for r in results:
        if r.status == "note":
            out.append(f"{r.name}: {r.detail[0]}")
            out += [f"  {line}" for line in r.detail[1:]]
            continue
        if r.status == "skipped":
            out.append(f"{r.name}: skipped ({r.detail[0]})")
            continue
        out.append(f"{r.name}: {r.status}")
        out += [f"  {line}" for line in r.detail]
    return out


def as_json(results: List[Result]) -> dict:
    return {"ok": not failed(results),
            "checks": [{"name": r.name, "status": r.status, "detail": r.detail} for r in results]}
