"""The passes a later run reuses, keyed by what was checked: precheck's pass of a clean HEAD and base for any push of it, and a batch verify's pass for each member's own verify."""

import hashlib
import json
import os
import tempfile
import time
from pathlib import Path
from typing import Callable, List, Optional, Tuple

from . import precheck, precheck_hook

FOLDER = "precheck-verdicts"
WINDOW = 900
KEEP = 86400
UNCHECKED = ("not checked", "not prechecked", "cannot read the pushed ref line")
OID = "# branch.oid "
Clock = Callable[[], float]
PrePush = Callable[[List[str]], Tuple[int, List[str]]]


def _git(run: precheck.Runner, repo: str, args: List[str]) -> str:
    code, out = run(["git", "--no-optional-locks", "-C", repo, *args], repo, None)
    if code != 0:
        raise precheck.PrecheckError(f"git {args[0]} failed in {repo}")
    return out.strip()


def scope(project: str, section: dict, compile_db: str, tool_root: str, check_set: Optional[dict] = None) -> dict:
    """What does the checking: the project, a sha256 of its precheck section and compile database, the check set the
    run decided (its parity mode and quick push, cli_precheck.plan), the tool's root."""
    config = json.dumps({"precheck": section, "compile_db": compile_db}, sort_keys=True, default=str)
    return {"project": project, "config": hashlib.sha256(config.encode("utf-8")).hexdigest(),
            **({"set": json.loads(json.dumps(check_set, default=str))} if check_set else {}),
            "tool": os.path.normcase(str(Path(tool_root).resolve()))}


def serving(checker: Optional[dict]) -> List[Optional[dict]]:
    """The checkers whose pass serves a run under `checker`: itself, then, when its parity mode decided warn, the same
    checker under block. A run that blocks makes the same steps and fails on more, and an offline pre-push run of an
    auto mode past its warn days cannot read CI and always warns where a standalone precheck may block; a pass under
    warn never serves a run that blocks."""
    found = (checker or {}).get("set") or {}
    if found.get("parity") != "warn":
        return [checker]
    return [checker, {**(checker or {}), "set": {**found, "parity": "block"}}]


def _state(run: precheck.Runner, repo: str) -> Optional[Tuple[str, str, str, str]]:
    """(HEAD, resolved toplevel, git common directory, base) of a checkout whose tree matches HEAD; None otherwise."""
    try:
        lines = _git(run, repo, ["status", "--porcelain=v2", "--branch", "--no-ahead-behind",
                                 "--untracked-files=normal"]).splitlines()
        head = next((line.removeprefix(OID) for line in lines if line.startswith(OID)), "")
        if not precheck.COMMIT_ID.fullmatch(head) or any(not line.startswith("#") for line in lines):
            return None
        where = _git(run, repo, ["rev-parse", "--path-format=absolute", "--show-toplevel", "--git-common-dir"])
        if len(where.splitlines()) != 2:
            return None
        found, common = where.splitlines()
        top = os.path.normcase(str(Path(found).resolve()))
        base, checked, _ = precheck.resolve_range(run, repo, f"{precheck_hook.DEFAULT_BASE}..{head}")
    except precheck.PrecheckError:
        return None
    return (head, top, common, base) if checked == head else None


def _file(common: str, key: dict) -> Path:
    return Path(common) / FOLDER / hashlib.sha256(json.dumps(key, sort_keys=True).encode("utf-8")).hexdigest()


def _at(found: Tuple[str, str, str, str], checker: Optional[dict]) -> Path:
    """The pass file of a clean checkout's HEAD, toplevel and base under a checker, whatever ref a push names."""
    head, top, common, base = found
    return _file(common, {"refs": [], "head": head, "top": top, "base": base, "checker": checker or {}})


def where(repo: str, lines: List[str], run: precheck.Runner = precheck.run_process,
          checker: Optional[dict] = None) -> Optional[Path]:
    """The pass file of this checkout's HEAD and base under this checker when every pushed ref is HEAD; None unless
    all are checked. The refs are not in the key: a push of HEAD under any name checks the same range."""
    refs = [precheck_hook.parse(line) for line in lines if line.strip()]
    found = _state(run, repo) if refs and all(ref is not None for ref in refs) else None
    if found is None or any(ref[1] != found[0] for ref in refs):
        return None
    return _at(found, checker)


def ranged(repo: str, spec: str, run: precheck.Runner = precheck.run_process,
           checker: Optional[dict] = None) -> Optional[Path]:
    """The pass file a standalone precheck of `spec` stores, the one a push of HEAD reads: None unless the range's head
    is this clean checkout's HEAD and its base is the one a push reads from origin/main."""
    found = _state(run, repo)
    if found is None:
        return None
    try:
        base, head, _ = precheck.resolve_range(run, repo, spec)
    except precheck.PrecheckError:
        return None
    return _at(found, checker) if (head, base) == (found[0], found[3]) else None


def keyed(repo: str, spec: str, run: precheck.Runner = precheck.run_process,
          checker: Optional[dict] = None) -> Optional[Tuple[Path, str, str]]:
    """(the file, HEAD, base) a run of `spec` is keyed by as a pass is, at the range's own base whatever it is; None
    unless the range's head is this checkout's HEAD and the tree matches it (precheck_last keeps a verdict by it)."""
    found = _state(run, repo)
    if found is None:
        return None
    try:
        base, head, _ = precheck.resolve_range(run, repo, spec)
    except precheck.PrecheckError:
        return None
    return (_at((head, found[1], found[2], base), checker), head, base) if head == found[0] else None


def verified(repo: str, checker: dict, head: str, run: precheck.Runner = precheck.run_process) -> Optional[Path]:
    """The batch verify pass file of this checkout at `head` and its base under a verify scope, keyed as a push's pass;
    None when HEAD is another commit or the tree differs from it."""
    found = _state(run, repo)
    if found is None or found[0] != head:
        return None
    return _at(found, checker)


def mutation(repo: str, base: str, head: str, checker: dict, run: precheck.Runner = precheck.run_process) -> Optional[Path]:
    """The mutation gate's pass file of `head`'s tree and its merge base with `base` under a checker, kept a day so a
    later push of the same tree skips the run; None when either cannot be read."""
    try:
        found = _git(run, repo, ["rev-parse", f"{head}^{{tree}}", "--path-format=absolute", "--git-common-dir"]).splitlines()
        merge = _git(run, repo, ["merge-base", base, head])
    except precheck.PrecheckError:
        return None
    if len(found) != 2 or not precheck.COMMIT_ID.fullmatch(found[0]) or not precheck.COMMIT_ID.fullmatch(merge):
        return None
    return _file(found[1], {"mutate": checker, "tree": found[0], "base": merge})


def judged_line(repo: str, base: str, head: str, checker: dict,
                run: precheck.Runner = precheck.run_process) -> Optional[Tuple[Path, str]]:
    """(the file naming the last head the mutation gate really judged at `head`'s merge base with `base` under a
    checker, `head`'s commit); None when either cannot be read. A pass keeps {"head": sha} under its first line."""
    try:
        found = _git(run, repo, ["rev-parse", f"{head}^{{commit}}", "--path-format=absolute", "--git-common-dir"]).splitlines()
        merge = _git(run, repo, ["merge-base", base, head])
    except precheck.PrecheckError:
        return None
    if len(found) != 2 or not precheck.COMMIT_ID.fullmatch(found[0]) or not precheck.COMMIT_ID.fullmatch(merge):
        return None
    return _file(found[1], {"mutate": checker, "judged": "last", "base": merge}), found[0]


def judged_head(path: Path, now: float) -> str:
    """The head a kept judged line names when its pass is under a day old; empty otherwise."""
    head = detail(path).get("head") if fresh(path, now, KEEP) else None
    return head if isinstance(head, str) and precheck.COMMIT_ID.fullmatch(head) else ""


def verify_scope(project: str, queue: str, mode: str, extra: List[str], config: dict, tool_root: str) -> dict:
    """What a batch verify ran: the project, the turn queue, its mode and arguments, a sha256 of the queue's commands
    and environment, and the tool's root."""
    text = json.dumps(config, sort_keys=True, default=str)
    return {"project": project, "verify": queue, "mode": mode, "extra": list(extra),
            "config": hashlib.sha256(text.encode("utf-8")).hexdigest(),
            "tool": os.path.normcase(str(Path(tool_root).resolve()))}


def keep(path: Path, now: float, detail: Optional[dict] = None) -> None:
    """Stores a pass at the path, `detail` as one JSON line under it, and prunes its folder of passes older than a day."""
    _keep(path, now, detail)
    _prune(path.parent, now)


def drop(path: Optional[Path]) -> None:
    if path is not None:
        _drop(path)


def _lines(path: Path) -> List[str]:
    try:
        return path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return []


def stamp(path: Path) -> Optional[float]:
    word, _, when = ((_lines(path) or [""])[0]).strip().partition(" ")
    try:
        return float(when) if word == "pass" else None
    except ValueError:
        return None


def detail(path: Path) -> dict:
    """The JSON line a batch pass keeps under its first line; empty when there is none or it does not parse."""
    found = _lines(path)[1:2]
    try:
        value = json.loads(found[0]) if found else {}
    except ValueError:
        return {}
    return value if isinstance(value, dict) else {}


def fresh(path: Path, now: float, window: int = WINDOW) -> bool:
    when = stamp(path)
    return when is not None and 0 <= now - when <= window


def reuse(repo: str, lines: List[str], run: precheck.Runner = precheck.run_process, clock: Clock = time.time,
          scope: Optional[dict] = None, window: int = WINDOW, since: float = 0) -> bool:
    """Whether a pass of every pushed ref under `scope`, or under a stricter one that serves it, is in the window (KEEP
    reads any pass still kept) and stamped at or after `since`."""
    paths = (where(repo, lines, run, checker) for checker in serving(scope))
    return any(path is not None and fresh(path, clock(), window) and (stamp(path) or 0) >= since for path in paths)


def guarded(repo: str, lines: List[str], pre_push: PrePush, run: precheck.Runner = precheck.run_process,
            clock: Clock = time.time, scope: Optional[dict] = None) -> Tuple[int, List[str]]:
    """pre_push's (status, output), storing a pass only when it passed every pushed ref with HEAD and base unchanged."""
    before = where(repo, lines, run, scope)
    status, output = pre_push(lines)
    settle(before, where(repo, lines, run, scope), status, output, clock)
    return status, output


def settle(before: Optional[Path], after: Optional[Path], status: int, output: List[str], clock: Clock = time.time) -> None:
    """Stores the pass at `after` when the run exited 0, said nothing was left unchecked and its key read the same
    before and after; otherwise removes both keys' passes. Either way prunes their folder."""
    whole = not any(word in line for line in output for word in UNCHECKED)
    if status == 0 and whole and before is not None and before == after:
        _keep(after, clock())
    else:
        for path in {before, after} - {None}:
            _drop(path)
    for path in {before, after} - {None}:
        _prune(path.parent, clock())


def _keep(path: Path, now: float, detail: Optional[dict] = None) -> None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        handle, temp = tempfile.mkstemp(dir=path.parent, prefix=".tmp.")
        with os.fdopen(handle, "w", encoding="utf-8") as out:
            out.write(f"pass {int(now)}\n" + (json.dumps(detail, sort_keys=True) + "\n" if detail else ""))
        os.replace(temp, path)
    except OSError:
        _drop(path)


def _drop(path: Path) -> None:
    try:
        path.unlink(missing_ok=True)
    except OSError:
        pass


def _prune(folder: Path, now: float) -> None:
    try:
        names = list(folder.iterdir())
    except OSError:
        return
    for path in names:
        if path.name.startswith("."):
            try:
                stale = not 0 <= now - path.stat().st_mtime <= KEEP
            except OSError:
                continue
        else:
            stale = not fresh(path, now, KEEP)
        if stale:
            _drop(path)
