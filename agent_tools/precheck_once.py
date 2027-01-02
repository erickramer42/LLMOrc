"""A quick push's slot-taking checks run once per head, their verdicts kept a day by check, base and settings (ADR-0192)."""

import hashlib
import json
import time
from pathlib import Path
from typing import Callable, List, Optional, Tuple

from agent_tools import affected, mutate_skip, precheck, precheck_hook, precheck_pass
from agent_tools.precheck import Result

NAME = "run-once"
OWN_TESTS = ("a pytest file", "a conftest", "its TEST macros")
Clock = Callable[[], float]
Fresh = Callable[[], List[Result]]
Narrow = Callable[[str], List[Result]]


def _key(name: str, base: str, config: object) -> dict:
    text = json.dumps(config, sort_keys=True, default=str)
    return {"once": name, "base": base, "config": hashlib.sha256(text.encode("utf-8")).hexdigest(),
            "tool": precheck_hook.own_root()}


def files(run: precheck.Runner, repo: str, name: str, base: str, head: str,
          config: object) -> Optional[Tuple[Path, Path]]:
    """(the verdict file of `head`, the file of the last head judged) of the check at `base` under `config`; None when the
    git common directory cannot be read."""
    code, out = run(["git", "--no-optional-locks", "-C", repo, "rev-parse", "--path-format=absolute", "--git-common-dir"],
                    repo, None)
    common = out.strip().splitlines()[0] if code == 0 and out.strip() else ""
    if not common:
        return None
    key = _key(name, base, config)
    return precheck_pass._file(common, {**key, "head": head}), precheck_pass._file(common, {**key, "judged": "last"})


def _read(path: Path, now: float) -> Optional[Tuple[str, List[Result]]]:
    """(the head, its results) a verdict under a day old keeps; None when there is none or it does not read."""
    if not precheck_pass.fresh(path, now, precheck_pass.KEEP):
        return None
    found = precheck_pass.detail(path)
    head, rows = found.get("head"), found.get("results")
    if not isinstance(head, str) or not precheck.COMMIT_ID.fullmatch(head) or not isinstance(rows, list):
        return None
    try:
        return head, [Result(str(n), str(s), [str(line) for line in d]) for n, s, d in rows]
    except (TypeError, ValueError):
        return None


def _keep(paths: Tuple[Path, Path], head: str, results: List[Result], now: float) -> None:
    """Keeps the verdict of `head` and names it the last judged, unless a result failed: then the head's is dropped and
    the last judged head stays the one before."""
    if precheck.failed(results):
        precheck_pass.drop(paths[0])
        return
    detail = {"head": head, "results": [[r.name, r.status, list(r.detail)] for r in results]}
    for path in paths:
        precheck_pass.keep(path, now, detail)


def _ancestor(run: precheck.Runner, repo: str, old: str, head: str) -> bool:
    code, _ = run(["git", "--no-optional-locks", "-C", repo, "merge-base", "--is-ancestor", old, head], repo, None)
    return code == 0


def tests_only(repo: str, old: str, head: str) -> bool:
    """Whether every file the commits from `old` to `head` change is a test file that names its own suite (a pytest file,
    a conftest, a C or C++ file with TEST macros) and none is deleted; false when the change cannot be read."""
    try:
        found = affected.find(repo, f"{old}..{head}")
    except affected.AffectedError:
        return False
    return bool(found.files) and all(f.status != "D" and any(w in OWN_TESTS for w in f.how) for f in found.files)


def once(repo: str, name: str, base: str, head: str, config: object, fresh: Fresh,
         run: precheck.Runner = precheck.run_process, now: Clock = time.time, reuse: Optional[dict] = None,
         narrow: Optional[Narrow] = None) -> List[Result]:
    """The check's results at `head`: its kept verdict at this head and base when there is one; else, with `reuse` (the
    parity.mutate_reuse setting), the last judged head's when the commits since change no code (mutate_skip.code_change);
    else, with `narrow`, narrow(that head) when the commits since change only test files; else fresh(). Each run's
    results are kept as this head's verdict unless one failed."""
    paths = files(run, repo, name, base, head, config)
    if paths is None:
        return fresh()
    kept = _read(paths[0], now())
    if kept is not None and kept[0] == head:
        said = f"{name}: passed at {head[:12]} on base {base[:12]} in the last day; not run again"
        return [Result(NAME, "note", [said])] + kept[1]
    judged = _read(paths[1], now())
    old = judged[0] if judged and judged[0] != head and _ancestor(run, repo, judged[0], head) else ""
    if old and reuse and reuse.get("no_code") and not mutate_skip.code_change(run, repo, old, head, reuse)[0]:
        said = f"{name}: passed at {old[:12]}, and the commits since change only docs or comments; not run again"
        results = [Result(NAME, "note", [said])] + judged[1]
    elif old and narrow and tests_only(repo, old, head):
        said = f"{name}: passed at {old[:12]}, and the commits since change only tests; ran only the suites they name"
        results = [Result(NAME, "note", [said])] + narrow(old)
    else:
        results = fresh()
    _keep(paths, head, [r for r in results if r.name != NAME], now())
    return results
