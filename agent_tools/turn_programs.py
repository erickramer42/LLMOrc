"""The built programs a skipped build's cases still read (turn.queues.<q>.programs), reused or built alone; no model."""

import hashlib
import json
import os
import re
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path

from agent_tools import build_paths, precheck

PLACE = re.compile(r"\{(\w+)\}")
CASE = re.compile(r"^\s*Test\s+#\d+:\s+(\S+)", re.M)
MANIFEST = "files.json"
STORE = "programs"
FIELDS = ("tests", "target", "sources", "files")


class ProgramsError(ValueError):
    """A turn.queues.<q>.programs value that cannot be used; the message names the fix."""


@dataclass(frozen=True)
class Program:
    tests: str
    target: str
    sources: tuple
    files: tuple


@dataclass(frozen=True)
class Config:
    build: tuple
    programs: tuple


def _words(value) -> bool:
    return isinstance(value, list) and bool(value) and all(isinstance(w, str) and w for w in value)


def parse(value, queue: str) -> Config | None:
    """turn.queues.<q>.programs checked: `build`, the argv that builds one target (`{target}` its name), and `list`,
    each entry's `tests` (a regex over case names), `target`, `sources` (the folders or files it is built from) and `files`
    (the paths or globs in the checkout it writes). None when the key is absent."""
    if value is None:
        return None
    key = f"turn.queues.{queue}.programs"
    if not isinstance(value, dict) or not _words(value.get("build")) \
            or not any("{target}" in w for w in value["build"]) \
            or any(p != "target" for w in value["build"] for p in PLACE.findall(w)):
        raise ProgramsError(f"{key} is an object whose build is a non-empty list of strings naming {{target}} and no "
                            f"other placeholder, with a list of programs")
    entries = value.get("list")
    if not isinstance(entries, list) or not entries:
        raise ProgramsError(f"{key}.list is a non-empty list of {{{', '.join(FIELDS)}}} objects")
    found = []
    for i, entry in enumerate(entries):
        at = f"{key}.list[{i}]"
        if not isinstance(entry, dict) or not all(isinstance(entry.get(k), str) and entry[k] for k in FIELDS[:2]) \
                or not all(_words(entry.get(k)) for k in FIELDS[2:]):
            raise ProgramsError(f"{at} holds tests (a case-name regex), target, sources (folders or files) and files "
                                f"(paths in the checkout)")
        try:
            re.compile(entry["tests"])
        except re.error as exc:
            raise ProgramsError(f"{at}.tests is not a regex: {exc}") from None
        found.append(Program(entry["tests"], entry["target"], tuple(entry["sources"]), tuple(entry["files"])))
    return Config(tuple(value["build"]), tuple(found))


def cases(top: str, listing: list, extra: list, run=precheck.run_process) -> list:
    """The case names the queue's `list` command prints for the turn's own `-R` regex."""
    regex = build_paths.named_regex(extra)
    code, out = run(list(listing) + (["-R", regex] if regex else []), top, None)
    return CASE.findall(out or "") if code == 0 else []


def needed(cfg: Config | None, names: list) -> list:
    """The programs whose tests regex names a selected case, in the list's order."""
    if cfg is None:
        return []
    return [p for p in cfg.programs if any(re.search(p.tests, n) for n in names)]


def _git(top: str, *args: str) -> str | None:
    done = subprocess.run(["git", "--no-optional-locks", "-C", top, *args], capture_output=True, check=False)
    return done.stdout.decode("utf-8", "replace").strip() if done.returncode == 0 else None


def key(top: str, program: Program, build: tuple) -> str | None:
    """A hash of the target, its build words and the committed tree or blob of each source; None when one is
    missing or has uncommitted changes, so the program is built and not kept."""
    trees = [_git(top, "rev-parse", f"HEAD:{folder}") for folder in program.sources]
    dirty = _git(top, "status", "--porcelain", "--", *program.sources)
    if any(not t for t in trees) or dirty is None or dirty:
        return None
    text = json.dumps([program.target, list(build), list(program.sources), trees])
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _built(top: Path, program: Program) -> list:
    out = []
    for pattern in program.files:
        out += [p.relative_to(top).as_posix() for p in sorted(top.glob(pattern)) if p.is_file()]
    return list(dict.fromkeys(out))


def _reuse(top: Path, kept: Path) -> list | None:
    try:
        files = json.loads((kept / MANIFEST).read_text(encoding="utf-8"))
        for rel in files:
            dest = top / rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(kept / rel, dest)
    except (OSError, ValueError, TypeError):
        return None
    return files


def _keep(top: Path, files: list, kept: Path) -> bool:
    tmp = kept.with_name(f"{kept.name}.tmp-{os.getpid()}")
    try:
        shutil.rmtree(tmp, ignore_errors=True)
        for rel in files:
            (tmp / rel).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(top / rel, tmp / rel)
        (tmp / MANIFEST).write_text(json.dumps(files), encoding="utf-8")
        os.replace(tmp, kept)
    except OSError:
        shutil.rmtree(tmp, ignore_errors=True)
        return kept.is_dir()
    return True


def provide(cfg: Config, programs: list, top: str, store: Path, build, say) -> tuple[int, list]:
    """Each program in the checkout: copied from `store` when one was kept under its key, else built by
    `build(argv)` (the slot's run of the target's command, its exit returned) and kept. (the first failed build's
    exit or 0, the step lines)."""
    root, steps = Path(top), []
    for program in programs:
        name = key(top, program, cfg.build)
        kept = store / name if name else None
        files = _reuse(root, kept) if kept is not None and (kept / MANIFEST).is_file() else None
        if files is not None:
            steps.append(f"program {program.target} reused: built from the same {', '.join(program.sources)} "
                         f"({name[:12]})")
            say(f"turn: {steps[-1]}, so its target is not built")
            continue
        say(f"turn: the build is skipped but case {program.tests} needs {program.target}: building that target alone")
        rc = build([w.replace("{target}", program.target) for w in cfg.build])
        if rc:
            return rc, steps
        made = _built(root, program)
        if not made:
            steps.append(f"program {program.target} built but no file matches {', '.join(program.files)}: not kept")
        elif kept is not None and _keep(root, made, kept):
            steps.append(f"program {program.target} built and kept ({name[:12]})")
        else:
            steps.append(f"program {program.target} built, not kept: {', '.join(program.sources)} not committed as is")
        say(f"turn: {steps[-1]}")
    return 0, steps
