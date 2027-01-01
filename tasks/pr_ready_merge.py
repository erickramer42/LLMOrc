"""A draft's head merged with the current trunk and run through the project's ready_check commands before it is made ready (ADR-0193)."""

import hashlib
import json
import re
import tempfile
import time
from pathlib import Path
from typing import Callable, Dict, List, NamedTuple, Optional, Tuple

from agent_tools import build_lock, preland, turn
from tasks import json_entries, main_precheck, pr_ci, pr_notify
from tasks.board import Board, TaskError, _now
from tasks.projects import Project, ProjectError

BY = "ready-check"
SECTION = "ready_check"
KNOWN = ("main", "tree", "tmp", "trunk", "head")
HOST_KNOWN = ("trunk", "head", "jobs")
SILENT_MINUTES = 20
PASS_REST_MINUTES = 5
MAX_TIMEOUT = (SILENT_MINUTES - PASS_REST_MINUTES) * 60
TIMEOUT = MAX_TIMEOUT
PASS, FAIL, CONFLICT = "pass", "fail", "conflict"
FILES_SHOWN = 12
Fix = Callable[[Board, Project, int, str, str, str], str]


class ReadyCheckError(Exception):
    """The ready_check section does not load, or the build slot it names cannot be read."""


class Step(NamedTuple):
    name: str
    argv: List[str]
    build: bool
    host: str = ""


class HostSetting(NamedTuple):
    """`ready_check.host`: the copy of the merged tree to the ssh slot's host and the check run there first."""
    sync: List[str]
    src_env: str
    check: str


class Config(NamedTuple):
    steps: List[Step]
    env: Dict[str, str]
    timeout: int
    fail_patterns: Tuple[re.Pattern, ...]
    slot: Optional[str]
    digest: str
    host: Optional[HostSetting] = None


def _bad(what: str) -> ReadyCheckError:
    return ReadyCheckError(f"lanes.json {SECTION}.{what}")


def _step(i: int, raw) -> Step:
    if not isinstance(raw, dict) or not isinstance(raw.get("name"), str) or not raw["name"]:
        raise _bad(f"steps[{i}] is an object with a name, a run list and an optional build flag")
    if not preland._argv(raw.get("run")):
        raise _bad(f"steps[{i}].run is a non-empty list of strings: the command")
    build = raw.get("build", False)
    if not isinstance(build, bool):
        raise _bad(f"steps[{i}].build is true or false: whether the step takes the build slot")
    host = raw.get("host", "")
    if not isinstance(host, str) or ("host" in raw and not (build and host.strip())):
        raise _bad(f"steps[{i}].host is the step's command run by bash in the ssh slot's copy of the tree, on a step "
                   f"marked build")
    return Step(raw["name"], list(raw["run"]), build, host)


def _host(section: dict, steps: List[Step]) -> Optional[HostSetting]:
    raw = section.get("host")
    if raw is None:
        if any(s.host for s in steps):
            raise _bad("host is needed by a step's host command: sync, the copy of the merged tree to the host, and "
                       "src_env")
        return None
    if not isinstance(raw, dict) or set(raw) - {"sync", "src_env", "check"}:
        raise _bad("host is an object with sync, src_env and an optional check")
    if not preland._argv(raw.get("sync")):
        raise _bad("host.sync is a non-empty list of strings: the command that copies the merged tree to the host")
    if not (isinstance(raw.get("src_env"), str) and raw["src_env"]):
        raise _bad("host.src_env is the variable the sync reads the host's copy of the tree from")
    check = raw.get("check", "")
    if not isinstance(check, str):
        raise _bad("host.check is a bash command run on the host before the copy; the host is left out when it fails")
    if "sudo" in re.findall(r"[\w-]+", " ".join([check, *(s.host for s in steps)])):
        raise _bad("host runs sudo in its check or a step's host command, which an ssh slot never does")
    return HostSetting(list(raw["sync"]), raw["src_env"], check)


def _patterns(section: dict) -> Tuple[re.Pattern, ...]:
    fails = section.get("fail_patterns", [])
    if not isinstance(fails, list) or not all(isinstance(f, str) and f for f in fails):
        raise _bad("fail_patterns is a list of regexes")
    try:
        return tuple(re.compile(f, re.M) for f in fails)
    except re.error as exc:
        raise _bad(f"fail_patterns has a bad regex: {exc}") from None


def config(section) -> Optional[Config]:
    """lanes.json's ready_check section, checked; None when it is absent or `on` is not true, the default."""
    if section is None:
        return None
    if not isinstance(section, dict) or not isinstance(section.get("on", False), bool):
        raise _bad("on is true or false (the section is an object)")
    if not section.get("on"):
        return None
    raw = section.get("steps")
    if not isinstance(raw, list) or not raw:
        raise _bad("steps is a non-empty list: the commands run on the merged tree")
    steps = [_step(i, s) for i, s in enumerate(raw)]
    if len({s.name for s in steps}) != len(steps):
        raise _bad("steps names each step once")
    env = section.get("env", {})
    if not isinstance(env, dict) or not all(isinstance(v, str) for v in env.values()):
        raise _bad("env is an object of strings")
    timeout = section.get("timeout_s", TIMEOUT)
    if isinstance(timeout, bool) or not isinstance(timeout, int) or not 1 <= timeout <= MAX_TIMEOUT:
        raise _bad(f"timeout_s is a whole number of seconds for every step together, at most {MAX_TIMEOUT} "
                   f"(pr-watch's pass is ended as silent at {SILENT_MINUTES} minutes)")
    slot = section.get("slot")
    if slot is not None and not (isinstance(slot, str) and slot):
        raise _bad("slot is the name of the build slot a build step takes")
    host = _host(section, steps)
    words = [w for s in steps for w in s.argv] + list(env.values()) + (host.sync if host else [])
    unknown = [p for w in words for p in preland.PLACE.findall(w) if p not in KNOWN]
    if unknown:
        raise _bad(f"names {{{unknown[0]}}}; the placeholders are {', '.join('{' + k + '}' for k in KNOWN)}")
    there = [p for w in [s.host for s in steps] + [host.check if host else ""] for p in preland.PLACE.findall(w)
             if p not in HOST_KNOWN]
    if there:
        raise _bad(f"names {{{there[0]}}} in a command run on the host; the placeholders there are "
                   f"{', '.join('{' + k + '}' for k in HOST_KNOWN)}")
    digest = hashlib.sha256(json.dumps(section, sort_keys=True).encode("utf-8")).hexdigest()[:16]
    return Config(steps, dict(env), timeout, _patterns(section), slot, digest, host)


def read_config(profile: Optional[Path]) -> Optional[Config]:
    """The profile's ready_check setting; None when the profile has no lanes.json or the setting is off."""
    path = None if profile is None else Path(profile) / "lanes.json"
    if path is None or not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ReadyCheckError(f"cannot read lanes.json: {exc}") from None
    return config(data.get(SECTION) if isinstance(data, dict) else None)


def _merge(where: Path, ours: str, theirs: str) -> Tuple[str, List[str]]:
    """git merge-tree of the two in the scratch repo at where: the tree and the conflicted files, empty when it merged.
    ProjectError when git gives no tree."""
    code, out = main_precheck._git(where, "merge-tree", "--write-tree", "--name-only", "--no-messages", ours, theirs,
                                   ok=(0, 1))
    rows = out.splitlines()
    if not rows or not pr_ci.SHA.match(rows[0]):
        raise ProjectError(f"git merge-tree gave no tree: {out[:200]}")
    if code == 1:
        return rows[0], list(dict.fromkeys(r for r in rows[1:] if r.strip())) or ["(git named no file)"]
    return rows[0], []


def merged_tree(proj: Project, where: Path, trunk: str, head: str) -> List[str]:
    """The head merged with the trunk, checked out in a scratch repo at where over the clone's objects; the conflicted
    files, empty when it merged. ProjectError when git cannot make the tree."""
    main_precheck.scratch(proj, where)
    tree, conflicts = _merge(where, trunk, head)
    if conflicts:
        return conflicts
    _, commit = main_precheck._git(where, "commit-tree", tree, "-p", trunk, "-p", head, "-m", "ready check")
    main_precheck._git(where, "update-ref", "HEAD", commit)
    main_precheck._git(where, "read-tree", commit)
    main_precheck._git(where, "checkout-index", "--all", "--force")
    return []


def fetched(proj: Project, sha: str) -> None:
    """The commit in the clone: fetched once by its id from the remote when the clone lacks it, as trunk_sha fetches the
    base's head. ProjectError when it is still not there."""
    try:
        proj.resolve(sha)
    except ProjectError:
        try:
            proj.git("fetch", "--quiet", "--no-tags", "--no-write-fetch-head", main_precheck.remote_url(proj), sha)
            proj.resolve(sha)
        except ProjectError as exc:
            raise ProjectError(f"{sha[:7]} is not in the clone and could not be fetched: {exc}") from None


def _separate_entries(where: Path, trunk: str, earlier: str, head: str, path: str) -> bool:
    """Whether path is a .json file the two heads change in separate entries (json_entries.separate), each read against its
    merge base with the trunk; False when a text cannot be read or is not JSON, so the conflict stands."""
    if not path.lower().endswith(".json"):
        return False
    try:
        texts = [tuple(main_precheck._git(where, "cat-file", "blob", f"{sha}:{path}")[1]
                       for sha in (main_precheck._git(where, "merge-base", trunk, side)[1], side))
                 for side in (earlier, head)]
    except ProjectError:
        return False
    return json_entries.separate(*texts)


def pair_conflicts(proj: Project, trunk: str, earlier: str, head: str) -> List[str]:
    """The conflicts the earlier pull request brings in: the files where head conflicts with the trunk once the earlier
    head has landed on it, as a squash lands it, less those where head conflicts with the trunk alone, which the earlier
    one does not cause and the ready check reads (git merge-tree in a scratch repo over the clone's objects), and less a
    JSON file the two change in separate entries (by key path, or by id in a list of objects; _separate_entries); empty
    when the two merge clean on the trunk. ProjectError when that cannot be read: a commit the clone lacks, or an earlier
    head that conflicts with the trunk, so what it lands as is not known yet."""
    with tempfile.TemporaryDirectory(prefix="ready_pair_", ignore_cleanup_errors=True) as tmp:
        where = Path(tmp)
        main_precheck.scratch(proj, where)
        tree, conflicts = _merge(where, trunk, earlier)
        if conflicts:
            raise ProjectError(f"{earlier[:7]} itself conflicts with the trunk at {trunk[:7]} in {conflicts[0]}")
        _, landed = main_precheck._git(where, "commit-tree", tree, "-p", trunk, "-m", "earlier landed")
        alone = set(_merge(where, trunk, head)[1])
        return [f for f in _merge(where, landed, head)[1]
                if f not in alone and not _separate_entries(where, trunk, earlier, head, f)]


class _Busy(Exception):
    """The check cannot finish now: the build slot is taken, or timeout_s ran out before a step with none failed. It
    runs at a later pass rather than hold the pass; nothing is kept and no fix note goes."""


def _busy(build) -> _Busy:
    return _Busy(f"the ready check waits for the build slot ({build.what()}); it runs at a later pass")


def places_of(proj: Project, where: Path, trunk: str, head: str) -> Dict[str, str]:
    return {"main": Path(proj.root).as_posix(), "tree": where.as_posix(), "tmp": tempfile.gettempdir(),
            "trunk": trunk, "head": head}


def step_env(cfg: Config, places: Dict[str, str]) -> Dict[str, str]:
    return dict(zip(cfg.env, preland.expand(list(cfg.env.values()), places)))


def _on_host(host, s: Step, places: Dict[str, str], left: int):
    """(exit, output) of the step run on the ssh slot's host; None, with one line on stderr, when it goes to the build
    slot on this machine instead."""
    ran = host.run(s.name, preland.expand([s.host], places)[0], left)
    if ran is None:
        build_lock.say_stderr(f"ready check: {host.off}: {s.name} runs on this machine's build slot instead")
    return ran


def run_steps(proj: Project, where: Path, cfg: Config, trunk: str, head: str, step=preland.run_step,
              build=None, clock: Callable[[], float] = time.monotonic, host=None) -> List[Tuple[str, List[str]]]:
    """Each failing step's name and lines (its exit and last lines, as pre-land judges a step); empty when every step
    passed. A step marked build with a host command runs on the ssh slot's host (`host`, pr_ready_host.Host) when the
    host takes it; else it runs holding the build slot, taken only when it is free at once (a place, the build
    ahead and the memory floor alike): _Busy when it is not, so a pr-watch pass never waits on another build. The steps
    share one deadline, timeout_s from the first, each given the time left. Only a step that ran fails: one left unrun
    when the time ran out is no failure, and with no step failed the check is _Busy too, undecided."""
    places = places_of(proj, where, trunk, head)
    env = step_env(cfg, places)
    failed, unrun = [], []
    end = clock() + cfg.timeout
    for s in cfg.steps:
        argv = preland.expand(s.argv, places)
        slot = build if s.build else None
        left = int(end - clock())
        if left < 1:
            unrun.append(s.name)
            continue
        if s.build and s.host and host is not None:
            ran = _on_host(host, s, places, left)
            if ran is not None:
                code, why = preland.judge(*ran, cfg)
                if code:
                    failed.append((s.name, why))
                continue
            left = int(end - clock())
            if left < 1:
                unrun.append(s.name)
                continue
        if slot is not None and not slot.take_now(False, " ".join(argv)[:100], build_lock.say_stderr):
            raise _busy(slot)
        try:
            ran = step(argv, str(where), env if slot is None else slot.child_env(env), left)
        finally:
            if slot is not None:
                slot.drop()
        code, why = preland.judge(*ran, cfg)
        if code:
            failed.append((s.name, why))
    if unrun and not failed:
        raise _Busy(f"the ready check's timeout_s of {cfg.timeout} s for every step together ran out before "
                    f"{', '.join(unrun)}; it runs at a later pass (raise timeout_s if it runs out each time)")
    return failed


def _cap(lines: List[str]) -> str:
    from agent_tools import brief_pr
    out: List[str] = []
    for line in lines:
        room = brief_pr.NOTE_LIMIT - len("\n".join(out)) - 1
        if len(line) > room:
            if not out:
                out.append(line[:room])
            break
        out.append(line)
    return "\n".join(out)


def note(number: int, head: str, base: str, trunk: str, failed: List[Tuple[str, List[str]]],
         conflicts: List[str]) -> str:
    """The fix note: a head line naming the merge and what to do, then the conflicted files or each failed step's lines,
    within `dispatch fix --note`'s limit."""
    where = f"#{number}'s head {head[:7]} merged with {base} at {trunk[:7]}"
    if conflicts:
        return _cap([f"{where} conflicts in {len(conflicts)} file(s), so it stays a draft: merge {base} into the branch, "
                     "resolve them, run the checks and push."] + conflicts[:FILES_SHOWN])
    lines = [f"The ready check ran {where}, and {', '.join(n for n, _ in failed)} failed, so it stays a draft: merge "
             f"{base} into the branch, fix what each names and push."]
    for name, why in failed:
        lines += [f"{name}:"] + [f"  {w}" for w in why]
    return _cap(lines)


def trunk_sha(proj: Project, base: str) -> str:
    """The remote's current head of the base branch, its objects fetched when the clone lacks them; empty when unread."""
    return main_precheck.trunk_head(proj, "", base)


def state_path(board: Board, project: str) -> Path:
    return pr_ci._file(board, project, "ready_check.json")


def _save(where: Path, number: int, entry: dict) -> None:
    state = pr_ci.read_json(where)
    state[str(number)] = entry
    where.parent.mkdir(parents=True, exist_ok=True)
    pr_ci.write_file(where, json.dumps(state, indent=2, ensure_ascii=False))


def _report(board: Board, proj: Project, number: int, head: str, text: str) -> str:
    line = pr_notify.note(board, proj.name, f"#{number} {head} ready-check-tree", f"#{number} {head[:8]} | {text}")
    return text + (f"; {line}" if line else "")


def _build(proj: Project, where: Path, cfg: Config):
    if not any(s.build for s in cfg.steps):
        return None
    try:
        return turn.project_build_lock(proj, str(where), slot=cfg.slot)
    except turn.TurnError as exc:
        raise ReadyCheckError(str(exc)) from None


def _ssh_host(proj: Project, where: Path, cfg: Config, trunk: str, head: str):
    from tasks import pr_ready_host
    places = places_of(proj, where, trunk, head)
    try:
        return pr_ready_host.of(proj, where, cfg, step_env(cfg, places), places)
    except (turn.TurnError, OSError) as exc:
        build_lock.say_stderr(f"ready check: the ssh slot cannot be read ({exc}): the build steps run on this "
                              f"machine's build slot")
        return None


def _judge(proj: Project, cfg: Config, number: int, head: str, base: str, trunk: str, step,
           build_of, host_of=None) -> Tuple[str, str, str]:
    """(result, fix note, why) of one check of the merged tree; ProjectError when the tree cannot be made. A build slot
    that is not free now leaves the check to a later pass unless the ssh slot's host may take the build steps."""
    with tempfile.TemporaryDirectory(prefix="ready_check_", ignore_cleanup_errors=True) as tmp:
        where = Path(tmp)
        conflicts = merged_tree(proj, where, trunk, head)
        if conflicts:
            return (CONFLICT, note(number, head, base, trunk, [], conflicts),
                    f"{head[:7]} conflicts with {base} at {trunk[:7]} in {', '.join(conflicts[:3])}")
        build = (build_of or _build)(proj, where, cfg)
        host = (host_of or _ssh_host)(proj, where, cfg, trunk, head) if build is not None else None
        try:
            if build is not None and not build.free_now() and not (host is not None and host.free_now()):
                raise _busy(build)
            failed = run_steps(proj, where, cfg, trunk, head, step, build, host=host)
        finally:
            if host is not None:
                host.drop()
    if not failed:
        return PASS, "", ""
    return (FAIL, note(number, head, base, trunk, failed, []),
            f"the ready check of {head[:7]} on {base} at {trunk[:7]} failed: {', '.join(n for n, _ in failed)}")


def refusal(board: Board, proj: Project, pull: dict, trunk_of: Callable[[Project, str], str] = trunk_sha,
            step=preland.run_step, build_of=None, fix: Optional[Fix] = None, host_of=None) -> Optional[str]:
    """None when the ready may go on: the setting is off, the project's jobs run under dispatch.run_in (nothing of their
    commits runs on the host, ADR-0184), or the head merged with the trunk's current head passed (kept
    by head, trunk and setting, so a pass is not run again). Else why the draft stays one, for after `not ready: `: a
    failure or a conflict, its fix note sent once to the pull request's job (fix), or a tree that cannot be made, which
    is reported and checked again at the next pass. A state file that cannot be read or written holds the ready with
    its own reason, not the caller's."""
    try:
        return _refusal(board, proj, pull, trunk_of, step, build_of, fix, host_of)
    except OSError as exc:
        return f"the ready check's state {state_path(board, proj.name)} cannot be read or written: {exc}"


def _sandboxed(board: Board, proj: Project) -> Tuple[bool, str]:
    """(whether the project's dispatcher jobs run under dispatch.run_in, whose commits nothing on the host runs (ADR-0184),
    so the merged tree's steps are left to CI, why that cannot be told). A projects file that cannot be read gives
    (False, the read error), and the caller holds the ready rather than run the merged tree on the host. Imported here, as
    in send_fix."""
    from tasks import dispatch_config
    try:
        return dispatch_config.runs_in(proj.name, board.projects_file), ""
    except dispatch_config.DispatchError as exc:
        return False, str(exc)


def _refusal(board: Board, proj: Project, pull: dict, trunk_of, step, build_of, fix: Optional[Fix],
             host_of=None) -> Optional[str]:
    try:
        cfg = read_config(proj.profile)
    except ReadyCheckError as exc:
        return f"the ready check setting does not load: {exc}"
    if cfg is None:
        return None
    sandboxed, unknown = _sandboxed(board, proj)
    if unknown:
        return f"the ready check cannot run: {unknown}; it runs the merged tree on the host only once that is known"
    if sandboxed:
        return None
    number, head, base = pull["number"], pull["head"], pull.get("base_ref") or "main"
    trunk = trunk_of(proj, base)
    if not trunk:
        return _report(board, proj, number, head, f"{base}'s head could not be read, so no merged tree was made")
    where = state_path(board, proj.name)
    key = {"head": head, "trunk": trunk, "config": cfg.digest}
    got = pr_ci.read_json(where).get(str(number)) or {}
    if not all(got.get(k) == v for k, v in key.items()):
        try:
            result, text, why = _judge(proj, cfg, number, head, base, trunk, step, build_of, host_of)
        except _Busy as exc:
            return str(exc)
        except (ProjectError, ReadyCheckError, OSError) as exc:
            return _report(board, proj, number, head, f"the merged tree of {head[:7]} and {base} at {trunk[:7]} could "
                                                      f"not be made or checked: {' '.join(str(exc).split())[:200]}")
        got = {**key, "result": result, "at": _now(), **({"note": text, "why": why} if result != PASS else {})}
        if result == PASS:
            _save(where, number, got)
            return None
    if got.get("result") == PASS:
        return None
    if got.get("sent"):
        return f"{got['why']}; fix note sent at {got['sent']}"
    try:
        said = (fix or send_fix)(board, proj, number, head, got["note"], f"{trunk[:12]} {cfg.digest}")
        got.update(sent=_now(), said=" ".join(said.split())[:300])
    except TaskError as exc:
        said = f"fix note not sent, tried again next pass: {exc}"
        got.pop("sent", None)
    _save(where, number, got)
    return f"{got['why']}; {said}"


def _taken(board: Board, proj: Project, key: str, line: str) -> str:
    """Whether a keyed line was taken: sent or kept now, or sent before under the same key; TaskError when its send
    failed or no inbox is configured, so the note is tried again at the next pass."""
    if line.startswith("notify:"):
        raise TaskError(line)
    if line:
        return "sent"
    if pr_notify.told(board, proj.name, key):
        return "sent before"
    raise TaskError("no inbox is configured for the note")


def send_fix(board: Board, proj: Project, number: int, head: str, text: str, tag: str = "") -> str:
    """The note to the pull request's job: a fix round through `dispatch fix --note` (started_by ready-check) for a
    dispatcher's job; for a safety job's, whose fix rounds are the owner's, the dispatcher's notifier (report_to's
    session, else the project's inbox for report_to); else the project's inbox. The two inbox lines are keyed by the
    head and tag (the trunk and the setting's hash), so a check run again after a moved trunk or a changed setting sends
    its note. TaskError when it was not taken. The dispatch modules are imported here: they import pr-watch's."""
    from tasks import dispatch, dispatch_config, dispatch_notify, dispatch_state
    from tasks.dispatch_hub import HubError
    try:
        cfg = dispatch_config.load(proj.name, board.projects_file)
        rec = dispatch_state.for_pr(dispatch_state.read_all(cfg.state_dir), number)
    except dispatch_config.NoDispatch:
        cfg, rec = None, None
    except (dispatch_config.DispatchError, OSError) as exc:
        raise TaskError(f"the dispatcher's records cannot be read: {exc}") from None
    try:
        if rec is None:
            key = f"#{number} {head} {tag} {BY}"
            line = pr_notify.note(board, proj.name, key, f"#{number} {head[:8]} | {text}")
            return "fix note to the project's inbox: " + _taken(board, proj, key, line)
        if rec.get("safety"):
            key = f"dispatch:{rec['item']}:{rec['round']}:{head} {tag}:{BY}"
            line = dispatch_notify.notifier(cfg, board)(
                key, f"{rec['item']} #{number} is a safety pull request, so no fix round starts: {text}")
            return f"fix note for {cfg.report_to or 'the inbox'}: {_taken(board, proj, key, line)}"
        return "fix note: " + dispatch.pre_fix(cfg, number, text, by=BY)
    except (dispatch_config.DispatchError, HubError, OSError) as exc:
        raise TaskError(str(exc)) from None
