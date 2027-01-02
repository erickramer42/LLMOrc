"""The pre-read of a job pull request by the project's pre_read model while its CI runs, its findings sent as one fix note, or on a safety job to report_to alone (ADR-0143)."""

import functools
import json
import os
import re
import subprocess
import time
from datetime import datetime
from pathlib import Path
from typing import Callable, List, Optional, Tuple

from tasks import (
    client_adapter,
    dispatch_env,
    dispatch_push_read,
    dispatch_saver,
    dispatch_state,
    dispatch_usage,
    routes,
)
from tasks.dispatch_config import Config, DispatchError, PreRead
from tasks.dispatch_hub import HubError

BY = "pre-read"
FOLDER = "pre_reads"
MAX_FINDINGS = 10
DIFF_CHARS = 120000
READ_TOOLS = ("Read", "Glob", "Grep")
NO_TOOLS = ("Bash", "PowerShell", "Edit", "Write", "NotebookEdit", "WebFetch", "WebSearch", "Agent", "Task")
OPEN = ("draft", "ready", "held", "armed", "merge-ready")
CLEAN, FINDINGS, FAILED, SKIPPED, UNAVAILABLE = "clean", "findings", "failed", "skipped", "unavailable"
BLOCKER, CONCERN = "blocker", "concern"
BRIEF = """\
You read pull request #{pr} (branch {branch} at {head}) while its CI runs, before a person's hand check.
Hand-check the diff against the task: read the changed code and every changed doc claim against the code.
You are in the pull request's worktree with read-only tools (Read, Glob, Grep).
Report the defects this change brings in and each changed doc claim the code does not bear out, the most serious first,
at most {most}. Leave out style, taste and lines the change did not touch.
Each finding names the file (its path from the worktree root), the line as the file stands at this head, the problem in a
sentence, and the fix.{severity}
Answer with one JSON object and nothing else: {{"findings": [{{"file": "path/to/file.py", "line": 12, "problem": "...",
"fix": "..."{severity_json}}}]}}, an empty list when you find nothing.
{web}
Task:
{task}

Diff against {trunk}:
{diff}"""
SEVERITY = """
Give each finding its severity: "blocker" when it holds against the code and, shipped, gives a wrong result, loses data,
breaks a build or a test, or is a changed doc claim the code contradicts; else "concern"."""
SEVERITY_JSON = ', "severity": "blocker"'
PUSH_LEAD = "You read the committed diff of branch {branch} at {head} before its first push, before a person's hand check."
Client = Callable[[List[str], str, Path, float], dict]


def run_dir(cfg: Config, pr: int, head: str) -> Path:
    """The read's run folder, which holds its settings and deny files: one per pull request and head (a before-push read,
    with no pull request yet, under `before-push`)."""
    return cfg.state_dir / FOLDER / (f"pr-{pr}" if pr else "before-push") / f"{head[:12]}.run"


def argv(cfg: Config, pre: PreRead, settings: Path, effort: str = "", tree: Optional[Path] = None) -> List[str]:
    """The headless client's command line (tasks/client_adapter.py): JSON out, only the read tools allowed and the rest
    denied, pre_read's spend cap, and the settings file whose hook refuses a Read, Glob or Grep outside the client's working
    folder, the worktree. `effort` is the saver's, when it names one (no effort flag otherwise). RouteRefused when the
    project's routes block does not list the model on the client (tasks/routes.py), read with the settings files of
    `tree`, the worktree, when given."""
    routes.client_send(cfg, pre.model, read=True, tree=tree)
    return client_adapter.of(cfg).read_argv(cfg.client, pre.model, READ_TOOLS, NO_TOOLS, pre.max_cost_usd,
                                            (cfg.settings_flag, settings), effort)


def settings_of(cfg: Config, pr: int, head: str, run: Callable) -> Path:
    """The read's settings file, written into its run folder (dispatch_env.read_settings); DispatchError when there is no
    settings flag to pass it with, so no read runs unconfined."""
    if not cfg.settings_flag:
        raise DispatchError("dispatch.settings_flag is not set: the pre-read passes its Read confinement hook with it")
    try:
        return dispatch_env.read_settings(cfg, run_dir(cfg, pr, head), run)
    except dispatch_env.EnvError as exc:
        raise DispatchError(str(exc)) from None


def run_client(cfg: Config, cmd: List[str], prompt: str, tree: Path, timeout_s: float) -> dict:
    """The client's JSON object for one read in the worktree, the prompt on stdin; raises on a timeout or output that is not JSON."""
    return client_adapter.of(cfg).run_read(cmd, prompt, tree, timeout_s)


def reader(cfg: Config, client: Optional[Callable] = None) -> Callable:
    """The runner of a read: the given `client` (cmd, prompt, tree, timeout_s) when there is one, else run_client for the project's adapter."""
    return client or functools.partial(run_client, cfg)


def answer(text: str) -> object:
    """The JSON of the answer, a fenced block or JSON with words around it taken too; None when there is none."""
    st = text.strip()
    if st.startswith("```") and st.endswith("```") and "\n" in st:
        st = st[st.index("\n") + 1:-3].strip()
    try:
        return json.loads(st)
    except ValueError:
        m = re.search(r"\{.*\}", st, re.S)
        return json.loads(m.group(0)) if m else None


def parse(text: str) -> list:
    """The findings list of the answer; ValueError when there is none."""
    obj = answer(text)
    if not isinstance(obj, dict) or not isinstance(obj.get("findings"), list):
        raise ValueError(f"no findings object: {text[:200]!r}")
    return obj["findings"]


def _lines(tree: Path, name: str) -> Optional[Tuple[str, int]]:
    """The finding's file as a path from the worktree root and its line count, or None when it is not a file in the tree."""
    try:
        root = tree.resolve()
        path = (root / name.replace("\\", "/").lstrip("/")).resolve()
        rel = path.relative_to(root).as_posix()
        return rel, len(path.read_text(encoding="utf-8", errors="replace").splitlines())
    except (OSError, ValueError):
        return None


def checked(found: list, tree: Path) -> Tuple[List[dict], int]:
    """The findings that name a file in the worktree, a line inside it, a problem and a fix, the first MAX_FINDINGS of them,
    each a blocker unless the read called it a concern (a read from before the severity is all blockers); and how many were
    dropped."""
    keep: List[dict] = []
    for f in found:
        f = f if isinstance(f, dict) else {}
        name, line, problem, fix = f.get("file"), f.get("line"), f.get("problem"), f.get("fix")
        if not (isinstance(name, str) and isinstance(line, int) and not isinstance(line, bool) and line >= 1
                and isinstance(problem, str) and problem.strip() and isinstance(fix, str) and fix.strip()):
            continue
        at = _lines(tree, name)
        if at is None or line > at[1]:
            continue
        keep.append({"file": at[0], "line": line, "problem": " ".join(problem.split()), "fix": " ".join(fix.split()),
                     "severity": CONCERN if f.get("severity") == CONCERN else BLOCKER})
    return keep[:MAX_FINDINGS], len(found) - len(keep[:MAX_FINDINGS])


def note(found: List[dict], model: str, head: str) -> str:
    """The fix note: a head line, then a line per finding while the note stays within `dispatch fix --note`'s limit.
    brief_pr is imported here, not at the top: through tasks.board it brings llmorch.anchor into the MCP server's imports,
    which main_pull.RESTART_FILES does not list."""
    from agent_tools import brief_pr
    out = [f"A {model} read of this pull request at {head[:7]}, made while its CI ran, names {len(found)} finding(s). Check each "
            "against the code, fix the ones that hold, and say in the pull request body which you left and why."]
    for i, f in enumerate(found, 1):
        line = f"{i}. {f['file']}:{f['line']}: {f['problem']} Fix: {f['fix']}"
        room = brief_pr.NOTE_LIMIT - len("\n".join(out)) - 1
        if len(line) > room:
            if i == 1:
                out.append(line[:room])
            break
        out.append(line)
    return "\n".join(out)


def _git(run: Callable, tree: Path, *args: str) -> Optional[str]:
    out = run(["git", "-C", str(tree), *args], capture_output=True, text=True, encoding="utf-8", check=False)
    return (out.stdout or "") if out.returncode == 0 else None


def read(cfg: Config, rec: dict, pr: Optional[int], head: str, tree: Path, run: Callable = subprocess.run,
         client: Optional[Client] = None, web: str = "", before: Optional[dict] = None, before_push: bool = False,
         limit_s: Optional[float] = None) -> dict:
    """One read of the pull request at `head` in the job's worktree: the record kept under the job record's `pre_read`;
    `web` is the round's web-use line (dispatch_web.line), said in the brief before the task when the job used the web.
    `before` is the round's before-push read (dispatch_push_read): when it ran (clean or with findings) on a diff
    byte-identical to this head's, no client runs: the read is skipped, or, when that read named blockers, which the job
    then pushed unchanged, they are this head's findings. With `before_push` it is that read, of the committed diff before
    the first push (no pull request yet, PUSH_LEAD its first line), the diff's hash kept in `diff_sha`. `limit_s` caps the
    client's time below pre_read's timeout_min."""
    pre = cfg.pre_read or PreRead()
    saved_model, effort = dispatch_saver.step(cfg, bool(rec.get("safety")))
    pre = pre._replace(model=saved_model or pre.model)
    out = {"model": pre.model, "pr": pr, "head": head, "at": dispatch_state.stamp(), "findings": [], "dropped": 0,
           "cost": 0.0, "secs": 0.0}
    if (_git(run, tree, "rev-parse", "HEAD") or "").strip() != head:
        return {**out, "state": SKIPPED, "note": f"skipped: the worktree is not at the pushed head {head[:7]}"}
    diff = _git(run, tree, "diff", "--no-color", f"origin/{cfg.trunk}...HEAD")
    if not (diff or "").strip():
        return {**out, "state": SKIPPED, "note": f"skipped: no diff against origin/{cfg.trunk} could be read"}
    sha = dispatch_push_read.diff_sha(diff)
    if (before and before.get("state") in (CLEAN, FINDINGS) and before.get("diff_sha") == sha
            and not before_push):
        same = (f"the diff at {head[:7]} is byte-identical to the one read before the first push at "
                f"{str(before.get('head'))[:7]}")
        held = [f for f in before.get("findings") or [] if f.get("severity") != CONCERN]
        out = {**out, "before_push": before.get("head")}
        if held:
            return {**out, "model": before.get("model") or pre.model, "state": FINDINGS, "findings": held,
                    "note": f"{len(held)} blocker(s) carried, for a fix note: {same}"}
        return {**out, "state": SKIPPED, "note": f"skipped: {same}"}
    if before_push:
        out["diff_sha"] = sha
    if len(diff) > DIFF_CHARS:
        diff = diff[:DIFF_CHARS] + "\n[the diff is cut here: read the rest of the changed files in the worktree]\n"
    prompt = BRIEF.format(pr=pr, branch=rec.get("branch"), head=head, most=MAX_FINDINGS, task=rec.get("text") or "",
                          trunk=cfg.trunk, diff=diff, web=f"\n{web}\n" if web else "",
                          severity=SEVERITY if cfg.one_list else "", severity_json=SEVERITY_JSON if cfg.one_list else "")
    if before_push:
        prompt = PUSH_LEAD.format(branch=rec.get("branch"), head=head) + prompt[prompt.index("\n"):]
    refused = routes.client_refused(cfg, pre.model, read=True, tree=tree)
    if refused:
        return {**out, "state": FAILED, "note": f"failed: {refused}"}
    try:
        settings = settings_of(cfg, pr, head, run)
    except (DispatchError, OSError) as exc:
        return {**out, "state": FAILED, "note": f"failed: {' '.join(str(exc).split())[:200]}"}
    started, cost, adapter = time.monotonic(), 0.0, client_adapter.of(cfg)
    timeout_s = pre.timeout_min * 60.0 if limit_s is None else min(pre.timeout_min * 60.0, limit_s)
    try:
        obj = reader(cfg, client)(argv(cfg, pre, settings, effort, tree), prompt, tree, timeout_s)
        cost = adapter.cost(obj)
        if not adapter.succeeded(obj):
            gone = adapter.result_outage(obj)
            if gone:
                first = dispatch_usage.backoff(0) + datetime.now().astimezone()
                return {**out, "state": UNAVAILABLE, "outage": gone.kind, "cost": round(cost, 4),
                        "secs": round(time.monotonic() - started, 1), "tries": 0, "next": dispatch_usage._iso(first),
                        "note": f"unavailable: the client's {gone.kind} error ({gone.text}); the read has not run, so the pull "
                                "request is held and never counts as clean"}
            raise ValueError(f"the client said: {str(obj.get('result'))[:200]}")
        wrong = adapter.not_ran(obj, pre.model)
        if wrong:
            raise ValueError(wrong)
        found, dropped = checked(parse(adapter.text(obj)), tree)
    except (subprocess.TimeoutExpired, OSError, ValueError, AttributeError, TypeError) as exc:
        return {**out, "state": FAILED, "cost": round(cost, 4), "secs": round(time.monotonic() - started, 1),
                "note": f"failed: {' '.join(str(exc).split())[:200]}"}
    left = f" ({dropped} dropped: no such file or line, or past {MAX_FINDINGS})" if dropped else ""
    said = f"{len(found)} finding(s) at {head[:7]}, for a fix note" if found else f"clean: no finding at {head[:7]}"
    return {**out, "state": FINDINGS if found else CLEAN, "findings": found, "dropped": dropped, "cost": round(cost, 4),
            "secs": round(time.monotonic() - started, 1), "note": said + left}


def due(cfg: Config, rec: dict, changes: dict, records: List[dict]) -> bool:
    """Whether the round's end reads its pull request: pre_read on, a job pull request left open, and no read of it yet."""
    pr = changes.get("pr") or rec.get("pr")
    return bool(cfg.pre_read and cfg.pre_read.on and pr and not rec.get("report") and changes.get("state") in OPEN
                and not any(r.get("pre_read") and r["pre_read"].get("state") != UNAVAILABLE and r.get("pr") == pr
                            and r["item"] == rec["item"] for r in records))


def unavailable(rec: dict) -> Optional[str]:
    """Why the record's pull request is held when its pre-read, at the head the record holds, could not run for the client's
    outage: it never counts as clean and nothing arms until a later read has run; None otherwise."""
    got = rec.get("pre_read") or {}
    if got.get("state") != UNAVAILABLE or not rec.get("head") or got.get("head") != rec["head"]:
        return None
    return (f"held: the pre-read at {str(got['head'])[:7]} could not run (the client's {got.get('outage')} error), so the pull "
            "request is not clean and is never armed until a later read has run")


def _names(text: str, where: str) -> bool:
    """Whether `text` names the finding at `where` (file:line), so src/a.py:3 is not src/a.py:30 or xsrc/a.py:3."""
    return bool(re.search(r"(?<![\w./-])" + re.escape(where) + r"(?!\d)", text))


def held(rec: dict, head: str, check_of: Callable[[], Optional[dict]]) -> Optional[str]:
    """Why the arm is held: the record's pre-read at `head` named a blocker whose fix round has not run and no hand check at
    that head settles it; None otherwise. A concern holds nothing, nor does a safety record (its owner arms it) or a dropped
    one (a person's `dispatch drop`). A blocker is settled by the hand check `check_of` gives (pr_hand_check.read at the
    head, None when there is none or it cannot be read): its body names the blocker's file:line and none of its open
    blockers does. A moved head ends the hold, as the read is of another head."""
    got = rec.get("pre_read") or {}
    if rec.get("safety") or rec.get("state") == "dropped" or got.get("state") != FINDINGS or got.get("head") != head:
        return None
    blockers = [f"{f.get('file')}:{f.get('line')}" for f in got.get("findings") or [] if f.get("severity") != CONCERN]
    left = _unsettled(blockers, check_of) if blockers else []
    if not left:
        return None
    return (f"held: the pre-read at {head[:7]} names {len(left)} blocker(s) ({_listed(left)}) whose fix round has not run; a "
            "push, `dispatch drop` or a hand check at this head that names each as settled (pr-hand-check) ends the hold")


def _unsettled(blockers: List[str], check_of: Callable[[], Optional[dict]]) -> List[str]:
    """The blockers (file:line) the hand check `check_of` gives does not settle: its body does not name one, or one of its
    open blockers does."""
    check = check_of()
    body = str((check or {}).get("body") or "")
    still = [str(b) for b in (check or {}).get("blockers") or []]
    return [b for b in blockers if not _names(body, b) or any(_names(s, b) for s in still)]


def _listed(where: List[str]) -> str:
    return ", ".join(where[:3]) + (", ..." if len(where) > 3 else "")


def left_held(rec: dict, head: str, check_of: Callable[[], Optional[dict]]) -> Optional[str]:
    """Why the arm is held for a fix round that ended at `head` with no push and left pre-read blockers with no reason given
    (its `left`, dispatch_fix_left): the round ran, yet nothing says why each blocker stays, so the hold goes on until a push
    (the head moves), a person's `dispatch drop` or a hand check at that head that names each as settled; None otherwise,
    and for a safety record, which its owner arms."""
    got = rec.get("left") or {}
    if rec.get("safety") or rec.get("state") == "dropped" or got.get("head") != head or not got.get("blockers"):
        return None
    left = _unsettled([str(b) for b in got["blockers"]], check_of)
    if not left:
        return None
    return (f"held: fix round {rec.get('round')} ended at {head[:7]} with no push and left {len(left)} pre-read blocker(s) "
            f"({_listed(left)}) with no reason given; a push, `dispatch drop` or a hand check at this head that names each as "
            "settled (pr-hand-check) ends the hold")


def hand_check(board, repo: str, number: int, head: str) -> Optional[dict]:
    """The hand check recorded at exactly `head` (pr_hand_check.read), None when there is none or it cannot be read.
    pr_hand_check is imported here, not at the top: it brings tasks.board into the MCP server's imports."""
    from tasks import pr_hand_check
    try:
        return pr_hand_check.read(board, repo, number, head)
    except (OSError, ValueError):
        return None


RAN = ("draft", "ready", "armed", "merge-ready", "unverified", "done", "reported", "merged", "closed", "dropped")
NOT_RAN_ENDS = ("blocked", "failed")


def not_ran(rec: dict) -> bool:
    """Whether the round did no work: it ended blocked or failed (NOT_RAN_ENDS), or its client never started
    (`client_started` false, kept when a recheck or a bare `dispatch fix` later reads the pull request and turns the record
    to draft, #698). A person's `dispatch drop` is not read as such."""
    return rec.get("state") in NOT_RAN_ENDS or (rec.get("client_started") is False and rec.get("state") != "dropped")


def pull_held(records: List[dict], number: int, head: str, check_of: Callable[[], Optional[dict]]) -> Optional[str]:
    """held() for the pull request's newest record with a pre-read (dispatch_state.newest) at the pull request's `head`,
    for pr-watch's ready and arm; nothing once a later round of the pull request has reached a state of RAN (it pushed or
    settled, or was dropped), since the fix round has then run. A later round running, waiting or held on its client,
    asking a question, stopped, unfinished or lost, or one that did no work (not_ran: it ended blocked or failed, or its
    client never started, whatever state a recheck gave it since), has not done its work, so the hold stays until a push,
    a drop or a hand check. Of the later rounds that ran, the newest one that ended at `head` with no push and left a
    blocker with no reason given (left_held) keeps the hold on that blocker."""
    mine = [r for r in records if r.get("pr") == number]
    read = [r for r in mine if r.get("pre_read")]
    if not read:
        return None
    rec = max(read, key=dispatch_state.newest)
    ran = [r for r in mine if dispatch_state.newest(r) > dispatch_state.newest(rec) and r.get("state") in RAN and not not_ran(r)]
    if ran:
        return left_held(max(ran, key=dispatch_state.newest), head, check_of)
    return held(rec, head, check_of)


def state_held(where: Path, board, repo: str, number: int, head: str) -> Optional[str]:
    """pull_held on the dispatcher's records in `where`, the hand check read from `board`'s records; held when a record
    cannot be read, as it may be the pull request's (fail closed)."""
    try:
        records = dispatch_state.read_all(where)
    except (OSError, ValueError) as exc:
        return f"held: the dispatcher's records cannot be read, so a pre-read blocker may hold #{number}: {exc}"
    bad = next((r for r in records if r.get("state") == "unreadable"), None)
    if bad:
        return (f"held: {bad.get('unreadable') or 'a job record file'} cannot be read, so whether a pre-read blocker "
                f"holds #{number} is unknown")
    return pull_held(records, number, head, lambda: hand_check(board, repo, number, head))


def fields(cfg: Config, rec: dict, changes: dict, tree: Optional[Path], run: Callable = subprocess.run,
           client: Optional[Client] = None) -> dict:
    """The round's `pre_read` change when one is due, the read made before the record leaves running, its brief saying the
    round used the web when its `web` change says so (dispatch_web), and skipped when the round's before-push read
    (`push_read`, dispatch_push_read) read a byte-identical diff; else nothing."""
    head = changes.get("head") or rec.get("head")
    if (tree is None or not head or not (cfg.pre_read and cfg.pre_read.on)
            or not due(cfg, rec, changes, dispatch_state.read_all(cfg.state_dir))):
        return {}
    from tasks import dispatch_web
    web = dispatch_web.line(changes.get("web") or rec.get("web"))
    before = changes.get("push_read") or rec.get("push_read")
    return {"pre_read": read(cfg, rec, changes.get("pr") or rec["pr"], head, Path(tree), run, client, web, before=before)}


def line(rec: dict) -> str:
    """The report's words on the round's read and its before-push read, each with its cost; empty when there was none."""
    out = []
    for name, key in (("read before push", "push_read"), ("pre-read", "pre_read")):
        got = rec.get(key)
        if got:
            count = f" {len(got.get('findings') or [])}" if got.get("state") == FINDINGS else ""
            out.append(f", {name} {got.get('state')}{count} ${float(got.get('cost') or 0):.2f}")
    return "".join(out)


def _live(got: dict) -> dict:
    """The read's `sending` claim when the process that holds it still runs, else an empty dict."""
    sending = got.get("sending") or {}
    return sending if sending.get("pid") and dispatch_state.alive_pid(int(sending["pid"])) else {}


def keep(cfg: Config, rec: dict, got: dict) -> Optional[dict]:
    """The read put on the record as it is on disk now, under the start lock, with only `pre_read` changed, so a close or a
    settle written since the caller read the record (a merge, a mark) stays; the record written. A live process's send
    claim on the read it replaces stays on, so no second send starts while that one runs. None, and nothing written, when
    the record's file is gone or unreadable (a requeue renamed it during the read)."""
    with dispatch_state.start_lock(cfg.state_dir):
        fresh = dispatch_state.on_disk(cfg.state_dir, rec)
        if fresh is None:
            return None
        claim = _live(fresh.get("pre_read") or {})
        fresh["pre_read"] = {**got, "sending": claim} if claim else got
        dispatch_state.write(cfg.state_dir, fresh)
    rec["pre_read"] = fresh["pre_read"]
    return fresh


def _claim(cfg: Config, rec: dict) -> Optional[dict]:
    """The record on disk with its read claimed for one send, under the start lock: None when the record's file is gone,
    the read on it has no findings to send, was sent already, is being sent by a live process, or its pull request is no
    longer open."""
    with dispatch_state.start_lock(cfg.state_dir):
        fresh = dispatch_state.on_disk(cfg.state_dir, rec)
        got = (fresh or {}).get("pre_read") or {}
        if (fresh is None or got.get("state") != FINDINGS or "posted" in got or fresh["state"] not in OPEN
                or not fresh.get("pr") or _live(got)):
            return None
        fresh["pre_read"] = {**got, "sending": {"pid": os.getpid(), "at": dispatch_state.stamp()}}
        dispatch_state.write(cfg.state_dir, fresh)
    return fresh


def _settle(cfg: Config, rec: dict, claimed: dict, said: str, sent: bool) -> None:
    """The send's outcome on the record as it is on disk now, only `pre_read` changed: `posted` after a send that worked;
    after one that failed, no `posted`, so a later post sends again. Written only on the read this process claimed (its
    pid on the claim, the same head and time); on a newer read that replaced it meanwhile only the claim is taken off, so
    that read is sent later. Nothing is written when the record's file is gone."""
    with dispatch_state.start_lock(cfg.state_dir):
        fresh = dispatch_state.on_disk(cfg.state_dir, rec)
        now = (fresh or {}).get("pre_read") or {}
        if fresh is None or (now.get("sending") or {}).get("pid") != os.getpid():
            return
        got = {k: v for k, v in now.items() if k != "sending"}
        if (got.get("head"), got.get("at")) == (claimed.get("head"), claimed.get("at")):
            got["post"] = " ".join(str(said).split())[:300]
            if sent:
                got["posted"] = dispatch_state.stamp()
        fresh["pre_read"] = got
        dispatch_state.write(cfg.state_dir, fresh)
    rec["pre_read"] = got


def post(cfg: Config, rec: dict, fix: Callable[[str], str], tell: Callable[[str, str], str]) -> Optional[str]:
    """The read's findings sent once while the pull request is open, what was said kept in the record: to the job as one fix
    note through `fix` (dispatch fix --note), or for a safety job, whose fix rounds are the owner's to start, to report_to
    alone through `tell` (the notifier), with no fix round. The record and the open check are taken from disk under the
    start lock, the send claimed there so two posts do not both send, and `posted` set only after a send that worked.
    None when there is nothing to send."""
    fresh = _claim(cfg, rec)
    if fresh is None:
        return None
    got = fresh["pre_read"]
    text = note(got["findings"], got["model"], got["head"])
    said, sent = "not posted: the send stopped", False
    try:
        said = (tell(f"dispatch:{fresh['item']}:{fresh['round']}:{BY}",
                     f"{fresh['item']} #{fresh['pr']} is a safety pull request, so no fix round starts: for its hand check. {text}")
                if fresh.get("safety") else fix(text))
        sent = True
    except (DispatchError, HubError, OSError, ValueError) as exc:
        said = f"not posted: {exc}"
    finally:
        _settle(cfg, rec, got, said, sent)
    return said
