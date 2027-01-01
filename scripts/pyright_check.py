#!/usr/bin/env python3
"""Pinned pyright on the Python a range changes, against the same files at its base, so only new errors count."""
import argparse
import collections
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time
import tomllib
from pathlib import Path
from typing import Callable, Dict, List, NamedTuple, Optional, Tuple

ROOT = Path(__file__).resolve().parent.parent
PIN = re.compile(r'"pyright==([^"\s]+)"')
INSTALL = "pip install .[dev]"
CONFIG = "pyrightconfig.json"
MARK = "pyright_check"
SHOWN = 12
REFUSE = frozenset({
    "reportAttributeAccessIssue",
    "reportCallIssue",
    "reportIndexIssue",
    "reportMissingImports",
    "reportPossiblyUnbound",
    "reportRedeclaration",
    "reportUndefinedVariable",
})

Git = Callable[[List[str]], bytes]


class Diag(NamedTuple):
    path: str
    line: int
    rule: str
    message: str

    def key(self, path: str = "") -> Tuple[str, str, str]:
        return path or self.path, self.rule, self.message

    def show(self) -> str:
        return f"{self.path}:{self.line}: {self.rule}: {self.message}"


class Verdict(NamedTuple):
    status: str
    lines: List[str]


def pinned(text: str) -> Optional[str]:
    m = PIN.search(text)
    return m.group(1) if m else None


def settings(pyproject: str) -> dict:
    return tomllib.loads(pyproject).get("tool", {}).get("pyright", {})


def checked(path: str, include: List[str]) -> bool:
    """A .py file under one of the config's include entries (every file when it has none)."""
    if not path.endswith(".py"):
        return False
    return not include or any(path == inc or path.startswith(inc.rstrip("/") + "/") for inc in include)


def changed(name_status: str, include: List[str]) -> Dict[str, Optional[str]]:
    """{head path: base path or None for an added file} from `git diff --name-status -z -M`, checked files only."""
    words = name_status.split("\0")
    out: Dict[str, Optional[str]] = {}
    i = 0
    while i < len(words) and words[i]:
        status = words[i]
        if status[0] in "RC":
            old, new = words[i + 1], words[i + 2]
            i += 3
        else:
            old = new = words[i + 1]
            i += 2
        if status[0] in "AMRC" and checked(new, include):
            out[new] = None if status[0] in "AC" else old
    return out


def parse(report: dict, tree: Path) -> List[Diag]:
    """The error diagnostics of pyright's --outputjson report, each path relative to `tree`, each message's first line."""
    root = tree.resolve()
    out = []
    for d in report.get("generalDiagnostics", []):
        if d.get("severity") != "error":
            continue
        try:
            rel = Path(d["file"]).resolve().relative_to(root).as_posix()
        except ValueError:
            rel = Path(d["file"]).as_posix()
        out.append(Diag(rel, d["range"]["start"]["line"] + 1, d.get("rule", "error"),
                        d["message"].splitlines()[0].strip()))
    return out


def _minus(these: List[Diag], those: List[Diag]) -> List[Diag]:
    seen = collections.Counter(d.key() for d in those)
    out = []
    for d in sorted(these, key=lambda d: (d.path, d.line)):
        if seen[d.key()]:
            seen[d.key()] -= 1
        else:
            out.append(d)
    return out


def new_errors(base: List[Diag], head: List[Diag], renamed: Dict[str, Optional[str]]) -> Tuple[List[Diag], List[Diag]]:
    """(the head errors the base does not have, the base errors the head no longer has), matched by file, rule and
    message so moved lines stay old; a renamed file's base errors count under its new name."""
    back = {old: new for new, old in renamed.items() if old}
    before = [d._replace(path=back.get(d.path, d.path)) for d in base]
    return _minus(head, before), _minus(before, head)


def verdict(new: List[Diag], refuse=REFUSE) -> Verdict:
    refused = [d for d in new if d.rule in refuse]
    warned = [d for d in new if d.rule not in refuse]
    lines = [d.show() for d in refused + warned]
    lines = lines[:SHOWN] + ([f"... {len(lines) - SHOWN} more"] if len(lines) > SHOWN else [])
    if refused:
        return Verdict("fail", [f"{len(refused)} new errors under a refusing rule, {len(warned)} under another"] + lines)
    if warned:
        return Verdict("warn", [f"{len(warned)} new errors, none under a refusing rule (REFUSE in "
                                "scripts/pyright_check.py)"] + lines)
    return Verdict("pass", [])


def git_run(repo: Path) -> Git:
    def run(args: List[str]) -> bytes:
        return subprocess.run(["git", "--no-optional-locks", "-C", str(repo), *args], capture_output=True,
                              check=True).stdout
    return run


def extract(git: Git, rev: str, dest: Path) -> None:
    """Every .py file of `rev` under `dest`, read with git archive so no checkout or index changes."""
    data = git(["archive", "--format=tar", rev, "--", ":(glob)**/*.py"])
    with tarfile.open(fileobj=io.BytesIO(data)) as tar:
        tar.extractall(dest, filter="data")


def pyright_exe() -> Optional[str]:
    return os.environ.get("PYRIGHT") or shutil.which("pyright")


def installed_version(exe: str) -> Optional[str]:
    out = subprocess.run([exe, "--version"], capture_output=True, text=True).stdout
    m = re.search(r"(\d+\.\d+\.\d+)", out)
    return m.group(1) if m else None


def run_pyright(exe: str, tree: Path, files: List[str], config: Optional[dict]) -> List[Diag]:
    """Pyright's errors in `files` of `tree`; `config` (the head's [tool.pyright]) is written to the tree's
    pyrightconfig.json first, so an older base reads the same settings. The interpreter running this script is the
    one whose packages pyright resolves imports against."""
    if config is not None:
        (tree / CONFIG).write_text(json.dumps(config), encoding="utf-8")
    present = [f for f in files if (tree / f).is_file()]
    if not present:
        return []
    done = subprocess.run([exe, "--outputjson", "--pythonpath", sys.executable, *present], cwd=tree,
                          capture_output=True, text=True, encoding="utf-8")
    if done.returncode not in (0, 1):
        raise RuntimeError(f"pyright exited {done.returncode}: {(done.stderr or done.stdout).strip()[:400]}")
    return parse(json.loads(done.stdout), tree)


def compare(exe: str, git: Git, base: str, head_tree: Path, files: Dict[str, Optional[str]], config: dict,
            head_config: Optional[dict] = None) -> Tuple[List[Diag], List[Diag]]:
    head = run_pyright(exe, head_tree, sorted(files), head_config)
    olds = sorted({old for old in files.values() if old})
    with tempfile.TemporaryDirectory(prefix="pyright-base-") as tmp:
        extract(git, base, Path(tmp))
        before = run_pyright(exe, Path(tmp), olds, config)
    return new_errors(before, head, files)


def range_files(git: Git, base: str, head: str, include: List[str]) -> Dict[str, Optional[str]]:
    out = git(["diff", "--name-status", "-z", "-M", "--diff-filter=ACMR", base, head]).decode("utf-8", "replace")
    return changed(out, include)


def check(base: str, head: str, require: bool) -> Verdict:
    git = git_run(ROOT)
    here = git(["rev-parse", "HEAD"]).decode().strip()
    if git(["rev-parse", f"{head}^{{commit}}"]).decode().strip() != here:
        return Verdict("error", [f"{head} is not the checkout's HEAD: check it out first"])
    base = git(["merge-base", base, head]).decode().strip()
    pyproject = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    config = settings(pyproject)
    files = range_files(git, base, head, config.get("include", []))
    if not files:
        return Verdict("pass", [])
    exe = pyright_exe()
    if exe is None:
        why = f"pyright is not installed: {INSTALL}"
        return Verdict("fail" if require else "skipped", [why])
    notes = []
    want, have = pinned(pyproject), installed_version(exe)
    if want and have != want:
        if require:
            return Verdict("fail", [f"pyright {have} is installed, pyproject.toml pins {want}: {INSTALL}"])
        notes.append(f"pyright {have} is installed, pyproject.toml pins {want}: both sides read with {have}")
    try:
        new, _ = compare(exe, git, base, ROOT, files, config)
    except (RuntimeError, ValueError, subprocess.CalledProcessError) as exc:
        return Verdict("error", [str(exc)])
    found = verdict(new)
    return Verdict(found.status, found.lines + notes)


def replay(spec: str, out) -> int:
    git = git_run(ROOT)
    exe = pyright_exe()
    if exe is None:
        print(f"pyright is not installed: {INSTALL}", file=sys.stderr)
        return 2
    config = settings((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    shas = git(["rev-list", "--first-parent", "--reverse", spec]).decode().split()
    for sha in shas:
        subject = git(["log", "-1", "--format=%s", sha]).decode().strip()
        files = range_files(git, f"{sha}^", sha, config.get("include", []))
        row = {"sha": sha, "subject": subject, "files": sorted(files), "new": []}
        if files:
            start = time.monotonic()
            with tempfile.TemporaryDirectory(prefix="pyright-head-") as tmp:
                extract(git, sha, Path(tmp))
                new, gone = compare(exe, git, f"{sha}^", Path(tmp), files, config, config)
            row["new"] = [d._asdict() for d in new]
            row["gone"] = [d._asdict() for d in gone]
            row["seconds"] = round(time.monotonic() - start, 1)
        out.write(json.dumps(row) + "\n")
        out.flush()
    return 0


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("check")
    c.add_argument("base")
    c.add_argument("head")
    c.add_argument("--require", action="store_true", help="fail, not skip, when the pinned pyright is missing")
    c.add_argument("--json", action="store_true", help="one JSON line for agent_tools precheck")
    r = sub.add_parser("replay")
    r.add_argument("range")
    r.add_argument("--out", help="write the JSON lines here, not to stdout")
    args = ap.parse_args(argv)
    if args.cmd == "replay":
        if not args.out:
            return replay(args.range, sys.stdout)
        with open(args.out, "w", encoding="utf-8") as out:
            return replay(args.range, out)
    found = check(args.base, args.head, args.require)
    if args.json:
        print(json.dumps({MARK: found.status, "lines": found.lines}))
    else:
        print(f"pyright: {found.status}")
        for line in found.lines:
            print(f"  {line}")
    return 1 if found.status in ("fail", "error") else 0


if __name__ == "__main__":
    sys.exit(main())
