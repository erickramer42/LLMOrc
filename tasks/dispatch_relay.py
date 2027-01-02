"""The runner's side of a run_in job with no GitHub login: its commits taken out as an untrusted bundle and pushed, its requests answered (ADR-0184)."""

import contextlib
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import Callable, List, Optional, Tuple

from agent_tools import pr_create, prose_tells
from tasks import (
    change_record,
    ci_block,
    dispatch_env,
    dispatch_iso,
    dispatch_paths,
    dispatch_push,
    dispatch_push_guard,
    dispatch_push_read,
    dispatch_readback,
    dispatch_scrub,
    dispatch_secrets,
    dispatch_state,
    dispatch_state_table,
    stop_writes,
)
from tasks.dispatch_hub import HubError
from tasks.dispatch_unpushed import BODY_FILE
from tasks.pr_github import TOKEN_VAR

POLL_S = 3.0
STEP_S = dispatch_iso.STOP_S
READ_S = 300
GIT_S = 120
CI_S = 7200
LOCK_S = 60
REQUEST_MAX = 8192
BODY_MAX = 65536
TITLE_MAX = 200
COMMITS_MAX = 500
KINDS = ("push", "text", "wait")
ID = re.compile(r"[0-9A-Za-z_-]{1,64}\Z")
SHA = re.compile(r"[0-9a-f]{40}\Z")
INCOMING = "refs/incoming/head"
OUT_MAX = 4000
INSIDE_SPARE_S = 20
PYTHON = "python3"
PUSHED = dispatch_state.PUSHED
ASK_WAIT_S = 7200
ASK_WAIT_VAR = "LLMORC_ASK_WAIT_S"
ANSWERS = ".git/llmorc"
ANSWER_GRACE_S = 10


class Refused(Exception):
    """What the runner will not do for the job or take from its clone; the message is the answer the job reads."""


class Blocked(Refused):
    """The push refused for the blockers of the read before the first push (dispatch_push_read); once the job's ask has
    read the answer naming them, the item's read is marked told (Relay.settle)."""


def _text(value) -> str:
    return value.decode("utf-8", "replace") if isinstance(value, bytes) else value or ""


def ask_wait(env: Optional[dict]) -> float:
    """The seconds the job's ask waits for its answer (deploy/llmorc-job.sh): the LLMORC_ASK_WAIT_S the job runs with, or
    ASK_WAIT_S when it is unset or not a whole number."""
    raw = str((env or {}).get(ASK_WAIT_VAR) or "").strip()
    return float(int(raw)) if raw.isascii() and raw.isdigit() else float(ASK_WAIT_S)


def written_at(rid: str, taken: float) -> float:
    """The epoch second the job wrote request `rid`, which its id starts with (ask's `<epoch>-<pid>`); `taken`, when the
    relay took it, for an id that does not parse or lies in the future."""
    head = rid.split("-", 1)[0]
    if head.isascii() and head.isdigit() and int(head) <= taken:
        return float(int(head))
    return taken


def safe_env(base: Optional[dict] = None) -> dict:
    """The environment of git runs over a bundle's contents: none of git's own variables, no system or user config, no prompt."""
    out = {k: v for k, v in (os.environ if base is None else base).items() if not k.upper().startswith("GIT_")}
    out.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull, GIT_TERMINAL_PROMPT="0", GIT_OPTIONAL_LOCKS="0")
    return out


def read_capped(argv: List[str], env: dict, cap: int, timeout: float, run: Callable) -> Tuple[int, bytes, str]:
    """A program's stdout up to `cap` bytes: (exit code, the bytes, stderr). Output past the cap ends the program and refuses
    the read, so an oversize bundle is never held whole; a caller's own runner (a test's) answers whole and is checked after."""
    argv = [shutil.which(argv[0]) or argv[0], *argv[1:]]
    if run is not subprocess.run:
        out = run(argv, capture_output=True, check=False, env=env, timeout=timeout)
        data = out.stdout if isinstance(out.stdout, bytes) else (out.stdout or "").encode("utf-8")
        if len(data) > cap:
            raise Refused(f"the bundle is over the {cap // 2**20} MB cap (run_in.max_bundle_mb)")
        return out.returncode, data, _text(out.stderr)
    with tempfile.TemporaryFile() as err:
        proc = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=err, env=env)
        timer = threading.Timer(timeout, proc.kill)
        timer.start()
        try:
            data = proc.stdout.read(cap + 1)
            if len(data) > cap:
                proc.kill()
                raise Refused(f"the bundle is over the {cap // 2**20} MB cap (run_in.max_bundle_mb)")
            code = proc.wait()
        finally:
            timer.cancel()
            if proc.poll() is None:
                proc.kill()
            proc.stdout.close()
        err.seek(0)
        return code, data, err.read(4000).decode("utf-8", "replace")


@contextlib.contextmanager
def _hooks_or_none(hooks: Optional[Path]):
    """The hooks folder a host git run over the job's commits uses: the job's guard folder (which under run_in chains none of
    the repository's hooks), else an empty folder of the runner's own, so no hook of the tree or the repository runs."""
    if hooks is not None:
        yield hooks
        return
    empty = Path(tempfile.mkdtemp(prefix="llmorc-nohooks-"))
    try:
        yield empty
    finally:
        shutil.rmtree(empty, ignore_errors=True)


def host_git(tree: Path, hooks: Path, *args: str) -> List[str]:
    """A host git command line in the job's tree with `hooks` as its hooks folder and its attributes read from the empty tree,
    so no hook, filter or diff driver the job's commits name runs on the host."""
    return ["git", "-C", str(tree), "-c", f"core.hooksPath={hooks.as_posix()}", "-c", f"attr.tree={dispatch_push_guard.EMPTY_TREE}", *args]


def _commits(records: List[str]) -> List[Tuple[str, List[str], str]]:
    """(commit, its parents, its message) of each record of the take's git log that reads as one (the commit loop refuses one
    that does not), a commit with no parent read against the empty tree."""
    out = []
    for record in records:
        parts = record.split("\x1f", 6)
        if len(parts) == 7 and SHA.match(parts[0]):
            out.append((parts[0], parts[1].split() or [dispatch_push_guard.EMPTY_TREE], parts[6]))
    return out


DOCS_CHECK = "\n".join([
    f'[ -f {pr_create.DOCS_SCRIPT} ] || exit 0',
    f'PR_BODY=$(cat -- {BODY_FILE} 2>/dev/null || true)',
    "export PR_BODY",
    f'exec "$1" {pr_create.DOCS_SCRIPT} check "$2" "$3"',
    ""])


class Relay:
    """One job's relay: `serve_once` answers the request the job left (a push, a pull request text, a CI wait), `sync` takes the
    clone's commits out and pushes them, `end` does that when the job is over. Everything the clone says is data: it is read
    over the wsl or docker process and checked here, and nothing in the clone (a hook, a config, a script) runs on the host:
    the checks that run the job's code (a fix round's rerun gate, the docs map check) run in its clone, through
    `llmorc-job inside`, and the runner takes only their exit code and the end of their output."""

    def __init__(self, cfg, rec: dict, tree: Path, job, hub=None, run: Callable = subprocess.run, hooks: Optional[Path] = None):
        self.cfg, self.rec, self.tree, self.job, self.hub, self.run, self.hooks = cfg, rec, tree, job, hub, run, hooks
        self.start = dispatch_readback.head_of(tree, run)
        self._lock = threading.Lock()
        self._inside_lock = threading.Lock()
        self._skipped = ""
        self._written: Optional[float] = None
        self._unread: Optional[Tuple[str, float]] = None
        self.clock: Callable[[], float] = time.time

    def _step(self, step: str, *args: str, data: Optional[bytes] = None, timeout: float = STEP_S):
        argv = dispatch_iso.entry(self.cfg.run_in, self.job.clone, f"{self.job.name}-{step}", step, *args, interactive=data is not None)
        return dispatch_iso._call(argv, self.job.env, self.run, timeout, data)

    def inside(self, script: str, *args: str, timeout: float = READ_S) -> Tuple[int, str]:
        """The shell script run in the job's clone (`llmorc-job inside`) with no stdin, and ended there with all it started
        INSIDE_SPARE_S before the host's timeout, which ends only the wsl or docker process: its exit code and the end of its
        output, never more; a run that cannot start or ends at the host's timeout is a Refused naming that. One run at a time:
        the docs map check of a text request and the rerun gate of a sync run in the clone from different threads, and a
        second waits for the first (the script's own files are unique to each run besides)."""
        limit = max(1, int(timeout - INSIDE_SPARE_S))
        try:
            with self._inside_lock:
                out = self._step("inside", str(limit), *args, data=script.encode("utf-8"), timeout=timeout)
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise Refused(f"the check in the clone did not finish: {' '.join(str(exc).split())[:300]}") from None
        return out.returncode, dispatch_iso.said(out, OUT_MAX)

    def gate(self, quick: bool = False) -> None:
        """A fix round's rerun gate (tasks/dispatch_rerun.py), when the job's guard folder holds one, run in the clone; a
        Refused with its output when it fails."""
        script = self.hooks / dispatch_push_guard.GATE if self.hooks else None
        if not (script and script.is_file()):
            return
        code, said = self.inside(script.read_text(encoding="utf-8"), timeout=dispatch_push.PUSH_S if quick else dispatch_push.HOOK_S)
        if code != 0:
            raise Refused(f"the rerun gate refused the push in the clone (exit {code}): {' '.join(said.split())[-600:]}")

    def docs(self, head: str) -> List[str]:
        """The docs map check (agent_tools/pr_create.docs_refusal) run in the clone on the head taken, with the clone's
        scripts/docs_map.py and body file; its refusal lines, empty when it passes or the clone has no such script."""
        code, said = self.inside(DOCS_CHECK, PYTHON, f"origin/{self.cfg.trunk}", head)
        return pr_create.docs_lines(code, said)

    def _answer(self, rid: str, ok: bool, message: str) -> None:
        self._step("answer", rid, data=f"{'ok' if ok else 'refused'}\n{message}\n".encode("utf-8"))

    def _deadline(self) -> float:
        """When the job's ask for the request taken gives up on its answer: its writing plus the job's wait."""
        written = self.clock() if self._written is None else self._written
        return written + ask_wait(self.job.env)

    def settle(self) -> None:
        """The answer of a Blocked, once the job's ask has read it (the ask leaves read.<id> then), marks the item's read
        told; one with no such mark by the end of the ask's wait and ANSWER_GRACE_S leaves it untold, so the job's next
        request is answered with the blockers again. A missing answer file is no sign of a read: the next ask removes the
        answer of an ask that was ended before it read it. One look a poll, so the loop never waits on it."""
        if self._unread is None:
            return
        rid, deadline = self._unread
        if self.clock() > deadline + ANSWER_GRACE_S:
            self._unread = None
            return
        try:
            out = self._step("body", f"{ANSWERS}/read.{rid}")
        except (OSError, subprocess.TimeoutExpired):
            return
        if out.returncode == 0 and _text(out.stdout).strip():
            self._unread = None
            dispatch_push_read.tell(self.cfg, self.rec["item"])

    def serve_once(self) -> bool:
        """The request the job left, answered; false when there is none or it cannot be read as one. A Blocked answer
        waiting to be read is looked at first (settle)."""
        self.settle()
        try:
            out = self._step("request")
        except (OSError, subprocess.TimeoutExpired):
            return False
        text = _text(out.stdout) if out.returncode == 0 else ""
        if not text.strip() or text == self._skipped:
            return False
        lines = text.splitlines()
        if len(text) >= REQUEST_MAX or len(lines) < 2 or not ID.match(lines[0]):
            self._skipped = text
            return False
        rid, kind, args = lines[0], lines[1], lines[2:]
        self._written = written_at(rid, self.clock())
        try:
            self._answer(rid, True, self.handle(kind, args))
        except Blocked as why:
            self._answer(rid, False, str(why))
            deadline = self._deadline()
            self._unread = (rid, deadline) if self.clock() <= deadline else None
        except Refused as why:
            self._answer(rid, False, str(why))
        except (OSError, subprocess.SubprocessError) as exc:
            self._answer(rid, False, " ".join(f"{type(exc).__name__}: {exc}".split())[:600])
        return True

    def handle(self, kind: str, args: List[str]) -> str:
        """The refusals of the host's push guard, then the request: a report job pushes nothing, no push while the stop-writes
        switch is on, and only the job's own branch is ever pushed (the request names no ref)."""
        if kind not in KINDS:
            raise Refused(f"no request {kind!r}: the kinds are push, text and wait")
        barred = self._barred()
        if barred:
            raise Refused(barred)
        if kind == "text":
            return self.text(args)
        if args:
            raise Refused(f"{kind} takes no argument")
        if kind == "push":
            return self._sync(asked=True)
        return self.wait()

    def _barred(self) -> str:
        """The push guard's one refusal for every way out (a request, the wall push, the end), empty when a push may go."""
        if self.rec.get("report"):
            return "this job pushes nothing: it is a report job"
        why = stop_writes.reason(**self._stop_key())
        return f"writes are stopped ({why}): nothing is pushed while the switch is on" if why else ""

    def _git_mode(self) -> bool:
        return self.cfg.host_kind == "git"

    def _stop_key(self) -> dict:
        """The stop-writes switch's key: a plain git project's name, which is also its change records' key, or a GitHub
        project's name and repository."""
        if self._git_mode():
            return {"project": self.cfg.project}
        return {"project": self.cfg.project, "repo": self.cfg.github}

    def _local_hub(self) -> change_record.LocalHub:
        """The plain git project's change records (tasks/change_record.py), in place of a GitHub login."""
        if self.cfg.records is None:
            raise Refused("no records folder is set for the change records, so no change record is written")
        try:
            return change_record.LocalHub(self.cfg.records, self.cfg.project, self.cfg.repo, acts=self.cfg.state_dir, run=self.run)
        except change_record.RecordError as exc:
            raise Refused(str(exc)) from None

    def _tried(self, head: str) -> None:
        """head added to the job record's PUSHED and the record written to its file, the marks another process set there kept
        (dispatch_state.keep_marks), before the runner's push of it is tried, so a push reported failed that still reached
        origin, a runner that dies before its next write, and a later round's relay (its record carries the list,
        dispatch_state.carry) find it there (_own_head). A Refused, the list as it was, when the write fails, so no head
        reaches origin untracked. The record is the runner's own dict, so its writes keep the list, and dispatch_state.write
        takes one write of the process at a time."""
        kept = list(self.rec.get(PUSHED) or [])
        if head in kept:
            return
        self.rec[PUSHED] = [*kept, head]
        try:
            dispatch_state.keep_marks(self.cfg.state_dir, self.rec)
            dispatch_state.write(self.cfg.state_dir, self.rec)
        except OSError as exc:
            if kept:
                self.rec[PUSHED] = kept
            else:
                self.rec.pop(PUSHED, None)
            raise Refused(f"the job record could not be written before the push of {head[:7]} ({type(exc).__name__}: {exc}): "
                          "nothing is pushed") from None

    def _own_head(self) -> str:
        """The host tree's head when the runner took it and tried to push it (the job record's PUSHED, kept by this relay
        or an earlier one on the record) and origin's branch reads as it: the one head a plain git project's change record
        is written or tested at, read from the runner's own take and push and never from the job's words. A Refused
        otherwise, so a head the runner did not check and push, one on origin pushed by another hand included, gets no
        record and no result."""
        head, branch = dispatch_readback.head_of(self.tree, self.run), self.rec["branch"]
        if not head or head not in (self.rec.get(PUSHED) or []):
            raise Refused(f"the runner has pushed no commit of this job at {head[:7] or 'the head'}, so no change record is "
                          f"written or tested there: commit on {branch} in the clone and ask again")
        remote = change_record.remote_head(self.tree, branch, self.run)
        if remote != head:
            raise Refused(f"origin's {branch} is at {remote[:7] or 'no one commit'}, not {head[:7]}, the head the runner "
                          "pushed: nothing is written or tested")
        return head

    def _record_at(self, hub: change_record.LocalHub, head: str) -> Optional[int]:
        """The number of the branch's one live change record, moved to head (set_head voids the approval and the result
        of an older head), or None when there is none; a Refused for two, or for one that does not read at head."""
        branch = self.rec["branch"]
        found = hub.for_branch(branch)
        if len(found) > 1:
            raise Refused(f"{len(found)} open change records name {branch}, not one: nothing is written")
        if not found:
            return None
        at = hub.view(found[0])["head"]
        if at != head:
            raise Refused(f"change {found[0]} is at {at[:7]}, not {head[:7]}, the head the runner pushed: nothing is written")
        return found[0]

    def _record_text(self, note: str, title: str, body: str) -> str:
        """A plain git project's text request: the change record at the head the runner pushed written once, then its title
        and body updated, through LocalHub."""
        try:
            head = self._own_head()
            hub = self._local_hub()
            number = self._record_at(hub, head)
            if number is not None:
                hub.edit_text(number, title, body)
                return f"{note}; the text of change {number} is updated at {head[:7]}"
            number = hub.create(self.rec["branch"], title, body, self.cfg.trunk, [])
            return f"{note}; change {number} is written as a draft at {head[:7]}"
        except HubError as exc:
            raise Refused(" ".join(str(exc).split())[:600]) from None

    def _local_ci(self) -> str:
        """A plain git project's wait: the branch's change record moved to the head the runner pushed, then the project's own
        test command run there (tasks/local_ci.py), whose result in the record ci-wait reads; the head."""
        from tasks import local_ci
        try:
            head = self._own_head()
            if self._record_at(self._local_hub(), head) is None:
                raise Refused(f"no change record names {self.rec['branch']}: ask for text first")
        except HubError as exc:
            raise Refused(" ".join(str(exc).split())[:600]) from None
        try:
            local_ci.run(self.cfg, head, run=self.run)
        except (local_ci.LocalCiError, ValueError) as exc:
            raise Refused(f"local CI at {head[:7]} did not run: {exc}") from None
        return head

    def unpushed(self) -> str:
        """Empty, or the note for commits the host tree took from the clone that origin's branch still lacks."""
        head = dispatch_readback.head_of(self.tree, self.run)
        if not head or head == self.start or dispatch_readback.holds(self.tree, self.rec["branch"], head, self.run):
            return ""
        return f"the runner took commit {head[:7]} into the host tree {self.tree} but did not push it"

    def text(self, args: List[str]) -> str:
        """The branch pushed, then its pull request opened as a draft or its text edited, from the title asked for and the body
        file in the clone, under the host's login; the host's text checks and the docs map check, run in the clone, refuse what
        they refuse. A plain git project's change record is written or updated in its place (_record_text)."""
        rec = self.rec
        if len(args) != 1 or not args[0].strip() or len(args[0]) > TITLE_MAX:
            raise Refused(f"text takes the pull request's title, one line of 1 to {TITLE_MAX} characters, with the body in {BODY_FILE}")
        if rec["safety"] or rec.get("batch") or rec["kind"] == "fix":
            raise Refused("the runner opens and updates this job's pull request itself: ask for a push only")
        if self.hub is None and not self._git_mode():
            raise Refused("the runner has no GitHub access for a pull request here")
        body = self._body()
        known = self._known()
        leaks = [*dispatch_secrets.scan_text("the title", args[0], known), *dispatch_secrets.scan_text("the body", body, known)]
        if leaks:
            raise Refused(f"the pull request text is refused, and nothing of it was pushed: {'; '.join(leak.said() for leak in leaks[:6])}. "
                          "Take the secret out and ask again")
        note = self._sync(asked=True)
        docs = self.docs(dispatch_readback.head_of(self.tree, self.run))
        if docs:
            raise Refused("; ".join(docs))
        branch, title = rec["branch"], args[0].strip()
        if self._git_mode():
            return self._record_text(note, title, body)
        found = self.hub.for_branch(branch)
        if found:
            self.hub.edit_text(found[0], title, body)
            return f"{note}; the text of #{found[0]} is updated"
        number = self.hub.create(branch, title, body, self.cfg.trunk, [])
        return f"{note}; #{number} is open as a draft"

    def _body(self) -> str:
        out = self._step("body", BODY_FILE)
        data = out.stdout if out.returncode == 0 else ""
        if not (data or "").strip():
            raise Refused(f"write the pull request body to {BODY_FILE} in the clone first")
        if len(data.encode("utf-8")) > BODY_MAX:
            raise Refused(f"{BODY_FILE} is over {BODY_MAX} bytes")
        return data

    def wait(self) -> str:
        """The branch pushed, then the host's CI wait on its head (exit 0 green, 1 red, 2 not finished in time, 3 no run for a conflicted pull request);
        for a plain git project the branch's change record is moved to the head the runner pushed and the project's own test
        command run there first (_local_ci), and ci-wait reads the change record's result it keeps."""
        note = self._sync(asked=True)
        head = self._local_ci() if self._git_mode() else dispatch_readback.head_of(self.tree, self.run)
        argv = [sys.executable, str(dispatch_env.REPO_ROOT / "scripts" / "run_tasks.py"), "ci-wait", "--project", self.cfg.project,
                "--branch", self.rec["branch"], "--sha", head, "--block"]
        try:
            out = self.run(argv, capture_output=True, text=True, encoding="utf-8", errors="replace", check=False, timeout=CI_S)
        except subprocess.TimeoutExpired:
            raise Refused(f"CI at {head[:7]} had not finished in {CI_S} s") from None
        tail = " ".join(((out.stdout or "") + (out.stderr or "")).split())[-600:]
        if out.returncode == 0:
            return f"{note}; CI is green at {head[:7]}: {tail}"
        if out.returncode == ci_block.CONFLICT_CODE:
            raise Refused(tail)
        raise Refused(f"CI {'is red' if out.returncode == 1 else 'had not finished'} at {head[:7]}: {tail}")

    def sync(self, quick: bool = False, wait_s: float = LOCK_S) -> str:
        """Empty when the clone's commits are out of it and pushed (or there are none), else why not; nothing is taken or
        pushed for a report job or while the stop-writes switch is on."""
        barred = self._barred()
        if barred:
            return barred
        try:
            self._sync(quick, wait_s)
            return ""
        except Refused as why:
            return str(why)
        except (OSError, subprocess.SubprocessError) as exc:
            return " ".join(f"{type(exc).__name__}: {exc}".split())[:600]

    def end(self) -> str:
        """The job is over: its commits taken out and pushed, as for a request; a report job pushes nothing, and writes stopped
        by the switch leave them in the clone. Empty when it went through."""
        return "" if self.rec.get("report") else self.sync()

    def _sync(self, quick: bool = False, wait_s: float = LOCK_S, asked: bool = False) -> str:
        """The clone's commits taken and pushed; `asked` for the job's own request (push, text, wait), whose first push is
        read first (_pre_read), not the runner's wall or end push."""
        if not self._lock.acquire(timeout=wait_s):
            raise Refused("the runner is busy with an earlier request of this job")
        try:
            took = self._take()
            head, branch, tree = dispatch_readback.head_of(self.tree, self.run), self.rec["branch"], self.tree
            if not head or head == self.start:
                return "nothing to push: the clone holds no commit after the job's start"
            if not took and dispatch_readback.holds(tree, branch, head, self.run):
                return f"nothing to push: origin's {branch} holds {head[:7]}"
            self.gate(quick)
            self._pre_read(head, asked)
            self._table_body()
            try:
                stop_writes.check("dispatch relay push", **self._stop_key())
            except stop_writes.WritesStopped as exc:
                raise Refused(f"writes are stopped ({exc}): nothing is pushed while the switch is on") from None
            limit = dispatch_push.PUSH_S if quick else dispatch_push.limit_in(tree, self.run)
            self._tried(head)
            with _hooks_or_none(self.hooks) as hooks:
                argv = host_git(tree, hooks, "push", "--no-recurse-submodules", "origin", f"HEAD:refs/heads/{branch}")
                _, failed = dispatch_push.push(tree, argv, branch, head, limit, self.run, tries=1)
            if failed:
                raise Refused(f"the push of {head[:7]} was refused: {failed[:600]}")
            return f"pushed {head[:7]} to {branch}"
        finally:
            self._lock.release()

    def _pre_read(self, head: str, asked: bool) -> None:
        """dispatch.pre_read.before_push for a run_in job, on the host in the host tree, which holds the taken head: the
        read the push guard makes for a job on the host (dispatch_push_read.read_first), before the first push of a read
        round (dispatch_push_read.relayed) that the job asked for, its blockers refusing that push once as a Blocked, whose
        answer tells the job. No push goes, first or not, while the item's read gave blockers the job has not been told of
        (dispatch_push_read.untold): the job's next request is answered with them, and any other push is refused. Else a
        push that is not the first (origin holds the branch) is not read, nor is the runner's wall or end push, as on the host. The read's
        time is what the job's ask has left of its wait (ask_wait) since it wrote the request (written_at), under the
        client's ceiling."""
        cfg, item = self.cfg, self.rec["item"]
        if not dispatch_push_read.relayed(cfg, self.rec):
            return
        untold = dispatch_push_read.untold(cfg, item)
        if untold:
            if asked:
                raise Blocked(untold)
            raise Refused(f"the read before the first push gave blockers the job has not been told of, so {head[:7]} is not "
                          f"pushed: {' '.join(untold.split())[:600]}")
        if not asked or change_record.remote_head(self.tree, self.rec["branch"], self.run):
            return
        written = self.clock() if self._written is None else self._written
        deadline = written + ask_wait(self.job.env)
        left_of = lambda: min(deadline - self.clock() - dispatch_push_read.SPARE_S,  # noqa: E731
                              dispatch_push_read.time_left(cfg, {}, self.clock() - written))
        code, said = dispatch_push_read.read_first(cfg, item, self.rec["round"], head, self.tree, left_of, self.run)
        if code == dispatch_push_read.GAVE:
            raise Blocked(said)

    def _table_body(self) -> None:
        """In the state table's body mode, the clone's body file written into the host tree before a push, since the
        state-table gate in the guard folder reads it at the tree's root (ADR-0187), never through a link there
        (dispatch_iso.write_body); a clone with none has the tree's file of an earlier push removed (dispatch_iso.clear_body),
        for the gate to refuse."""
        if not (self.hooks and (self.hooks / dispatch_push_guard.TABLE_GATE).is_file()
                and dispatch_state_table.body_mode(self.cfg)):
            return
        out = self._step("body", BODY_FILE)
        data = (out.stdout if out.returncode == 0 else "") or ""
        if len(data.encode("utf-8")) > BODY_MAX:
            raise Refused(f"{BODY_FILE} is over {BODY_MAX} bytes")
        try:
            if data.strip():
                dispatch_iso.write_body(self.tree, data)
            else:
                dispatch_iso.clear_body(self.tree)
        except dispatch_iso.IsoError as exc:
            raise Refused(str(exc)) from None

    def _take(self) -> bool:
        """The clone's commits after the host tree's head read out as a bundle, checked and fast-forwarded into the host tree;
        false when the clone holds none."""
        base = dispatch_readback.head_of(self.tree, self.run)
        state = self._step("state")
        lines = _text(state.stdout).splitlines() if state.returncode == 0 else []
        if not (lines and SHA.match(lines[0].strip())):
            raise Refused(f"the clone could not be read: {dispatch_iso.said(state, 200) or 'no HEAD'}")
        if lines[0].strip() == base:
            return False
        argv = dispatch_iso.entry(self.cfg.run_in, self.job.clone, f"{self.job.name}-bundle", "bundle", base, self.rec["branch"])
        code, data, err = read_capped(argv, self.job.env, self.cfg.run_in.max_bundle_mb * 2**20, READ_S, self.run)
        if code != 0 or not data:
            raise Refused(f"nothing new on the job's branch {self.rec['branch']} in the clone (commits go on that branch): {' '.join(err.split())[:200]}")
        try:
            self._accept(data, base)
        except dispatch_iso.IsoError as exc:
            raise Refused(str(exc)) from None
        return True

    def _git(self, repo: Path, hooks: Path, env: dict, *args: str, raw: bool = False) -> subprocess.CompletedProcess:
        """A git run in the scratch repository; `raw` answers in bytes, since text mode reads a lone carriage return as a line break."""
        text = {} if raw else {"text": True, "encoding": "utf-8", "errors": "replace"}
        return self.run(["git", "-C", str(repo), "-c", f"core.hooksPath={hooks}", "-c", "transfer.fsckObjects=true",
                         "-c", "fetch.fsckObjects=true", *args],
                        capture_output=True, check=False, env=env, timeout=GIT_S, **text)

    def _accept(self, data: bytes, base: str) -> str:
        """The bundle checked in a scratch repository of the runner's own (the host's objects read through alternates, the
        bundle's written to the scratch alone): the job's branch only, a fast-forward of `base`, fsck on, no hook or config of
        the clone read, what the branch changes checked (_checked: no workflow file, unsafe path, oversize change, or secret in
        a commit's added lines or message; the guard paths it touches kept as held), read before the message rules so none of
        them prints a secret, and every commit the host tree's own origin/<trunk> lacks by the owner as author and committer
        with a message the text rules pass (so a trunk merge brings GitHub's commits in); then its tip fetched into the host
        tree and fast-forwarded there. The tip."""
        branch, tree, run = self.rec["branch"], self.tree, self.run
        who = dispatch_iso.identity(tree, run)
        scratch = Path(tempfile.mkdtemp(prefix="llmorc-take-"))
        try:
            repo, hooks, bundle, env = scratch / "repo", scratch / "nohooks", scratch / "in.bundle", safe_env()
            hooks.mkdir()
            bundle.write_bytes(data)
            made = run(["git", "init", "--quiet", "--bare", str(repo)], capture_output=True, text=True, check=False, env=env, timeout=GIT_S)
            objects = run(["git", "-C", str(tree), "rev-parse", "--path-format=absolute", "--git-path", "objects"],
                          capture_output=True, text=True, check=False, timeout=GIT_S)
            if made.returncode != 0 or objects.returncode != 0 or not (objects.stdout or "").strip():
                raise Refused("the runner could not set up a scratch repository to check the bundle in")
            (repo / "objects" / "info").mkdir(parents=True, exist_ok=True)
            (repo / "objects" / "info" / "alternates").write_text(objects.stdout.strip() + "\n", encoding="utf-8", newline="\n")
            git = lambda *a: self._git(repo, hooks, env, *a)  # noqa: E731
            raw = lambda *a: self._git(repo, hooks, env, *a, raw=True)  # noqa: E731
            want = f"refs/heads/{branch}"
            heads = git("bundle", "list-heads", str(bundle))
            refs = [line.split(None, 1) for line in (heads.stdout or "").splitlines() if line.strip()]
            if heads.returncode != 0 or len(refs) != 1 or refs[0][1:] != [want]:
                raise Refused(f"the bundle must hold {want} alone, not {', '.join(r[-1] for r in refs) or 'what it holds'}")
            fetched = git("fetch", "--quiet", str(bundle), f"+{want}:{INCOMING}")
            if fetched.returncode != 0:
                raise Refused(f"the bundle was refused: {' '.join((fetched.stderr or '').split())[:300]}")
            tip = (git("rev-parse", "--verify", f"{INCOMING}^{{commit}}").stdout or "").strip()
            if not SHA.match(tip) or tip != refs[0][0]:
                raise Refused("the bundle's branch does not read back as the commit it says")
            if git("merge-base", "--is-ancestor", base, tip).returncode != 0:
                raise Refused(f"the branch is not a fast-forward of {base[:7]}, the head the runner already holds: commits taken out earlier stay as they are")
            if (git("ls-tree", "--name-only", tip, "--", BODY_FILE).stdout or "").strip():
                raise Refused(f"the branch's tip tracks {BODY_FILE}, the runner's pull request body file, which stays untracked: "
                              f"git rm --cached {BODY_FILE}, commit, and ask again")
            trunk = dispatch_iso.trunk_head(tree, self.cfg.trunk, run)
            log = git("log", f"--max-count={COMMITS_MAX + 1}", "--format=%H%x1f%P%x1f%an%x1f%ae%x1f%cn%x1f%ce%x1f%B%x1e", f"{base}..{tip}",
                      *([f"^{trunk}"] if trunk else []))
            records = [r.strip("\n") for r in (log.stdout or "").split("\x1e") if r.strip()]
            if log.returncode != 0 or tip == base or len(records) > COMMITS_MAX:
                raise Refused(f"the bundle holds {'over ' + str(COMMITS_MAX) if records else 'no'} commits after {base[:7]} "
                              f"that the host's origin/{self.cfg.trunk} lacks")
            self._checked(git, raw, base, tip, trunk, records)
            for record in records:
                self._commit(record, who)
            got = run(host_git(tree, hooks, "-c", "transfer.fsckObjects=true", "fetch", "--quiet", "--no-recurse-submodules", str(repo), INCOMING),
                      capture_output=True, text=True, encoding="utf-8", errors="replace", check=False, timeout=GIT_S)
            merged = run(host_git(tree, hooks, "merge", "--ff-only", "--quiet", tip),
                         capture_output=True, text=True, encoding="utf-8", errors="replace", check=False, timeout=GIT_S)
            if got.returncode != 0 or merged.returncode != 0 or dispatch_readback.head_of(tree, run) != tip:
                raise Refused(f"the host tree {tree} could not take the commits: {' '.join(((got.stderr or '') + (merged.stderr or '')).split())[:300]}")
            return tip
        finally:
            shutil.rmtree(scratch, ignore_errors=True)

    def _known(self) -> List[bytes]:
        """The values a branch's lines and a pull request's text must never hold: the job's secrets and the review account's token."""
        env = self.job.env or {}
        mine = [os.environ.get(TOKEN_VAR, ""), dispatch_env.host_token(self.cfg), dispatch_env.stored_review_token(), *dispatch_iso.job_secrets(self.cfg, self.job)]
        return dispatch_scrub.known_values(env, mine)

    def _checked(self, git: Callable, raw: Callable, base: str, tip: str, trunk: str, records: List[str]) -> None:
        """What the branch changes, read from the commits in the scratch repository and never from what the job says
        (ADR-0225): its net change from where it left the trunk (or, with no trunk, from `base`) refused for a workflow file,
        an unsafe path or an oversize change; then each commit of `records` (those the push publishes for the first time) read
        through `raw`, in bytes, for a secret in the lines it adds (for a merge, those that differ from every parent) or in its
        message. Each cause is named by path (and commit and line) and never by content; otherwise the guard paths the branch
        changes are kept in the record's `held`, which keeps its pull request out of the auto-arm."""
        policy = self.cfg.checked_writes
        merge = (git("merge-base", trunk, tip).stdout or "").strip() if trunk else ""
        since = merge if SHA.match(merge) else base
        try:
            found = dispatch_paths.changes(git, since, tip, policy.max_files)
            tree = dispatch_paths.tree_names(git, tip) if any(c.status == "A" for c in found) else []
            causes = dispatch_paths.refusals(found, policy, self.rec["item"], tree)
            leaks = [] if causes else dispatch_secrets.scan_commits(raw, _commits(records), self._known(), policy.secrets_allow)
        except dispatch_paths.PathsError as exc:
            raise Refused(str(exc)) from None
        if causes or leaks:
            shown = causes or [leak.said() for leak in leaks]
            more = f" and {len(shown) - 6} more" if len(shown) > 6 else ""
            fix = ("Take them out of the branch, commit that and ask again" if causes else
                   f"A new commit does not take a secret out: the commit that holds it is still pushed. Rewrite the commits after "
                   f"{base[:7]}, the head the runner already holds (git commit --amend, or git reset --soft {base[:7]} and commit "
                   "again), and ask again")
            raise Refused(f"the branch's changes are refused, and nothing of it was taken or pushed: {'; '.join(shown[:6])}{more}. {fix}")
        self.rec["held"] = dispatch_paths.held(found, policy)

    @staticmethod
    def _commit(record: str, who: Tuple[str, str]) -> None:
        parts = record.split("\x1f")
        if len(parts) != 7:
            raise Refused("a commit message holds a control character the runner does not take")
        sha, _, author, author_mail, committer, committer_mail, message = parts
        if (author, author_mail) != who or (committer, committer_mail) != who:
            raise Refused(f"commit {sha[:7]} is by {author} <{author_mail}> and committed by {committer} <{committer_mail}>, not by the "
                          f"owner {who[0]} <{who[1]}>: the clone's git carries the owner's name and email, so a commit made another way is not taken")
        found = prose_tells.check_message(message, git_comments=False)
        if found:
            shown = "; ".join(f"line {f.line} {f.rule}: {f.text.strip()[:60]}" for f in found[:3])
            raise Refused(f"commit {sha[:7]} holds {len(found)} text finding(s): {shown}")
