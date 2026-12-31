"""The checks before a land: precheck against the trunk, then a merge of it rebuilt and its conflicted files' cases run; never a push."""

import contextlib
import fnmatch
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path, PurePosixPath
from typing import Dict, List, NamedTuple, Optional, Tuple

from agent_tools import affected, build_lock, lane_config, lane_status, mutants, open_claims, precheck, trunk, turn
from agent_tools.precheck import PrecheckError, Result
from tasks import github_host

PLACE = re.compile(r"\{(\w+)\}")
KNOWN = ("main", "tree", "tmp", "target", "ctest")
TARGET_DIR = re.compile(r"CMakeFiles/([^/\\]+)\.dir[/\\]")
SKIP = ("*.md", "docs/*")
TIMEOUT = 3600
TAIL = 12


class Config(NamedTuple):
    build: List[str]
    target_args: List[str]
    test: List[str]
    env: Dict[str, str]
    timeout: int
    skip: Tuple[str, ...]
    fail_patterns: Tuple[re.Pattern, ...] = ()
    slot: Optional[str] = None


def config(section) -> Optional[Config]:
    """lanes.json's preland section, checked; None when the project has none."""
    if section is None:
        return None
    if not isinstance(section, dict) or not _argv(section.get("build")):
        raise PrecheckError("lanes.json preland.build is a non-empty list of strings: the build command")
    for key in ("target_args", "test"):
        if key in section and not _argv(section[key]):
            raise PrecheckError(f"lanes.json preland.{key} is a non-empty list of strings")
    env = section.get("env", {})
    if not isinstance(env, dict) or not all(isinstance(v, str) for v in env.values()):
        raise PrecheckError("lanes.json preland.env is an object of strings")
    skip = section.get("skip", list(SKIP))
    if not isinstance(skip, list) or not all(isinstance(g, str) for g in skip):
        raise PrecheckError("lanes.json preland.skip is a list of globs")
    timeout = section.get("timeout_s", TIMEOUT)
    if isinstance(timeout, bool) or not isinstance(timeout, int) or timeout < 1:
        raise PrecheckError("lanes.json preland.timeout_s is a whole number of seconds")
    fails = section.get("fail_patterns", [])
    if not isinstance(fails, list) or not all(isinstance(f, str) and f for f in fails):
        raise PrecheckError("lanes.json preland.fail_patterns is a list of regexes")
    try:
        patterns = tuple(re.compile(f, re.M) for f in fails)
    except re.error as exc:
        raise PrecheckError(f"lanes.json preland.fail_patterns has a bad regex: {exc}") from None
    words = [w for k in ("build", "target_args", "test") for w in section.get(k, [])] + list(env.values())
    unknown = [p for w in words for p in PLACE.findall(w) if p not in KNOWN]
    if unknown:
        raise PrecheckError(f"lanes.json preland names {{{unknown[0]}}}; the placeholders are "
                            f"{', '.join('{' + k + '}' for k in KNOWN)}")
    slot = section.get("slot")
    if slot is not None and not (isinstance(slot, str) and slot):
        raise PrecheckError("lanes.json preland.slot is the name of the build slot the rebuild takes")
    return Config(list(section["build"]), list(section.get("target_args", [])), list(section.get("test", [])),
                  dict(env), timeout, tuple(skip), patterns, slot)


def _argv(value) -> bool:
    return isinstance(value, list) and bool(value) and all(isinstance(w, str) and w for w in value)


def read_config(profile: Optional[Path]) -> Optional[Config]:
    path = None if profile is None else profile / "lanes.json"
    if path is None or not path.is_file():
        return None
    try:
        return config(json.loads(path.read_text(encoding="utf-8")).get("preland"))
    except (OSError, ValueError) as exc:
        raise PrecheckError(f"cannot read lanes.json: {exc}") from None


def find_merge(run, repo: str, base: str, head: str) -> Optional[Tuple[str, str, str]]:
    """(merge, first parent, second parent) of the newest first-parent merge in base..head whose merged side the
    base holds: the branch's last merge of the trunk."""
    listed = precheck._git(run, repo, ["rev-list", "--first-parent", "--merges", f"{base}..{head}"])
    for merge in listed.split():
        parents = precheck._git(run, repo, ["rev-list", "--parents", "-n", "1", merge]).split()
        if len(parents) >= 3 and precheck._try(run, repo, ["merge-base", "--is-ancestor", parents[2], base]) \
                is not None:
            return merge, parents[1], parents[2]
    return None


def conflicted(run, repo: str, ours: str, theirs: str) -> List[str]:
    """The files git's own merge of the two parents leaves conflicted, recomputed with merge-tree (no ref, no index)."""
    code, out = run(["git", "--no-optional-locks", "-C", repo, "merge-tree", "--write-tree", "--name-only",
                     "--no-messages", ours, theirs], repo, None)
    if code not in (0, 1):
        raise PrecheckError(f"git merge-tree failed: {out.strip()[:200]} (git 2.38 or newer has --write-tree)")
    return list(dict.fromkeys(line for line in out.splitlines()[1:] if line.strip()))


def needs_build(files: List[str], skip: Tuple[str, ...]) -> List[str]:
    return [f for f in files if not any(fnmatch.fnmatch(f, g) or fnmatch.fnmatch(PurePosixPath(f).name, g)
                                        for g in skip)]


def cases(repo: str, head: str, files: List[str]) -> Tuple[List[str], List[str]]:
    """(ctest names, pytest ids) the files name at head, read as affected reads a range's files."""
    reg = affected.registry(repo, head)
    texts = affected._texts(repo, head, files)
    maps = [affected.map_file(f, "M", texts.get(f, ""), reg) for f in files]
    ctest = list(dict.fromkeys(c.name for m in maps for c in m.cites if not c.pytest))
    return ctest, list(dict.fromkeys(c.name for m in maps for c in m.cites if c.pytest))


def database_targets(repo: str, db_path: str) -> Dict[str, str]:
    """Each source's repo-relative path in a compile database, with the CMake target its object file names."""
    path = Path(db_path).expanduser()
    path = path if path.is_absolute() else Path(repo) / path
    try:
        entries = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    found: Dict[str, str] = {}
    for entry in entries if isinstance(entries, list) else []:
        output = str(entry.get("output") or _flag(str(entry.get("command", "")), "-o"))
        target = TARGET_DIR.search(output)
        name = str(entry.get("file", "")).replace("\\", "/")
        parts = name.split("/")
        rel = next(("/".join(parts[i:]) for i in range(1, len(parts)) if (Path(repo) / "/".join(parts[i:])).is_file()),
                   name if (Path(repo) / name).is_file() else "")
        if target and rel:
            found[rel] = target.group(1)
    return found


def _flag(command: str, flag: str) -> str:
    words = command.split()
    return words[words.index(flag) + 1] if flag in words and words.index(flag) + 1 < len(words) else ""


def targets(repo: str, files: List[str], db: Dict[str, str]) -> Tuple[List[str], List[str]]:
    """(targets, files no target builds): a source's own, a header's through the sources including it."""
    found, lost = [], []
    texts = precheck._texts(repo, {s: "" for s in db}, ()) if any(f.endswith(precheck.HEADER_EXT) for f in files) \
        else {}
    for path in files:
        if path in db:
            found.append(db[path])
        elif path.endswith(precheck.HEADER_EXT):
            texts.setdefault(path, precheck._read(repo, path))
            got = [db[s] for s in precheck._includers(path, texts) if s in db]
            if got:
                found.extend(got)
            else:
                lost.append(path)
        else:
            lost.append(path)
    return list(dict.fromkeys(found)), lost


def expand(argv: List[str], where: Dict[str, str]) -> List[str]:
    return [PLACE.sub(lambda m: where.get(m.group(1), m.group(0)), w) for w in argv]


def run_step(argv: List[str], cwd: str, env: Dict[str, str], timeout: int) -> Tuple[int, str]:
    full = {**os.environ, **env}
    try:
        done = subprocess.run(mutants.with_git_bash(argv), cwd=cwd, env=full, stdin=subprocess.DEVNULL,
                              capture_output=True, timeout=timeout, check=False)
    except FileNotFoundError:
        return 127, f"{argv[0]}: not found"
    except mutants.PlanError as exc:
        return 127, str(exc)
    except subprocess.TimeoutExpired:
        return 124, f"{' '.join(argv[:3])}: no answer in {timeout} s"
    return done.returncode, (done.stdout + done.stderr).decode("utf-8", "replace")


def judge(code: int, out: str, cfg: Config) -> Tuple[int, List[str]]:
    """The step's exit, made 1 when it is 0 but a fail pattern matches the output (a command that hides a failure
    behind a pipe), and the lines saying why."""
    if code != 0:
        return code, [f"exit {code}"] + _tail(out)
    hit = next((m for p in cfg.fail_patterns for m in [p.search(out)] if m), None)
    if hit is None:
        return 0, []
    line = out[out.rfind("\n", 0, hit.start()) + 1:].splitlines()[0].strip()[:precheck.LINE_CHARS]
    return 1, [f"exit 0, but the output matches a fail pattern: {line}"] + _tail(out)


def _tail(out: str) -> List[str]:
    lines = [ln.rstrip()[:precheck.LINE_CHARS] for ln in out.splitlines() if ln.strip()]
    return lines[-TAIL:]


def _slot(build, argv: List[str]):
    """The machine-wide build slot around the rebuild, a no-op when the project has none."""
    return contextlib.nullcontext() if build is None else build.held(False, " ".join(argv)[:100], build_lock.say_stderr)


def merge_check(repo: str, base: str, head: str, cfg: Optional[Config], compile_db: str, run=precheck.run_process,
                step=run_step, build=None) -> List[Result]:
    """The branch's last merge of the base: its conflicted files' targets built and their named cases run."""
    found = find_merge(run, repo, base, head)
    if found is None:
        return [Result("merge", "skipped", [f"no merge of {base[:12]} in the range: nothing to rebuild"])]
    merge, ours, theirs = found
    files = conflicted(run, repo, ours, theirs)
    say = f"merge {merge[:12]} of {theirs[:12]}"
    if not files:
        return [Result("merge", "skipped", [f"{say} had no conflicted file: nothing to rebuild"])]
    built = needs_build(files, cfg.skip if cfg else SKIP)
    head_line = Result("merge", "note", [f"{say}: {len(files)} conflicted ({', '.join(files[:8])}"
                                         f"{', ...' if len(files) > 8 else ''})"])
    if not built:
        return [head_line, Result("build", "skipped", ["every conflicted file is one preland.skip names"])]
    if cfg is None:
        return [head_line, Result("build", "fail", ["no preland section in the project's lanes.json: add build "
                                                    "(and target_args, test) so a merge's conflicts are rebuilt"])]
    return [head_line] + _build_and_test(repo, head, built, cfg, compile_db, step, build)


def _build_and_test(repo, head, files, cfg: Config, compile_db: str, step, build=None) -> List[Result]:
    main = precheck._main_worktree(precheck.run_process, repo) or repo
    where = {"main": main, "tree": Path(repo).name, "tmp": tempfile.gettempdir()}
    env = {k: v for k, v in zip(cfg.env, expand(list(cfg.env.values()), where))}
    notes, argv = [], expand(cfg.build, where)
    if cfg.target_args:
        db = database_targets(repo, compile_db) if compile_db else {}
        names, lost = targets(repo, files, db)
        if names and not lost:
            for name in names:
                argv += expand(cfg.target_args, where | {"target": name})
            notes.append(f"targets {', '.join(names)}")
        else:
            notes.append(f"whole build: no compile database target for {', '.join(lost[:4]) or 'any file'}")
    with _slot(build, argv):
        code, why = judge(*step(argv, repo, env if build is None else build.child_env(env), cfg.timeout), cfg)
    results = [Result("build", "pass" if code == 0 else "fail", notes + why)]
    ctest, pytest = cases(repo, head, files)
    regex = affected.ctest_regex(ctest)
    extra = [f"pytest ids not run here: {' '.join(pytest[:6])}"] if pytest else []
    if code != 0:
        return results + [Result("affected", "skipped", ["the build failed"])]
    if not regex or not cfg.test:
        why = "no ctest case named by a conflicted file" if not regex else "no preland.test command"
        return results + [Result("affected", "skipped", [why] + extra)]
    code, why = judge(*step(expand(cfg.test, where | {"ctest": regex}), repo, env, cfg.timeout), cfg)
    detail = [f"ctest -R '{regex}'"] + extra + why
    return results + [Result("affected", "pass" if code == 0 else "fail", detail)]


def check(repo: str, base_ref: str, cfg: Optional[Config], compile_db: str = "", run=precheck.run_process,
          step=run_step, extra=None, test_paths: Tuple[str, ...] = (), generated: Optional[dict] = None,
          checks: Optional[List[dict]] = None, build=None, ui_sources: Optional[List[dict]] = None,
          ui_flows: Optional[List[dict]] = None, host: str = github_host.DEFAULT_HOST) -> List[Result]:
    """Precheck of base..HEAD, then, when it passes, the merge's rebuild; never pushes, polls or merges."""
    results = precheck.check(repo, f"{base_ref}..HEAD", run, compile_db=compile_db, test_paths=test_paths,
                              generated=generated, checks=checks, ui_sources=ui_sources, ui_flows=ui_flows, host=host)
    results += extra(repo, f"{base_ref}..HEAD") if extra else []
    if precheck.failed(results):
        return results + [Result("merge", "skipped", ["the precheck failed: fix it first"])]
    base, head, _ = precheck.resolve_range(run, repo, f"{base_ref}..HEAD")
    return results + merge_check(repo, base, head, cfg, compile_db, run, step, build)


def command(args, proj) -> int:
    """Exit 0 when every check passes, 1 when one fails, 2 (raised) when the repository or config cannot be read."""
    repo = args.repo or precheck.checkout_here(proj.root, proj.github or "")
    section = lane_config.precheck(proj)
    compile_db = args.compile_db or section.get("compile_db", "")
    cfg = read_config(proj.profile)
    shown = Path(repo).resolve().as_posix()
    base, notes = (args.base, []) if args.base else trunk.base(precheck.run_process, repo)
    with lane_status.marked(repo, "pre-land", f"{base}..HEAD"):
        results = [Result("trunk", "note", [n]) for n in notes]
        results += check(repo, base, cfg, compile_db, test_paths=tuple(section.get("test_paths", ())),
                         generated=section.get("generated"), checks=section.get("checks"), ui_sources=lane_config.ui_sources(proj),
                         ui_flows=lane_config.ui_flows(proj), host=proj.github_host,
                         build=turn.project_build_lock(proj, repo, slot=cfg.slot if cfg else None),
                         extra=lambda r, spec: open_claims.precheck_results(r, spec, proj.github or r, host=proj.github_host))
    status = 1 if precheck.failed(results) else 0
    if args.json:
        print(json.dumps({"repo": shown} | precheck.as_json(results), indent=1))
    else:
        print("\n".join([f"repo: {shown}"] + precheck.describe(results)))
    return status


def main(args, project) -> int:
    """The command, the project found by `project(name)`; 2 with the reason when it or the checkout cannot be read."""
    try:
        return command(args, project(args.project))
    except (PrecheckError, turn.TurnError, lane_config.LaneConfigError, OSError) as exc:
        print(f"cannot pre-land: {exc}", file=sys.stderr)
        return 2
