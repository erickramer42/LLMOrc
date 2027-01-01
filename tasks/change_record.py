"""A plain git project's change record, the local stand-in for a pull request (plain-git design item 2): one JSON file per change under <records>/changes/<project>/, written under the land queue's lock, numbered by a local counter, with an approval and a test result bound to a head and an append-only event list. LocalHub reads and writes it in the shape the dispatcher reads from dispatch_hub.Hub; change-show, change-approve and change-handoff are a person's commands. A sandboxed job's relay writes it (tasks/dispatch_relay.py), and nothing lands by itself: LocalHub.arm always refuses, and only a person's change-land (tasks/change_land.py) lands an approved record."""

import contextlib
import getpass
import json
import os
import re
import subprocess
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Iterator, List, Optional, Tuple

from tasks import code_host, dispatch_acts, job_guard, land_queue, stop_writes
from tasks.dispatch_hub import HubError, Pull, _comment_text, _pull_text
from tasks.projects import Project, load_project

STATES = ("draft", "open", "approved", "handed-off", "landed", "closed")
DRAFT, OPEN, APPROVED, HANDED_OFF, LANDED, CLOSED = STATES
LIVE = (DRAFT, OPEN, APPROVED, HANDED_OFF)
APPROVABLE = (DRAFT, OPEN)
HANDABLE = (DRAFT, OPEN, APPROVED)
PASSES = "passes"
RESULT_STATUSES = (PASSES, "fails", "error")
CONCLUSION = {PASSES: "SUCCESS", "fails": "FAILURE", "error": "ERROR"}
FINDING_OPEN, FINDING_RESOLVED = "open", "resolved"
FINDING_STATES = (FINDING_OPEN, FINDING_RESOLVED)
FULL_SHA = re.compile(r"[0-9a-f]{40}")
PROJECT_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")
COUNTER = "counter.json"
GIT_S = 60
CHECK_NAME = "local-ci"
COMMANDS = ("change-show", "change-approve", "change-handoff")
DISPATCH = "dispatch"


class RecordError(ValueError):
    """A change record that cannot be read, is of the wrong shape, or refuses the step asked of it; the message says why."""


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def folder(records: Path, project: str) -> Path:
    if not isinstance(project, str) or not PROJECT_NAME.fullmatch(project):
        raise RecordError(f"{project!r} is not a project name a records folder can be named by")
    return Path(records) / "changes" / project


def path(records: Path, project: str, number: int) -> Path:
    return folder(records, project) / f"{int(number)}.json"


def full_sha(value: object, what: str) -> str:
    """The value when it is a full 40-character lower-case commit id; RecordError otherwise, so a short or abbreviated id is
    never taken for the commit it may name."""
    if not isinstance(value, str) or not FULL_SHA.fullmatch(value):
        raise RecordError(f"{what} takes a full 40-character commit id, not {value!r}")
    return value


def _count(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value > 0


def check_state(rec: dict) -> None:
    if rec.get("state") not in STATES:
        raise RecordError(f"state {rec.get('state')!r} is not one of {', '.join(STATES)}")


def check_heads(rec: dict) -> None:
    for key in ("head", "tree", "base_sha"):
        full_sha(rec.get(key), key)
    for key in ("approval", "result"):
        bound = rec.get(key)
        if bound is None:
            continue
        if not isinstance(bound, dict):
            raise RecordError(f"{key} is not an object")
        full_sha(bound.get("head"), f"{key}.head")
    if rec.get("result") is not None:
        full_sha(rec["result"].get("tree"), "result.tree")
    landed = rec.get("landed")
    if landed is not None or rec.get("state") == LANDED:
        if not isinstance(landed, dict):
            raise RecordError("a landed record keeps no landed object")
        full_sha(landed.get("commit"), "landed.commit")
        full_sha(landed.get("trunk_was"), "landed.trunk_was")


def check_shape(rec: dict) -> None:
    if not _count(rec.get("number")):
        raise RecordError("number is not a positive whole number")
    for key in ("branch", "base"):
        if not isinstance(rec.get(key), str) or not rec[key]:
            raise RecordError(f"{key} names no branch")
    for key in ("title", "body", "item"):
        if not isinstance(rec.get(key), str):
            raise RecordError(f"{key} is not text")
    for key in ("findings", "events", "labels"):
        if not isinstance(rec.get(key), list):
            raise RecordError(f"{key} is not a list")
    if not all(isinstance(f, dict) for f in rec["findings"]) or not all(isinstance(e, dict) for e in rec["events"]):
        raise RecordError("a finding or an event is not an object")


CHECKS = (check_shape, check_state, check_heads)


def check(rec: object, where: str) -> dict:
    """The record when every check passes; RecordError naming the file otherwise, so a record of an unknown state, a head
    that is not a full commit id, or any other shape refuses every step and never reads as approved."""
    if not isinstance(rec, dict):
        raise RecordError(f"{where} does not hold a change record")
    for one in CHECKS:
        try:
            one(rec)
        except RecordError as exc:
            raise RecordError(f"{where}: {exc}; left as it is, and nothing reads it") from None
    return rec


def _load(where: Path) -> dict:
    try:
        text = where.read_text(encoding="utf-8")
    except FileNotFoundError:
        raise RecordError(f"no change record {where}") from None
    except OSError as exc:
        raise RecordError(f"{where} cannot be read ({exc}); nothing reads it") from None
    try:
        got = json.loads(text)
    except ValueError as exc:
        raise RecordError(f"{where} is unreadable ({exc}); left as it is, and nothing reads it") from None
    return check(got, str(where))


def read(records: Path, project: str, number: int) -> dict:
    return _load(path(records, project, number))


def _write(where: Path, data: dict) -> None:
    where.parent.mkdir(parents=True, exist_ok=True)
    part = where.with_name(f"{where.stem}.{os.getpid()}.tmp")
    part.write_text(json.dumps(data, indent=1, ensure_ascii=False), encoding="utf-8")
    os.replace(part, where)


@contextlib.contextmanager
def locked(records: Path, project: str) -> Iterator[None]:
    """The project's change folder under the land queue's lock (land_queue.locked), across a read and its write."""
    where = folder(records, project)
    where.mkdir(parents=True, exist_ok=True)
    with land_queue.locked(where):
        yield


def _event(rec: dict, kind: str, by: str, **extra) -> None:
    """Appends an event under the record's head at the time; events are never edited or dropped."""
    rec["events"].append({"at": _now(), "kind": kind, "head": rec["head"], "by": by, **extra})


def numbers(records: Path, project: str) -> List[int]:
    where = folder(records, project)
    if not where.is_dir():
        return []
    return sorted(int(p.stem) for p in where.glob("*.json") if p.stem.isdigit())


def _next_number(records: Path, project: str) -> int:
    """The next local number: past the counter and past every record on disk, so a lost counter never reuses a number.
    RecordError for a counter that cannot be read."""
    where = folder(records, project) / COUNTER
    try:
        counted = json.loads(where.read_text(encoding="utf-8"))["next"]
    except FileNotFoundError:
        counted = 1
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise RecordError(f"{where} is unreadable ({type(exc).__name__}); no number is given out") from None
    if not _count(counted):
        raise RecordError(f"{where} holds no next number; no number is given out")
    return max([counted] + [n + 1 for n in numbers(records, project)])


def create(records: Path, project: str, branch: str, base: str, base_sha: str, head: str, tree: str, title: str, body: str,
           labels: Tuple[str, ...] = (), item: str = "", safety: bool = False, held: bool = False, by: str = DISPATCH) -> dict:
    """A new draft record under the next local number; it never writes over a record already there."""
    with locked(records, project):
        number = _next_number(records, project)
        where = path(records, project, number)
        if where.exists():
            raise RecordError(f"{where} is already there; nothing was written")
        rec = {"number": number, "branch": branch, "base": base, "base_sha": base_sha, "head": head, "tree": tree,
               "title": title, "body": body, "item": item, "safety": bool(safety), "held": bool(held),
               "labels": list(labels), "findings": [], "result": None, "approval": None, "state": DRAFT, "events": []}
        _event(rec, "create", by)
        check(rec, str(where))
        _write(where, rec)
        _write(folder(records, project) / COUNTER, {"next": number + 1})
    return rec


def update(records: Path, project: str, number: int, change: Callable[[dict], None]) -> dict:
    """Reads the record, applies change and writes it back, all under the lock; a record that fails its checks before or
    after the change is left as it is."""
    with locked(records, project):
        where = path(records, project, number)
        rec = _load(where)
        change(rec)
        check(rec, str(where))
        _write(where, rec)
    return rec


def _void(rec: dict, by: str, why: str) -> None:
    """Drops the approval and the result, each kept in the events under the head it was given at, and takes an approved or
    handed-off record back to open."""
    if rec.get("approval") is not None:
        _event(rec, "approval-void", by, why=why, approval=rec["approval"])
        rec["approval"] = None
    if rec.get("result") is not None:
        _event(rec, "result-void", by, why=why, result=rec["result"])
        rec["result"] = None
    if rec["state"] in (APPROVED, HANDED_OFF):
        rec["state"] = OPEN


def set_head(records: Path, project: str, number: int, head: str, tree: str, by: str = DISPATCH) -> dict:
    """Moves the record to a new head of its branch: the approval and the test result of the old head are voided (and kept
    in the events under it). The same head again changes nothing; a landed or closed record takes no new head."""
    full_sha(head, "head")
    full_sha(tree, "tree")

    def change(rec: dict) -> None:
        if rec["head"] == head:
            if rec["tree"] != tree:
                raise RecordError(f"head {head} is on record with tree {rec['tree']}, not {tree}")
            return
        if rec["state"] not in LIVE:
            raise RecordError(f"change {number} is {rec['state']}; it takes no new head")
        _void(rec, by, f"new head {head}")
        old = rec["head"]
        rec["head"], rec["tree"] = head, tree
        _event(rec, "head", by, old=old, tree=tree)
    return update(records, project, number, change)


def record_result(records: Path, project: str, number: int, result: dict, by: str = DISPATCH) -> dict:
    """Keeps a test result as the record's result, bound to the head and tree it names (only one at the record's own head
    and tree counts: passing_at)."""
    full_sha(result.get("head"), "result head")
    full_sha(result.get("tree"), "result tree")

    def change(rec: dict) -> None:
        if rec["state"] not in LIVE:
            raise RecordError(f"change {number} is {rec['state']}; it takes no result")
        rec["result"] = dict(result)
        _event(rec, "result", by, result=rec["result"])
    return update(records, project, number, change)


def add_finding(records: Path, project: str, number: int, source: str, head: str, text: str) -> dict:
    full_sha(head, "finding head")

    def change(rec: dict) -> None:
        finding = {"source": source, "head": head, "text": text, "state": FINDING_OPEN, "at": _now()}
        rec["findings"].append(finding)
        _event(rec, "finding", source, finding=finding)
    return update(records, project, number, change)


def settle_finding(records: Path, project: str, number: int, index: int, state: str, by: str) -> dict:
    if state not in FINDING_STATES:
        raise RecordError(f"a finding's state is one of {', '.join(FINDING_STATES)}")

    def change(rec: dict) -> None:
        if not 0 <= index < len(rec["findings"]):
            raise RecordError(f"change {number} has no finding {index}")
        rec["findings"][index]["state"] = state
        _event(rec, "finding-" + state, by, finding=index)
    return update(records, project, number, change)


def open_at(rec: dict, head: str) -> List[dict]:
    """The findings at the head not resolved; a finding of any other state counts as open."""
    return [f for f in rec["findings"] if f.get("head") == head and f.get("state") != FINDING_RESOLVED]


def passing_at(rec: dict, head: str) -> bool:
    """Whether the record's result passes at exactly the head and the record's tree."""
    result = rec.get("result")
    return (isinstance(result, dict) and result.get("status") == PASSES and result.get("head") == head == rec["head"]
            and result.get("tree") == rec["tree"])


def approved_at(rec: dict, head: str) -> bool:
    """Whether the record is approved at exactly the head; any other state, or an approval at another head, is not."""
    approval = rec.get("approval")
    return rec["state"] == APPROVED and isinstance(approval, dict) and approval.get("head") == head == rec["head"]


def _git(root: Path, run: Callable, *args: str) -> Optional[str]:
    try:
        out = run(["git", "-C", str(root), *args], capture_output=True, text=True, encoding="utf-8", check=False, timeout=GIT_S)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return out.stdout or "" if out.returncode == 0 else None


def remote_head(root: Path, branch: str, run: Callable = subprocess.run) -> str:
    """origin's head of the branch by one bounded ls-remote; empty when it cannot be read, is missing or is not one full id."""
    out = _git(root, run, "ls-remote", "origin", f"refs/heads/{branch}")
    lines = [ln.split() for ln in (out or "").splitlines() if ln.strip()]
    if len(lines) != 1 or len(lines[0]) != 2 or lines[0][1] != f"refs/heads/{branch}" or not FULL_SHA.fullmatch(lines[0][0]):
        return ""
    return lines[0][0]


def tree_of(root: Path, head: str, run: Callable = subprocess.run) -> str:
    """The tree of the commit in the project's clone; empty when the clone does not hold it."""
    out = _git(root, run, "rev-parse", "--verify", "--quiet", f"{head}^{{tree}}")
    tree = (out or "").strip()
    return tree if FULL_SHA.fullmatch(tree) else ""


def gate_head(rec: dict, head: str, remote: str, tree: str) -> Optional[str]:
    if rec["head"] != head:
        return f"the record's head is {rec['head']}, not {head}"
    return None


def gate_remote(rec: dict, head: str, remote: str, tree: str) -> Optional[str]:
    if remote != head:
        return (f"origin's {rec['branch']} is at {remote}, not {head}" if remote
                else f"origin's {rec['branch']} could not be read as one commit")
    return None


def gate_tree(rec: dict, head: str, remote: str, tree: str) -> Optional[str]:
    if tree != rec["tree"]:
        return (f"the clone reads the tree of {head} as {tree}, not the record's {rec['tree']}" if tree
                else f"the clone does not hold {head}: fetch origin's {rec['branch']} and run it again")
    return None


def gate_result(rec: dict, head: str, remote: str, tree: str) -> Optional[str]:
    result = rec.get("result")
    if result is None:
        return f"no test result at {head}"
    if result.get("status") != PASSES:
        return f"the test result at {result.get('head')} is {result.get('status')!r}, not {PASSES}"
    return None


def gate_result_head(rec: dict, head: str, remote: str, tree: str) -> Optional[str]:
    result = rec.get("result") or {}
    if result.get("head") != head:
        return f"the passing result is at {result.get('head')}, not {head}"
    return None


def gate_result_tree(rec: dict, head: str, remote: str, tree: str) -> Optional[str]:
    result = rec.get("result") or {}
    if result.get("tree") != rec["tree"]:
        return f"the passing result ran tree {result.get('tree')}, not the record's {rec['tree']}"
    return None


def gate_findings(rec: dict, head: str, remote: str, tree: str) -> Optional[str]:
    found = open_at(rec, head)
    if found:
        return f"{len(found)} finding(s) open at {head}: " + "; ".join(str(f.get("text"))[:120] for f in found[:3])
    return None


GATES = (gate_head, gate_remote, gate_tree, gate_result, gate_result_head, gate_result_tree, gate_findings)


def refusal(rec: dict, head: str, remote: str, tree: str) -> Optional[str]:
    """Why the record may not leave the tool at the head, or None when the record's head, origin's branch, the clone's
    tree and a passing result's head and tree all match and no finding is open there."""
    for gate in GATES:
        why = gate(rec, head, remote, tree)
        if why:
            return why
    return None


def _git_project(proj: Project, what: str) -> None:
    if proj.host.kind != "git":
        raise RecordError(f"{what}: project {proj.name} is a {proj.host.kind} project; its changes are pull requests on its host")


def _person() -> str:
    try:
        return getpass.getuser()
    except (OSError, KeyError, ImportError):
        return "person"


def _decide(records: Path, proj: Project, number: int, head: str, allowed: Tuple[str, ...], to: str, kind: str,
            run: Callable) -> dict:
    full_sha(head, "--head")
    by = _person()

    def change(rec: dict) -> None:
        if rec["state"] not in allowed:
            raise RecordError(f"change {number} is {rec['state']}; {kind} takes one that is {' or '.join(allowed)}")
        why = refusal(rec, head, remote_head(proj.root, rec["branch"], run), tree_of(proj.root, head, run))
        if why:
            raise RecordError(f"change {number} is not {to} at {head}: {why}")
        if to == APPROVED:
            rec["approval"] = {"head": head, "by": by, "at": _now()}
        rec["state"] = to
        _event(rec, kind, by)
    return update(records, proj.name, number, change)


def approve(records: Path, proj: Project, number: int, head: str, run: Callable = subprocess.run) -> dict:
    """A person's approval of the change at the full commit id head; refused for a dispatcher job (job_guard), and unless
    refusal finds nothing at that head."""
    job_guard.refuse("a change approval")
    _git_project(proj, "change-approve")
    return _decide(records, proj, number, head, APPROVABLE, APPROVED, "approve", run)


def handoff(records: Path, proj: Project, number: int, head: str, run: Callable = subprocess.run) -> Tuple[dict, str]:
    """A person's hand-off of the change at the full commit id head to the project's review host, on the same checks as an
    approval, for a project whose host block lands by hand-off; the record and the text of the next step. It pushes nothing."""
    job_guard.refuse("a change hand-off")
    _git_project(proj, "change-handoff")
    if proj.host.land != code_host.HANDOFF:
        raise RecordError(f"change-handoff: project {proj.name} lands by {proj.host.land!r}, not {code_host.HANDOFF}")
    rec = _decide(records, proj, number, head, HANDABLE, HANDED_OFF, "handoff", run)
    where = proj.host.review_host or "the review host"
    text = "\n".join([
        f"change {number} is handed off; this tool pushed nothing.",
        f"branch: {rec['branch']}",
        f"sha: {rec['head']}",
        f"review host: {where}",
        f"next: push exactly that commit to {where} for {rec['base']} yourself (on Gerrit, for example, "
        f"git push <review remote> {rec['head']}:refs/for/{rec['base']}), then follow the review there.",
    ])
    return rec, text


def show(records: Path, proj: Project, number: int, run: Callable = subprocess.run) -> str:
    """The record and its diff stat; the full diff is written beside it as <number>.md for reading in an editor."""
    rec = read(records, proj.name, number)
    span = f"{rec['base_sha']}...{rec['head']}"
    stat = _git(proj.root, run, "diff", "--stat", span)
    diff = _git(proj.root, run, "diff", span)
    note = folder(records, proj.name) / f"{int(number)}.md"
    if diff is not None:
        note.write_text(f"# change {number}: {rec['title']}\n\n{rec['branch']} at {rec['head']}\n\n```diff\n{diff}```\n",
                        encoding="utf-8")
    lines = [json.dumps(rec, indent=1, ensure_ascii=False), "",
             stat.rstrip() if stat is not None else f"git diff --stat {span} failed: fetch origin's {rec['branch']}",
             f"full diff: {note}" if diff is not None else "no full diff written"]
    return "\n".join(lines)


def add_parser(sub) -> None:
    for name, what in (("change-show", "Print a plain git project's change record and its diff stat"),
                       ("change-approve", "Approve a plain git project's change at the full commit id it was tested at"),
                       ("change-handoff", "Hand a plain git project's change off to its review host at the full commit id "
                                          "it was tested at; prints the next step and pushes nothing")):
        p = sub.add_parser(name, help=what)
        p.add_argument("--project", required=True)
        p.add_argument("--number", type=int, required=True)
        if name != "change-show":
            p.add_argument("--head", required=True, help="the full 40-character commit id")


def command(board, args, run: Callable = subprocess.run) -> int:
    """change-show, change-approve or change-handoff; 1 with the reason for a refusal."""
    records = board.dir.parent
    try:
        proj = load_project(args.project, board.projects_file)
        if args.command == "change-show":
            print(show(records, proj, args.number, run))
        elif args.command == "change-approve":
            rec = approve(records, proj, args.number, args.head, run)
            print(f"change {rec['number']} approved at {rec['head']}")
        else:
            print(handoff(records, proj, args.number, args.head, run)[1])
    except (RecordError, job_guard.JobRefused, ValueError, OSError) as exc:
        print(f"refused: {exc}")
        return 1
    return 0


def _as_host_state(state: str) -> str:
    return "MERGED" if state == LANDED else "CLOSED" if state == CLOSED else "OPEN"


class LocalHub:
    """The dispatch_hub.Hub methods the dispatcher calls, over a plain git project's change records and its clone, returning
    the same Pull shape. Every unreadable record or git read raises HubError rather than reading as none; arm always refuses,
    since only a person's change-land lands a change."""

    def __init__(self, records: Path, project: str, root: Path, acts: Optional[Path] = None, run: Callable = subprocess.run):
        self.records, self.project, self.root, self.acts, self._run = Path(records), project, Path(root), acts, run
        folder(self.records, project)
        if acts is not None:
            with contextlib.suppress(OSError):
                dispatch_acts.begin(acts)

    def _can_note(self, action: str) -> None:
        if self.acts is None:
            raise HubError(f"dispatch {action}: no dispatcher state folder is set to record it in, so it is not taken")

    def _note(self, number: int, action: str, head: Optional[str] = None) -> None:
        try:
            dispatch_acts.record(self.acts, number, head, action)
        except OSError as exc:
            raise HubError(f"dispatch {action} on #{number}: the dispatcher's action record could not be written: {exc}") from None

    def _read(self, number: int) -> dict:
        try:
            return read(self.records, self.project, number)
        except RecordError as exc:
            raise HubError(str(exc)) from None

    def _update(self, number: int, change: Callable[[dict], None]) -> dict:
        try:
            return update(self.records, self.project, number, change)
        except RecordError as exc:
            raise HubError(str(exc)) from None

    def _all(self) -> List[dict]:
        return [self._read(n) for n in numbers(self.records, self.project)]

    def _files(self, rec: dict) -> List[str]:
        out = _git(self.root, self._run, "diff", "--name-only", f"{rec['base_sha']}...{rec['head']}")
        if out is None:
            raise HubError(f"change {rec['number']}: git cannot list its changed files, so the safety globs cannot read them: "
                           f"fetch origin's {rec['branch']}")
        return [ln for ln in out.splitlines() if ln.strip()]

    def _synced(self, number: int) -> dict:
        """The record at origin's head of its branch: a new head there voids the approval and the result (set_head)."""
        rec = self._read(number)
        if rec["state"] not in LIVE:
            return rec
        remote = remote_head(self.root, rec["branch"], self._run)
        if not remote:
            raise HubError(f"change {number}: origin's {rec['branch']} could not be read as one commit")
        if remote == rec["head"]:
            return rec
        tree = tree_of(self.root, remote, self._run)
        if not tree:
            raise HubError(f"change {number}: origin's {rec['branch']} is at {remote}, which the clone does not hold: fetch it")
        try:
            return set_head(self.records, self.project, number, remote, tree)
        except RecordError as exc:
            raise HubError(str(exc)) from None

    def _rollup(self, rec: dict) -> List[dict]:
        result = rec.get("result")
        if not isinstance(result, dict) or result.get("head") != rec["head"] or result.get("tree") != rec["tree"]:
            return []
        conclusion = CONCLUSION.get(result.get("status"))
        if conclusion is None:
            return [{"name": CHECK_NAME, "status": "QUEUED", "conclusion": None}]
        return [{"name": CHECK_NAME, "status": "COMPLETED", "conclusion": conclusion}]

    def pull(self, rec: dict) -> Pull:
        return Pull(number=rec["number"], state=_as_host_state(rec["state"]), draft=rec["state"] == DRAFT, head=rec["head"],
                    branch=rec["branch"], files=self._files(rec), labels=list(rec["labels"]), body=rec["body"], armed=False,
                    armed_by=None, armed_at=None, mergeable="UNKNOWN",
                    review="APPROVED" if approved_at(rec, rec["head"]) else "", rollup=self._rollup(rec), author=None,
                    merge_state="UNKNOWN", base=rec["base"])

    def view(self, number: int) -> Pull:
        return self.pull(self._synced(number))

    def state(self, number: int) -> str:
        return _as_host_state(self._read(number)["state"]).lower()

    def merge_sha(self, number: int) -> str:
        """The commit change-land put on the trunk (tasks/change_land.py); HubError for a change not landed."""
        rec = self._read(number)
        if rec["state"] != LANDED:
            raise HubError(f"change {number} is {rec['state']}, not landed, so it has no merge commit")
        return rec["landed"]["commit"]

    def for_branch(self, branch: str) -> List[int]:
        return [r["number"] for r in self._all() if r["branch"] == branch and r["state"] in LIVE]

    def open_pulls(self, base: Optional[str] = None) -> List[dict]:
        return [{"number": r["number"], "branch": r["branch"], "files": self._files(r)}
                for r in self._all() if r["state"] in LIVE and (base is None or r["base"] == base)]

    def own(self) -> List[dict]:
        if self.acts is None:
            raise HubError("no dispatcher state folder is set, so its own change actions cannot be told from a person's")
        try:
            return dispatch_acts.read(self.acts)
        except FileNotFoundError:
            raise HubError(f"the dispatcher's action record {dispatch_acts.path(self.acts)} is missing") from None
        except OSError as exc:
            raise HubError(f"the dispatcher's action record: {exc}") from None

    def readied_by(self, number: int) -> List[Tuple[str, Optional[str]]]:
        return [(e["by"], e.get("at")) for e in self._read(number)["events"] if e.get("kind") == "ready"]

    def person_reviews(self, number: int, login: str, head: str) -> List[dict]:
        rec = self._read(number)
        return [{"id": f"{number}-{i}", "state": "CHANGES_REQUESTED", "body": str(f.get("text") or ""), "at": f.get("at"),
                 "comments": []}
                for i, f in enumerate(rec["findings"])
                if f.get("source") == login and f in open_at(rec, head)]

    def change_heads(self, number: int) -> List[str]:
        rec = self._read(number)
        return list(dict.fromkeys(f["head"] for f in rec["findings"] if f in open_at(rec, f.get("head"))))

    def commits(self, number: int) -> List[Tuple[str, str]]:
        rec = self._read(number)
        out = _git(self.root, self._run, "log", "--reverse", "--format=%H %cI", f"{rec['base_sha']}..{rec['head']}")
        if out is None:
            raise HubError(f"change {number}: git cannot list its commits: fetch origin's {rec['branch']}")
        return [tuple(ln.split(" ", 1)) for ln in out.splitlines() if ln.strip()]

    def arm(self, number: int, method: str = "merge", head: Optional[str] = None) -> None:
        raise HubError(f"change {number}: a plain git project's change is never armed; a person lands it with change-land")

    def disarm(self, number: int) -> None:
        """Nothing is ever armed here, so there is nothing to turn off."""

    def _write_step(self, number: int, action: str, site: str, change: Callable[[dict], None]) -> dict:
        stop_writes.check(site, project=self.project)
        self._can_note(action)
        rec = self._update(number, change)
        self._note(number, action, rec["head"])
        return rec

    def draft(self, number: int) -> None:
        def change(rec: dict) -> None:
            if rec["state"] not in (OPEN, APPROVED):
                raise RecordError(f"change {number} is {rec['state']}; only an open one goes back to draft")
            _void(rec, DISPATCH, "back to draft")
            rec["state"] = DRAFT
            _event(rec, "draft", DISPATCH)
        self._write_step(number, dispatch_acts.EDIT, "dispatch draft", change)

    def create(self, branch: str, title: str, body: str, base: str, labels: List[str]) -> int:
        _pull_text(f"the change record for {branch}", title, body)
        stop_writes.check("dispatch create", project=self.project)
        self._can_note(dispatch_acts.CREATE)
        head, base_sha = remote_head(self.root, branch, self._run), remote_head(self.root, base, self._run)
        if not head or not base_sha:
            raise HubError(f"origin's {branch if not head else base} could not be read as one commit; no record was written")
        tree = tree_of(self.root, head, self._run)
        if not tree:
            raise HubError(f"the clone does not hold {head}, origin's {branch}: fetch it; no record was written")
        try:
            rec = create(self.records, self.project, branch, base, base_sha, head, tree, title, body, tuple(labels))
        except RecordError as exc:
            raise HubError(str(exc)) from None
        self._note(rec["number"], dispatch_acts.CREATE, head)
        return rec["number"]

    def close(self, number: int, comment: str) -> None:
        _comment_text(f"the comment closing change {number}", comment)

        def change(rec: dict) -> None:
            if rec["state"] == LANDED:
                raise RecordError(f"change {number} is landed; it is not closed")
            rec["state"] = CLOSED
            _event(rec, "close", DISPATCH, comment=comment)
        self._write_step(number, dispatch_acts.CLOSE, "dispatch close", change)

    def label(self, number: int, name: str) -> None:
        def change(rec: dict) -> None:
            if name not in rec["labels"]:
                rec["labels"].append(name)
            _event(rec, "label", DISPATCH, label=name)
        self._write_step(number, dispatch_acts.LABEL, "dispatch label", change)

    def edit_text(self, number: int, title: str, body: str) -> None:
        _pull_text(f"the text of change {number}", title, body)

        def change(rec: dict) -> None:
            rec["title"], rec["body"] = title, body
            _event(rec, "edit", DISPATCH, title=title)
        self._write_step(number, dispatch_acts.EDIT, "dispatch edit text", change)

    def edit_body(self, number: int, body: str) -> None:
        _pull_text(f"the body of change {number}", None, body)

        def change(rec: dict) -> None:
            rec["body"] = body
            _event(rec, "edit", DISPATCH)
        self._write_step(number, dispatch_acts.EDIT, "dispatch edit body", change)

    def set_base(self, number: int, base: str) -> None:
        """Retargets the change: the approval and the result, read against the old base, are voided."""
        base_sha = remote_head(self.root, base, self._run)
        if not base_sha:
            raise HubError(f"origin's {base} could not be read as one commit; change {number} keeps its base")

        def change(rec: dict) -> None:
            if rec["state"] not in LIVE:
                raise RecordError(f"change {number} is {rec['state']}; it takes no new base")
            _void(rec, DISPATCH, f"new base {base}")
            old = rec["base"]
            rec["base"], rec["base_sha"] = base, base_sha
            _event(rec, "base", DISPATCH, old=old, base_sha=base_sha)
        self._write_step(number, dispatch_acts.EDIT, "dispatch set base", change)
