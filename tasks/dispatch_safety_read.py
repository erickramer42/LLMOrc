"""A safety pull request's delta cold read at each push, the last read's findings file its checklist, and the fix note it drafts for a person (ADR-0143)."""

import contextlib
import functools
import json
import os
import re
import subprocess
import time
from datetime import datetime, timedelta
from pathlib import Path
from typing import Callable, Iterator, List, Optional, Tuple

from tasks import (
    client_adapter,
    dispatch_end,
    dispatch_env,
    dispatch_state,
    dispatch_usage,
    git_seal,
    replace_retry,
    routes,
)
from tasks.dispatch_config import Config, DispatchError, SafetyRead
from tasks.dispatch_hub import Hub, HubError

FOLDER = "safety_reads"
MARK = "DRAFT: a person edits this note and deletes this line before sending it"
MAX_FINDINGS = 10
DIFF_CHARS = 120000
CHECKLIST_CHARS = 20000
STALE_SLACK_MIN = 10
READ_TOOLS = ("Read", "Glob", "Grep")
NO_TOOLS = ("Bash", "PowerShell", "Edit", "Write", "NotebookEdit", "WebFetch", "WebSearch", "Agent", "Task")
RUNNING, DONE, FAILED, SKIPPED, UNAVAILABLE = "running", "done", "failed", "skipped", "unavailable"
TORN = "its marker does not parse"
UNREADABLE = "its marker cannot be read"
TAKING = "another starter is taking the read over"
HELD = "held: the safety read"
LOCK_STALE_S = 60
FIXED, HOLDS, UNCLEAR = "fixed", "holds", "unclear"
BRIEF = """\
You are a cold reader of safety pull request #{pr} (branch {branch}) at {head}. You did not write this code.
This is a {kind} read: the diff below runs from {base} to {head}.
You are in a worktree at {head} with read-only tools (Read, Glob, Grep): read the code around each change, not the diff alone.

First the checklist, the findings the last read left open (from {source}). For each one say whether the code at {head}
fixed it, whether it still holds, or that you cannot tell, with the file and line you read and one sentence on why.
A fixed verdict names the line that fixes it.

Then report the defects this diff brings in, the most serious first, at most {most}: a broken safety property, a state or
path the change handles wrong, a test that does not test what it says. Leave out style, taste and lines the diff did not touch.

Answer with one JSON object and nothing else:
{{"checklist": [{{"id": "C1", "verdict": "fixed", "file": "path/to/file.cpp", "line": 12, "why": "...", "item": "..."}}],
"findings": [{{"file": "path/to/file.cpp", "line": 12, "problem": "...", "fix": "..."}}]}}
verdict is fixed, holds or unclear. item is the finding in a few words, needed only when the checklist below is plain text
(number its findings T1, T2, ... in the order they appear). Empty lists when there is nothing.

Checklist:
{checklist}

Task:
{task}

Diff from {base} to {head}:
{diff}"""
Client = Callable[[List[str], str, Path, float], dict]
Run = Callable[..., subprocess.CompletedProcess]


def reads_dir(cfg: Config, pr: int) -> Path:
    return cfg.state_dir / FOLDER / f"pr-{pr}"


def findings_path(cfg: Config, pr: int, head: str) -> Path:
    """The findings file of the read at a head: the next push's checklist."""
    return reads_dir(cfg, pr) / f"{head[:12]}.json"


def note_path(cfg: Config, pr: int, head: str) -> Path:
    """The fix note drafted from the read at a head, for a person to edit."""
    return reads_dir(cfg, pr) / f"{head[:12]}.note.md"


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    tmp.write_text(text, encoding="utf-8")
    replace_retry.replace(tmp, path)


def _load(path: Path) -> dict:
    try:
        got = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return got if isinstance(got, dict) else {}


def _marker(pr: int, head: str, pid: Optional[int] = None, tries: Optional[int] = None) -> str:
    """A running read's marker: pid None is a pr-watch pass's claim that the read it started has not taken yet; `tries`, the
    unavailable tries of the marker it replaced, kept for the read's own end."""
    return json.dumps({"pr": pr, "head": head, "state": RUNNING, "at": dispatch_state.stamp(), "pid": pid,
                       **({} if tries is None else {"tries": tries})})


def _tries(got: Optional[dict]) -> Optional[int]:
    """The unavailable tries a head's marker carries, None when it carries none: each marker written over one keeps them, so
    a read that cannot run again waits one longer wait (dispatch_usage.backoff) before the next start."""
    n = (got or {}).get("tries")
    return n if isinstance(n, int) and not isinstance(n, bool) and n >= 0 else None


def _limit(cfg: Config) -> timedelta:
    return timedelta(minutes=(cfg.safety_read or SafetyRead()).timeout_min + STALE_SLACK_MIN)


def stale(cfg: Config, got: dict, now: datetime) -> bool:
    """Whether a running read's marker outlived its client's timeout, so a new pass may start the read again."""
    if got.get("state") != RUNNING:
        return False
    try:
        began = datetime.fromisoformat(str(got.get("at")))
    except ValueError:
        return True
    return now - (began if began.tzinfo else began.astimezone()) > _limit(cfg)


def _exclusive(path: Path, text: str) -> bool:
    """A new file by an exclusive create, for a folder whose filesystem has no hard links: False when the file exists. A
    write cut short leaves a torn file, which held_by reads as a marker that does not parse."""
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0), 0o644)
    except FileExistsError:
        return False
    with os.fdopen(fd, "wb") as out:
        out.write(text.encode("utf-8"))
        out.flush()
        os.fsync(out.fileno())
    return True


def _create(path: Path, text: str) -> bool:
    """A new file written whole or not at all (a hard link of a written temporary file), or by an exclusive create where
    the filesystem has no hard links (exFAT, some network shares); False when the file exists."""
    tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    tmp.write_text(text, encoding="utf-8")
    try:
        os.link(tmp, path)
        return True
    except FileExistsError:
        return False
    except OSError:
        return _exclusive(path, text)
    finally:
        tmp.unlink(missing_ok=True)


def held_by(cfg: Config, path: Path, now: datetime, again: bool = False, take: bool = False) -> Optional[str]:
    """What holds the read at a marker, or None when a new read may take it: no marker; one that does not parse (an empty
    or torn write, or bytes that are not UTF-8) once older than the timeout; a stale running one; with take (the read a
    pass started), the pass's claim no read took yet; an unavailable one once its next look is due (none set: at once);
    with again (a person's read), a finished or unavailable one. A marker that cannot be read holds the read, with the
    reason."""
    try:
        data = path.read_bytes()
        age = now - datetime.fromtimestamp(path.stat().st_mtime).astimezone()
    except FileNotFoundError:
        return None
    except OSError as exc:
        return f"{UNREADABLE} ({path}): {exc}"
    try:
        got = json.loads(data.decode("utf-8"))
    except ValueError:
        got = None
    if not isinstance(got, dict):
        if age > _limit(cfg):
            return None
        return f"{TORN} ({path}): it is taken again once older than {int(_limit(cfg).total_seconds() // 60)} minutes"
    if got.get("state") == RUNNING:
        if stale(cfg, got, now) or (take and got.get("pid") is None):
            return None
        who = f"pid {got['pid']}" if got.get("pid") else "started by a pr-watch pass, not begun yet"
        return f"a read at {str(got.get('head'))[:7]} runs ({who}, since {got.get('at')}): wait for it to end"
    if got.get("state") == UNAVAILABLE and not again:
        due = dispatch_usage._at(got.get("next"))
        return (f"the read at {str(got.get('head'))[:7]} could not run: it is taken again at {due:%a %H:%M}"
                if due and due > now else None)
    return None if again else f"the read at {str(got.get('head'))[:7]} ended {got.get('state')}"


def claim(cfg: Config, pr: int, head: str, now: datetime, pid: Optional[int] = None, again: bool = False,
          take: bool = False, tries: Optional[int] = None) -> Optional[str]:
    """Takes the read at this head for one starter: a new marker file, or one held_by lets go written over under the
    head's take-over lock, carrying `tries`; None when taken, else what holds it."""
    path = findings_path(cfg, pr, head)
    path.parent.mkdir(parents=True, exist_ok=True)
    text = _marker(pr, head, pid, tries)
    if _create(path, text):
        return None
    return take_over(cfg, path, text, now, again, take)


def take_over(cfg: Config, path: Path, text: str, now: datetime, again: bool = False, take: bool = False) -> Optional[str]:
    """Writes text over a marker that held_by lets go, under the head's take-over lock (a file beside the marker made by an
    exclusive create and removed after), so of two starters that both find the marker free only one writes it and reads;
    None when written, else what holds it. A lock older than LOCK_STALE_S was left by a starter that ended between its
    create and its removal: it is cleared and this starter still yields, so the next pass takes the read."""
    lock = path.with_name(f"{path.name}.lock")
    path.parent.mkdir(parents=True, exist_ok=True)
    if not _create(lock, str(os.getpid())):
        try:
            left = time.time() - lock.stat().st_mtime > LOCK_STALE_S
        except FileNotFoundError:
            left = False
        if left:
            lock.unlink(missing_ok=True)
        return f"{TAKING} ({lock})" + ("; it was left by a starter that ended and is cleared, so the next pass takes the read"
                                       if left else "")
    try:
        why = held_by(cfg, path, now, again, take)
        if why is None:
            _write(path, text)
        return why
    finally:
        lock.unlink(missing_ok=True)


def last_read(cfg: Config, pr: int, head: str) -> Optional[dict]:
    """The newest finished read of the pull request at another head, or None."""
    done = [r for r in (_load(p) for p in reads_dir(cfg, pr).glob("*.json")) if r.get("state") == DONE and r.get("head") != head]
    return max(done, key=lambda r: str(r.get("at") or ""), default=None)


def open_items(read: dict) -> List[dict]:
    """A read's findings that a later read checks, numbered C1, C2, ...: its checklist items not shown fixed, then its new
    findings."""
    kept = [c for c in read.get("checklist") or [] if isinstance(c, dict) and c.get("verdict") != FIXED]
    found = [f for f in read.get("findings") or [] if isinstance(f, dict)]
    return [{"id": f"C{i}", "file": str(f.get("file") or ""), "line": f.get("line") or 0, "problem": str(f.get("problem") or "")}
            for i, f in enumerate(kept + found, 1)]


def render(items: List[dict]) -> str:
    return "\n".join(f"{i['id']}. {i['file']}:{i['line']}: {i['problem']}" for i in items)


def checklist_of(last: Optional[dict], given: Optional[Path]) -> Tuple[List[dict], str, str]:
    """(items, text, source) of the read's checklist: a findings file a person names (JSON as this module writes it, or any
    text, such as a cold read's notes), else the last read's findings file; none for the first read."""
    if given is not None:
        raw = given.read_text(encoding="utf-8", errors="replace")
        try:
            obj = json.loads(raw)
        except ValueError:
            obj = None
        if isinstance(obj, dict) and ("findings" in obj or "checklist" in obj):
            items = open_items(obj)
            return items, render(items), str(given)
        return [], raw[:CHECKLIST_CHARS], str(given)
    if last is None:
        return [], "", "none: no earlier read of this pull request"
    items = open_items(last)
    return items, render(items), f"the read at {str(last.get('head'))[:7]}"


def argv(cfg: Config, sr: SafetyRead, settings: Path, tree: Optional[Path] = None) -> List[str]:
    """The headless client's command line (tasks/client_adapter.py): JSON out, only the read tools allowed and the rest
    denied, the read's spend cap, and the settings file whose hook refuses a Read, Glob or Grep outside the client's working
    folder, the worktree. RouteRefused when the project's routes block does not list the model on the client
    (tasks/routes.py), read with the settings files of `tree`, the worktree, when given."""
    routes.client_send(cfg, sr.model, read=True, tree=tree)
    return client_adapter.of(cfg).read_argv(cfg.client, sr.model, READ_TOOLS, NO_TOOLS, sr.max_cost_usd,
                                            (cfg.settings_flag, settings))


def settings_of(cfg: Config, pr: int, head: str, run: Run) -> Path:
    """The read's settings file, written into its run folder beside its findings file (dispatch_env.read_settings);
    DispatchError when there is no settings flag to pass it with, so no read runs unconfined."""
    if not cfg.settings_flag:
        raise DispatchError("dispatch.settings_flag is not set: the read passes its Read confinement hook with it")
    try:
        return dispatch_env.read_settings(cfg, reads_dir(cfg, pr) / f"{head[:12]}.run", run)
    except dispatch_env.EnvError as exc:
        raise DispatchError(str(exc)) from None


def run_client(cfg: Config, cmd: List[str], prompt: str, tree: Path, timeout_s: float) -> dict:
    """The client's JSON object for one read in the worktree, the prompt on stdin."""
    return client_adapter.of(cfg).run_read(cmd, prompt, tree, timeout_s)


def parse(text: str) -> dict:
    """The answer's object with its checklist and findings lists, a fenced block or words around it taken too."""
    st = text.strip()
    if st.startswith("```") and st.endswith("```") and "\n" in st:
        st = st[st.index("\n") + 1:-3].strip()
    try:
        obj = json.loads(st)
    except ValueError:
        m = re.search(r"\{.*\}", st, re.S)
        obj = json.loads(m.group(0)) if m else None
    if not isinstance(obj, dict) or not isinstance(obj.get("findings", []), list) or not isinstance(obj.get("checklist", []), list):
        raise ValueError(f"no checklist and findings object: {text[:200]!r}")
    return {"findings": obj.get("findings", []), "checklist": obj.get("checklist", [])}


def place(tree: Path, name: object, line: object) -> Optional[str]:
    """`file:line` when the file is in the worktree and the line inside it, else None."""
    if not (isinstance(name, str) and isinstance(line, int) and not isinstance(line, bool) and line >= 1):
        return None
    try:
        root = tree.resolve()
        path = (root / name.replace("\\", "/").lstrip("/")).resolve()
        rel = path.relative_to(root).as_posix()
        count = len(path.read_text(encoding="utf-8", errors="replace").splitlines())
    except (OSError, ValueError):
        return None
    return f"{rel}:{line}" if line <= count else None


def _words(text: object, most: int = 500) -> str:
    return " ".join(str(text or "").split())[:most]


def checked(found: list, tree: Path) -> Tuple[List[dict], int]:
    """The new findings that name a file and line in the worktree, a problem and a fix, the first MAX_FINDINGS; and how many
    were dropped."""
    keep: List[dict] = []
    for f in found:
        f = f if isinstance(f, dict) else {}
        at = place(tree, f.get("file"), f.get("line"))
        if at is None or not _words(f.get("problem")) or not _words(f.get("fix")):
            continue
        keep.append({"file": at.rsplit(":", 1)[0], "line": f["line"], "problem": _words(f["problem"]), "fix": _words(f["fix"])})
    return keep[:MAX_FINDINGS], len(found) - len(keep[:MAX_FINDINGS])


def verdicts(answer: list, items: List[dict], tree: Path) -> List[dict]:
    """A verdict per checklist item: an item the read gave none on is unclear, never fixed, and a fixed verdict that names no
    line in the worktree is unclear too. With a plain-text checklist (no items) the read's own entries are the items."""
    got: dict = {}
    for a in answer:
        if isinstance(a, dict) and a.get("verdict") in (FIXED, HOLDS, UNCLEAR) and isinstance(a.get("id"), str):
            got.setdefault(a["id"].strip(), a)
    known = items or [{"id": k, "file": "", "line": 0, "problem": _words(v.get("item"))} for k, v in got.items()]
    out = []
    for item in known:
        a = got.get(item["id"])
        if a is None:
            out.append({**item, "verdict": UNCLEAR, "why": "the read gave no verdict on it", "read_at": None})
            continue
        at, verdict, why = place(tree, a.get("file"), a.get("line")), a["verdict"], _words(a.get("why"))
        if verdict == FIXED and at is None:
            verdict, why = UNCLEAR, f"said fixed with no file and line in the tree: {why}"
        out.append({**item, "verdict": verdict, "why": why, "read_at": at})
    return out


def _git(run: Run, where: Path, *args: str) -> Optional[str]:
    out = run(["git", "-C", str(where), *args], capture_output=True, text=True, encoding="utf-8", check=False)
    return (out.stdout or "") if out.returncode == 0 else None


@contextlib.contextmanager
def tree_at(cfg: Config, pr: int, head: str, run: Run, kind: str = "safety-read") -> Iterator[Path]:
    """A detached worktree of the project at the pull request's head, removed when the read ends; its path names the read's
    kind (the hand read's and the pre-read's again too), the head and the reader's pid, so no read removes the tree of
    another read still running, of a newer head or of the same one (a stale take-over starts a second read while the first
    may still live). Under dispatch.run_in the head holds a job's commits, so the tree is checked out sealed (git_seal):
    no hook of a core.hooksPath the tree names and no filter its .gitattributes names runs on the host (ADR-0184)."""
    path = cfg.worktree_root / f"{cfg.lane_name}-{kind}.{pr}.{head[:12]}.{os.getpid()}"
    if path.exists():
        _git(run, cfg.repo, "worktree", "remove", "--force", str(path))
    if _git(run, cfg.repo, "fetch", "--quiet", "origin", cfg.trunk, f"refs/pull/{pr}/head") is None:
        raise DispatchError(f"git fetch of origin {cfg.trunk} and #{pr}'s head failed")
    try:
        git_seal.add_worktree(git_seal.raising(run), cfg.repo, path, head, "--detach", on=bool(cfg.run_in))
    except git_seal.GitFailed:
        raise DispatchError(f"git worktree add at {head[:7]} failed") from None
    try:
        yield path
    finally:
        _git(run, cfg.repo, "worktree", "remove", "--force", str(path))


def base_of(cfg: Config, run: Run, tree: Path, last: Optional[dict]) -> Tuple[str, str]:
    """(base, kind): a delta from the last read's head when that head is an ancestor and no merge came in since it, else a
    full read from the merge base with the trunk. DispatchError when git cannot list the merges: no list is not no merges."""
    prev = str((last or {}).get("head") or "")
    if prev and _git(run, tree, "merge-base", "--is-ancestor", prev, "HEAD") is not None:
        merges = _git(run, tree, "rev-list", "--merges", f"{prev}..HEAD")
        if merges is None:
            raise DispatchError(f"git rev-list --merges {prev[:7]}..HEAD failed")
        if not merges.strip():
            return prev, "delta"
    base = (_git(run, tree, "merge-base", f"origin/{cfg.trunk}", "HEAD") or "").strip()
    if not base:
        raise DispatchError(f"no merge base with origin/{cfg.trunk}")
    return base, "full"


def read(cfg: Config, rec: Optional[dict], pull: dict, checklist: Tuple[List[dict], str, str], last: Optional[dict],
         tree: Path, run: Run, client: Optional[Client] = None) -> dict:
    """One cold read of the pull request at its head in the worktree: the findings file's object."""
    sr, head, (items, text, source) = cfg.safety_read or SafetyRead(), pull["head"], checklist
    base, kind = base_of(cfg, run, tree, last)
    out = {"pr": pull["number"], "head": head, "base": base, "read": kind, "item": (rec or {}).get("item"), "model": sr.model,
           "checklist_from": source, "at": dispatch_state.stamp(), "findings": [], "checklist": [], "dropped": 0,
           "cost": 0.0, "secs": 0.0}
    diff = _git(run, tree, "diff", "--no-color", base, "HEAD")
    if diff is None:
        return {**out, "state": FAILED, "note": f"failed: git diff {base[:7]}..HEAD failed, so nothing was read"}
    if not diff.strip():
        same = [{**i, "verdict": HOLDS, "why": f"no change since {base[:7]}", "read_at": None} for i in items]
        return {**out, "state": DONE, "checklist": same, "note": f"no change since {base[:7]}"}
    if len(diff) > DIFF_CHARS:
        diff = diff[:DIFF_CHARS] + "\n[the diff is cut here: read the rest of the changed files in the worktree]\n"
    prompt = BRIEF.format(pr=pull["number"], branch=pull.get("branch"), head=head, kind=kind, base=base, source=source,
                          most=MAX_FINDINGS, checklist=text or "(none: this is the first read)", task=(rec or {}).get("text") or "",
                          diff=diff)
    refused = routes.client_refused(cfg, sr.model, read=True, tree=tree)
    if refused:
        return {**out, "state": FAILED, "note": f"failed: {refused}"}
    cmd, started, cost = argv(cfg, sr, settings_of(cfg, pull["number"], head, run), tree), time.monotonic(), 0.0
    adapter = client_adapter.of(cfg)
    try:
        obj = (client or functools.partial(run_client, cfg))(cmd, prompt, tree, sr.timeout_min * 60.0)
        cost = adapter.cost(obj)
        if not adapter.succeeded(obj):
            gone = adapter.result_outage(obj)
            if gone:
                return {**out, "state": UNAVAILABLE, "outage": gone.kind, "cost": round(cost, 4),
                        "secs": round(time.monotonic() - started, 1),
                        "note": f"unavailable: the client's {gone.kind} error ({gone.text}); the read has not run, so this head is "
                                "not read clean and the read is taken again once the client is back"}
            raise ValueError(f"the client said: {str(obj.get('result'))[:200]}")
        answer = parse(adapter.text(obj))
        found, dropped = checked(answer["findings"], tree)
        ticks = verdicts(answer["checklist"], items, tree)
    except (subprocess.TimeoutExpired, OSError, ValueError, AttributeError, TypeError) as exc:
        return {**out, "state": FAILED, "cost": round(cost, 4), "secs": round(time.monotonic() - started, 1),
                "note": f"failed: {_words(exc, 200)}"}
    return {**out, "state": DONE, "findings": found, "checklist": ticks, "dropped": dropped, "cost": round(cost, 4),
            "secs": round(time.monotonic() - started, 1)}


def _where(item: dict) -> str:
    """A checklist item's place: its own file and line, else the one the read named, else none."""
    return f"{item['file']}:{item['line']}" if item.get("file") else item.get("read_at") or "no line named"


def draft(got: dict) -> Optional[str]:
    """The fix note drafted from a read: the draft line first, which `dispatch fix` refuses until a person deletes it, then
    each checklist item still open and each new finding, within the note limit. None when nothing is open. brief_pr is
    imported here, not at the top: through tasks.board it brings llmorch.anchor into the MCP server's imports (this module
    comes in through dispatch_event), which main_pull.RESTART_FILES does not list."""
    from agent_tools import brief_pr
    still = [c for c in got.get("checklist") or [] if c.get("verdict") != FIXED]
    found = got.get("findings") or []
    if got.get("state") != DONE or not (still or found):
        return None
    head = str(got["head"])[:7]
    lines = [f"A {got['model']} {got['read']} cold read of #{got['pr']} at {head} (from {str(got['base'])[:7]}; checklist: "
             f"{got['checklist_from']}) leaves {len(still)} earlier finding(s) open and names {len(found)} new one(s). Check "
             "each against the code, fix the ones that hold, and say in the pull request body which you left and why."]
    rows = ([f"{c['id']} ({c['verdict']}). {_where(c)}: {c['problem']} Read: {c['why']}" for c in still]
            + [f"N{i}. {f['file']}:{f['line']}: {f['problem']} Fix: {f['fix']}" for i, f in enumerate(found, 1)])
    for row in rows:
        room = brief_pr.NOTE_LIMIT - len("\n".join(lines)) - 1
        if len(row) > room:
            break
        lines.append(row)
    return MARK + "\n" + "\n".join(lines) + "\n"


def summary(got: dict, drafted: Optional[Path]) -> str:
    """The read's one line for report_to and the terminal."""
    pr, head = got["pr"], str(got["head"])[:7]
    if got.get("state") != DONE:
        return f"#{pr} safety read at {head} {got.get('state')}: {got.get('note')}"
    still = len([c for c in got.get("checklist") or [] if c.get("verdict") != FIXED])
    said = (f"#{pr} safety read at {head} ({got['read']} from {str(got['base'])[:7]}, ${got.get('cost', 0.0):.2f}): "
            f"{still} earlier open, {len(got.get('findings') or [])} new")
    if drafted is None:
        return said + "; nothing to fix, no note drafted"
    return (said + f"; draft note {drafted}: edit it, delete its DRAFT line, then "
            f"`dispatch fix {pr} --note-file <file>`; the dispatcher never sends it")


def command(cfg: Config, pr: int, head: Optional[str], given: Optional[str], dry: bool, say: Callable[[str], None],
            hub: Optional[Hub] = None, run: Run = subprocess.run, client: Optional[Client] = None,
            notify: Optional[Callable[[str, str], str]] = None) -> int:
    """`dispatch safety-read <pr>`: the read at the pull request's head, its findings file, its drafted note and one line
    to report_to; 1 when the read failed or another read holds the head. With head (the read a pr-watch pass started) it
    takes the pass's claim; a person's read (no head) may read a finished head again but never one a read still runs on."""
    pull = (hub or Hub(cfg.github, acts=cfg.state_dir, host=cfg.github_host)).view(pr)
    if pull["state"] != "OPEN" or not dispatch_end.is_safety(cfg, pull):
        raise DispatchError(f"#{pr} is not an open safety pull request: a safety read reads only those")
    if head and pull["head"] != head:
        skip = json.dumps({"pr": pr, "head": head, "state": SKIPPED, "at": dispatch_state.stamp()})
        take_over(cfg, findings_path(cfg, pr, head), skip, datetime.now().astimezone(), take=True)
        say(f"#{pr}: skipped: its head moved from {head[:7]} to {pull['head'][:7]}, which the next pass reads")
        return 0
    rec = dispatch_state.for_pr(dispatch_state.read_all(cfg.state_dir), pr)
    last = last_read(cfg, pr, pull["head"])
    checklist = checklist_of(last, Path(given) if given else None)
    if dry:
        since = f"a delta from {str(last['head'])[:7]} when it is an ancestor" if last else "in full"
        say(f"#{pr}: dry run: would read {pull['head'][:7]} {since}, checklist {checklist[2]} ({len(checklist[0])} item(s)); "
            "nothing read or written")
        return 0
    prior = _tries(marker(cfg, pr, pull["head"]))
    why = claim(cfg, pr, pull["head"], datetime.now().astimezone(), pid=os.getpid(), again=not head, take=bool(head),
                tries=prior)
    if why is not None:
        say(f"#{pr}: refused: {why}")
        return 1
    try:
        with tree_at(cfg, pr, pull["head"], run) as tree:
            got = read(cfg, rec, pull, checklist, last, tree, run, client)
    except (DispatchError, OSError, subprocess.TimeoutExpired) as exc:
        got = {"pr": pr, "head": pull["head"], "state": FAILED, "at": dispatch_state.stamp(), "note": f"failed: {_words(exc, 200)}"}
    if got["state"] == UNAVAILABLE:
        tries = 0 if prior is None else prior + 1
        got.update(tries=tries, next=dispatch_usage._iso(datetime.now().astimezone() + dispatch_usage.backoff(tries)))
    note, drafted = draft(got), None
    if note:
        drafted = note_path(cfg, pr, pull["head"])
        _write(drafted, note)
        got["draft"] = str(drafted)
    _write(findings_path(cfg, pr, pull["head"]), json.dumps(got, indent=1, sort_keys=True))
    line = summary(got, drafted)
    if notify:
        notify(f"dispatch:{(rec or {}).get('item') or pr}:safety-read:{pull['head'][:12]}", line)
    say(line)
    return 0 if got["state"] == DONE else 1


def marker(cfg: Config, pr: int, head: str) -> Optional[dict]:
    """The head's read marker as it parses, None when there is none or it cannot be read."""
    try:
        got = json.loads(findings_path(cfg, pr, head).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return got if isinstance(got, dict) else None


def unavailable(cfg: Config, pr: int, head: str) -> Optional[str]:
    """Why the pull request is held when the safety read at its head could not run (the client's outage, or a push while
    the client was held): it is never read clean until a later read there has run; None otherwise."""
    got = marker(cfg, pr, head) if cfg.safety_read and cfg.safety_read.on else None
    if (got or {}).get("state") != UNAVAILABLE:
        return None
    return f"{HELD} at {head[:7]} could not run ({got.get('note')}), so it is held until a read there has run"


def on_push(cfg: Config, number: int, start: Callable[[List[str], Path], int], hub: Optional[Hub] = None,
            now: Optional[datetime] = None) -> str:
    """At a pr-watch pass on a job pull request: starts the safety read of a new head as a detached `dispatch safety-read`
    once per head, when safety_read is on, the pull request is an open safety one and no round of its job runs. Under the
    usage hold none starts: the head's marker says unavailable, which holds the pull request and which the fill's pass
    (dispatch_wait.safety_again) starts again once the client is back. A read that could not run is started again only
    once its marker's next look is due, each one wait longer (its `tries` kept through the markers written over it). Its
    line, or "" when nothing starts."""
    if not (cfg.safety_read and cfg.safety_read.on):
        return ""
    rec = dispatch_state.for_pr(dispatch_state.read_all(cfg.state_dir), number)
    if rec is None or rec["state"] == "running":
        return ""
    try:
        pull = (hub or Hub(cfg.github, acts=cfg.state_dir, host=cfg.github_host)).view(number)
    except HubError:
        return ""
    head = pull["head"] or ""
    if pull["state"] != "OPEN" or not head or not (rec.get("safety") or dispatch_end.is_safety(cfg, pull)):
        return ""
    held, tries = dispatch_usage.hold(cfg), _tries(marker(cfg, number, head))
    why = claim(cfg, number, head, now or datetime.now().astimezone(), tries=tries)
    if why is not None:
        return f"safety read of {head[:7]} not started: {why}" if why.startswith((TORN, UNREADABLE)) else ""
    if held:
        _write(findings_path(cfg, number, head), json.dumps({"pr": number, "head": head, "state": UNAVAILABLE,
                                                             "at": dispatch_state.stamp(), "note": f"not started: {held.why}",
                                                             **({} if tries is None else {"tries": tries})}))
        return f"safety read of {head[:7]} not started: {held.why}"
    try:
        pid = start(["safety-read", str(number), "--head", head], cfg.state_dir / "logs" / f"safety-read-{number}.log")
    except OSError as exc:
        _write(findings_path(cfg, number, head), json.dumps({"pr": number, "head": head, "state": FAILED,
                                                             "at": dispatch_state.stamp(), "note": f"not started: {exc}"}))
        return f"safety read of {head[:7]} not started: {exc}"
    return f"safety read of {head[:7]} started (pid {pid})"
