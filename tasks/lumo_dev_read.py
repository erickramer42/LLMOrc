"""M-90's Lumo reads of corpus v2 through the board: the nine throwaway repositories, their project entries, and the 27 slots posted in the entry's order, one open at a time; no model is called."""

import argparse
import hashlib
import io
import json
import os
import subprocess
import sys
import tarfile
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple

from tasks.board_records import TaskError

ROOT = Path(__file__).resolve().parent.parent
MANIFEST = ROOT / "docs" / "fixtures" / "corpus_v2.json"
TAG, CALLER, KIND = "M-90", "m90", "large_diff_read"
ROUNDS, WORKERS, LEASE = 3, ["stdio*"], 60
MAX_CLAIMS, DAYS, VOID_STOP, FIRST_ROUND_STOP = 4, 7, 2, 5
LOST_WHY = f"{TAG}: no answer after {MAX_CLAIMS} claims"
STOPPED_WHY = f"{TAG} stopped: "
REGISTERED = {"kind_version": "ld16", "board_version": "b33", "judge_version": "j36-hosted-refuted-demotes"}
NAME = "repo-{n}"
IDENTITY = ("-c", "user.name=reader", "-c", "user.email=reader@localhost")
STAMP = "%Y-%m-%dT%H:%M:%SZ"
OPEN, ANSWERED, LOST = "open", "answered", "lost"
FINISHED = ("done", "failed", "withdrawn")
Say = Callable[[str], None]


class ReadError(Exception):
    pass


def load_manifest(path: Path = MANIFEST) -> dict:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def round_order(ids: List[str], rnd: int) -> List[str]:
    """One round's fixtures in ascending SHA-256 of `M-90:<round>:<fixture id>`."""
    return sorted(ids, key=lambda i: hashlib.sha256(f"{TAG}:{rnd}:{i}".encode()).hexdigest())


def numbers(ids: List[str]) -> Dict[str, int]:
    """Each fixture's folder and project number: its place in the first round's order, from 1."""
    return {i: n for n, i in enumerate(round_order(ids, 1), 1)}


def plan(manifest: dict) -> List[dict]:
    """The 27 slots: three rounds, each the 9 fixtures once in that round's order."""
    ids = [f["id"] for f in manifest["fixtures"]]
    at = numbers(ids)
    return [{"slot": len(ids) * (r - 1) + k, "round": r, "fixture": i, "number": at[i]}
            for r in range(1, ROUNDS + 1) for k, i in enumerate(round_order(ids, r), 1)]


def _git(run: Callable, where: Path, *args: str, data: Optional[bytes] = None) -> bytes:
    out = run(["git", "-C", str(where), *args], capture_output=True, check=False, input=data)
    if out.returncode != 0:
        err = out.stderr.decode("utf-8", "replace") if isinstance(out.stderr, bytes) else str(out.stderr or "")
        raise ReadError(f"git {' '.join(args[:2])} in {where}: {err.strip() or 'failed'}")
    return out.stdout if isinstance(out.stdout, bytes) else (out.stdout or "").encode("utf-8")


def _text(run: Callable, where: Path, *args: str) -> str:
    return _git(run, where, *args).decode("utf-8", "replace").strip()


def _inside_clone(run: Callable, folder: Path) -> bool:
    out = run(["git", "-C", str(folder), "rev-parse", "--is-inside-work-tree"], capture_output=True, check=False)
    got = out.stdout.decode() if isinstance(out.stdout, bytes) else str(out.stdout or "")
    return out.returncode == 0 and got.strip() == "true"


def _built(run: Callable, repo: Path, proposal: str) -> Optional[dict]:
    """A repository an earlier build left: two commits, the second's message the proposal byte for byte, nothing
    uncommitted; else None."""
    try:
        count = _text(run, repo, "rev-list", "--count", "--all")
        message = _git(run, repo, "cat-file", "commit", "HEAD").split(b"\n\n", 1)[-1]
        dirty = _text(run, repo, "status", "--porcelain")
        remotes = _text(run, repo, "remote")
    except ReadError:
        return None
    if count != "2" or message != proposal.encode("utf-8") or dirty or remotes:
        return None
    return {"base": _text(run, repo, "rev-parse", "HEAD~1"), "commit": _text(run, repo, "rev-parse", "HEAD")}


def _unpack(tar: bytes, repo: Path) -> List[str]:
    """The archive's files and folders under repo. Its symlinks are left to git, which writes each as the platform can
    (a plain file holding the target where core.symlinks is false); their paths are returned."""
    with tarfile.open(fileobj=io.BytesIO(tar)) as archive:
        members = archive.getmembers()
        kept = [m for m in members if not m.issym()]
        if hasattr(tarfile, "data_filter"):
            archive.extractall(repo, members=kept, filter="data")
        else:  # pragma: no cover - Python before 3.12
            archive.extractall(repo, members=kept)
    return [m.name for m in members if m.issym()]


def _entries(listing: bytes, sha_at: int) -> Dict[str, Tuple[str, str]]:
    """Path to (mode, object) from `ls-tree -r -z` output (the object third) or `ls-files -s -z` output (second)."""
    out = {}
    for row in filter(None, listing.split(b"\0")):
        meta, path = row.split(b"\t", 1)
        words = meta.decode("ascii").split(" ")
        out[path.decode("utf-8", "surrogateescape")] = (words[0], words[sha_at])
    return out


def _base_modes(run: Callable, repo: Path, source: Path, base_rev: str, links: List[str]) -> None:
    """Each staged entry takes base_rev's mode whatever the platform's core.filemode and core.symlinks: a file's
    executable bit set or cleared, and each symlink the archive held staged as 120000 with base_rev's blob and written to
    the work tree by git."""
    want = _entries(_git(run, source, "ls-tree", "-r", "-z", base_rev), 2)
    have = _entries(_git(run, repo, "ls-files", "-s", "-z"), 1)
    for flag, mode in (("+x", "100755"), ("-x", "100644")):
        paths = [p for p, (m, _) in have.items() if p in want and want[p][0] == mode and m != mode]
        for at in range(0, len(paths), 100):
            _git(run, repo, "update-index", f"--chmod={flag}", "--", *paths[at:at + 100])
    for path in links:
        mode, sha = want.get(path, ("", ""))
        if mode == "120000":
            _git(run, repo, "hash-object", "-w", "--stdin", data=_git(run, source, "cat-file", "blob", sha))
            _git(run, repo, "update-index", "--add", "--cacheinfo", f"120000,{sha},{path}")
            _git(run, repo, "checkout-index", "-f", "-u", "--", path)


def build_one(fixture: dict, repo: Path, source: Path, run: Callable = subprocess.run, root: Path = ROOT) -> dict:
    """Step (a): `git init`, the base tree from `git archive <base_rev>` committed as base, the fixture's diff applied and
    committed under its proposal verbatim (no cleanup of its whitespace or # lines). The repository has no remote and no other branch. The base adds with -f, so a file
    base_rev tracks stays though an ignore file matches it, and takes base_rev's modes; the diff is applied to the index,
    so the second commit keeps them and changes only what the diff changes."""
    found = _built(run, repo, fixture["proposal"]) if repo.is_dir() and any(repo.iterdir()) else None
    if found:
        return found
    if repo.exists() and any(repo.iterdir()):
        raise ReadError(f"{repo} holds files but is not a finished two-commit repository: empty it and build again")
    repo.mkdir(parents=True, exist_ok=True)
    _git(run, repo, "init", "-q")
    _git(run, repo, "config", "core.autocrlf", "false")
    links = _unpack(_git(run, source, "-c", "core.autocrlf=false", "archive", "--format=tar", fixture["base_rev"]), repo)
    _git(run, repo, "add", "-A", "-f")
    _base_modes(run, repo, source, fixture["base_rev"], links)
    _git(run, repo, *IDENTITY, "commit", "-q", "-m", "base")
    _same_base(run, repo, source, fixture["base_rev"])
    _git(run, repo, "apply", "--index", str((root / fixture["diff"]).resolve()))
    _git(run, repo, *IDENTITY, "commit", "-q", "--cleanup=verbatim", "-F", "-", data=fixture["proposal"].encode("utf-8"))
    return {"base": _text(run, repo, "rev-parse", "HEAD~1"), "commit": _text(run, repo, "rev-parse", "HEAD")}


def _same_base(run: Callable, repo: Path, source: Path, base_rev: str) -> None:
    """The base commit's tree is base_rev's: an archive that drops a file (export-ignore) or a commit that changes one
    (an eol attribute) is refused."""
    got, want = _text(run, repo, "rev-parse", "HEAD^{tree}"), _text(run, source, "rev-parse", f"{base_rev}^{{tree}}")
    if got != want:
        raise ReadError(f"{repo}: the base commit's tree {got} is not {base_rev}'s tree {want}: empty it and look at the "
                        "source's export-ignore and eol attributes")


def build(folder: Path, source: Path, manifest: dict, run: Callable = subprocess.run, root: Path = ROOT) -> Dict[str, dict]:
    """The nine repositories under folder, numbered in the first round's order; folder must be in no clone."""
    folder.mkdir(parents=True, exist_ok=True)
    if _inside_clone(run, folder):
        raise ReadError(f"{folder} is inside a git clone: the repositories go in a folder outside every clone")
    ids = [f["id"] for f in manifest["fixtures"]]
    by_id, at, out = {f["id"]: f for f in manifest["fixtures"]}, numbers(ids), {}
    for i in round_order(ids, 1):
        name = NAME.format(n=at[i])
        repo = (folder / name).resolve()
        out[str(at[i])] = {"project": name, "root": str(repo), **build_one(by_id[i], repo, source, run, root)}
    return out


def project_entries(repos: Dict[str, dict]) -> dict:
    """Step (b)'s entries, for a person to add to projects.json: this script never edits it."""
    return {r["project"]: {"root": r["root"], "facts_workers": list(WORKERS), "claim_minutes": LEASE}
            for _, r in sorted(repos.items(), key=lambda kv: int(kv[0]))}


def default_state() -> Path:
    from tasks.board import records_dir
    return records_dir() / "m90_reads" / "slots.json"


def load_state(path: Path) -> dict:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}


def save_state(path: Path, state: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, indent=2, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, path)


def _utc(stamp: str) -> datetime:
    return datetime.strptime(stamp, STAMP).replace(tzinfo=timezone.utc)


def raw_task(board, task_id: str) -> dict:
    return json.loads((Path(board.dir) / f"{task_id}.json").read_text(encoding="utf-8"))


def no_answer_claims(task: dict) -> List[dict]:
    """The claims of a task that ended with no answer: lapsed, released, or replaced under newer code."""
    return [*(task.get("claims") or []), *(task.get("withdrawn_claims") or []), *(task.get("superseded_claims") or [])]


def slot_claims(board, slot: dict, pins: Optional[dict] = None) -> List[dict]:
    """The slot's no-answer claims on every task posted for it, a claim held when the task was withdrawn included (the
    board leaves it in claim, ended at the withdrawal and under its reason, so one this script withdrew at the 4-claim
    rule keeps LOST_WHY), but a claim under another code hash than the pin, on whatever task and in whatever state, and
    the tasks posted again for a live claim under another code hash, which count apart."""
    out = []
    for t in slot.get("tasks") or []:
        if t.get("ended") != "code":
            task = raw_task(board, t["task_id"])
            got = no_answer_claims(task)
            if task.get("state") == "withdrawn" and task.get("claim"):
                got.append({**task["claim"], **(task.get("withdrawn") or {})})
            out += [c for c in got if not _other_code(c, pins or {})]
    return out


def _own_end(task: dict) -> Optional[str]:
    """When a task's own claim ended: at its last answer sent, or at the task's withdrawal; None while it holds."""
    tries = task.get("attempts") or []
    return ((tries[-1].get("submitted_utc") if tries else None) or task.get("finished_utc")
            or (task.get("withdrawn") or {}).get("withdrawn_utc"))


def _lapsed_end(claim: dict, task_id: str, rows: List[dict]) -> str:
    """When a lapsed claim ended: its lease's end (the lease run from its last attempt sent, else from the claim, as the
    board runs it) or the keeper's release row for its task within it, the earlier; the board stamps expired_utc only
    when it next looks at the task, which may be long after."""
    tries = claim.get("attempts") or []
    start = (tries[-1].get("submitted_utc") if tries else None) or claim["claimed_utc"]
    lease = (_utc(start) + timedelta(minutes=LEASE)).strftime(STAMP)
    released = [str(k["utc"]) for k in rows if k.get("release") == task_id and not k.get("dry_run")
                and claim["claimed_utc"] <= str(k.get("utc")) <= claim["expired_utc"]]
    return min([lease, claim["expired_utc"], *released])


def ended_claims(board, state: dict, rows: List[dict] = ()) -> List[dict]:
    """Every ended claim on every task posted for the slots, a repost under another code hash included, as its claim
    time, end (a claim with no answer at its lapse, by _lapsed_end, or its release or replacement) and task id."""
    out = []
    for s in state.get("slots") or []:
        for t in s.get("tasks") or []:
            task = raw_task(board, t["task_id"])
            ends = [(c, _lapsed_end(c, t["task_id"], rows) if c.get("expired_utc") and c.get("claimed_utc")
                     else c.get("withdrawn_utc") or c.get("superseded_utc")) for c in no_answer_claims(task)]
            if task.get("claim"):
                ends.append((task["claim"], _own_end(task)))
            out += [{"claimed_utc": c["claimed_utc"], "end": end, "task_id": t["task_id"]}
                    for c, end in ends if c.get("claimed_utc") and end]
    return out


def new_chat(state: dict, board, posted: str, claimed: Optional[str], rows: List[dict]) -> Tuple[Optional[str], str]:
    """The entry's new chat for each claim: the time of a new chat the keeper opened with no error between the end of
    the last claim before this one (a lapsed one's lease end or the keeper's release row, the earlier; the task's post
    when there is none) and this claim, or None, with the window. A new
    chat whose release ends that last claim counts though its row is stamped a moment before the release."""
    if not claimed:
        return None, "its claim has no time"
    before = [c for c in ended_claims(board, state, rows) if c["claimed_utc"] < claimed]
    last = max(before, key=lambda c: c["end"]) if before else None
    start = last["end"] if last else posted
    got = [str(k["utc"]) for k in rows if k.get("action") == "new_chat" and not k.get("error") and not k.get("dry_run")
           and str(k.get("utc")) <= claimed and (str(k.get("utc")) >= start
                                                 or (last and k.get("release") == last["task_id"]
                                                     and str(k.get("utc")) >= last["claimed_utc"]))]
    return (max(got) if got else None), f"between {start} and {claimed}"


def stop_reason(state: dict, now: datetime, voids: int = 0) -> Optional[str]:
    """The entry's stop rules, earliest first: every slot over, 7 days from the first post, 2 void reads, or 5 of the first
    round's 9 slots lost or failed."""
    slots = state.get("slots") or []
    if slots and all(s["state"] != OPEN for s in slots):
        return "every slot is answered or lost"
    if state.get("first_post") and now - _utc(state["first_post"]) > timedelta(days=DAYS):
        return f"{DAYS} days have passed since the first post"
    if voids >= VOID_STOP:
        return f"{voids} reads are void: the blinding is redesigned in an amendment first"
    first = [s for s in slots if s["round"] == 1 and (s["state"] == LOST or s.get("task_state") == "failed")]
    if len(first) >= FIRST_ROUND_STOP:
        return f"{len(first)} of the first round's slots are lost or failed"
    return None


def versions_wrong() -> List[str]:
    from llmorch import adjudication
    from tasks import board, kinds
    got = {"kind_version": kinds.LARGE_DIFF_READ_VERSION, "board_version": board.BOARD_VERSION,
           "judge_version": adjudication.JUDGE_VERSION}
    return [f"{k} is {got[k]} where the entry registers {v}" for k, v in REGISTERED.items() if got[k] != v]


def _pins(state: dict) -> dict:
    return state.get("pins") or {}


def _other_code(claim: dict, pins: dict) -> bool:
    return bool(pins.get("code") and claim.get("code") and claim["code"] != pins["code"])


def _end(slot: dict, why: str, now: datetime) -> None:
    slot["tasks"][-1].update(ended=why, ended_utc=now.strftime(STAMP))


def _answer(slot: dict, task: dict, given: dict, now: datetime) -> dict:
    claim = task.get("claim") or {}
    rec = {"task_state": task["state"], "answered_utc": task.get("finished_utc") or now.strftime(STAMP),
           "claimed_utc": claim.get("claimed_utc"), "worker": claim.get("worker"), "code": claim.get("code"),
           "kind_version": task.get("kind_version"), "board_version": task.get("board_version"),
           "judge_version": task.get("judge_version"), "facts": bool(claim.get("facts")), **given}
    slot.update(state=ANSWERED, **rec)
    return rec


PINNED = ("commit", "code", "kind_version", "board_version", "judge_version", "app_version", "model")


def _lose(board, slot: dict, state_now: str, claims: int, say: Say, now: datetime) -> None:
    """A slot whose claims ended 4 times with no answer is lost whatever its task's state: an open or claimed task is
    withdrawn, and the answer of a later claim is never recorded."""
    if state_now in ("open", "claimed"):
        board.withdraw(slot["tasks"][-1]["task_id"], LOST_WHY)
    _end(slot, "lost", now)
    slot["state"] = LOST
    say(f"slot {slot['slot']}: lost after {claims} claims with no answer"
        + (f"; its task is {state_now} on a later claim, not recorded" if state_now in ("done", "failed") else ""))


def step(state: dict, board, given: dict, say: Say, now: Optional[datetime] = None,
         voids: Callable[[dict], int] = lambda state: 0, code_on_disk: Optional[Callable[[], str]] = None,
         keeper: Callable[[], List[dict]] = list) -> str:
    """One step of the posting: record the open slot's answer (before the stop rules, so a read sent is never dropped) or
    end, post again or the next slot, or stop, a stop recorded before cleared once no rule holds. given holds the main
    checkout's commit and the app version and model name given by hand; voids counts the void reads of a state, again
    once an answer is recorded; keeper gives the keeper's action rows, for the new chat before the answer's claim. The 4
    are slot_claims'; a task left open after a claim under another code hash ended is posted again (ended stray).
    Returns stopped, waiting or posted."""
    now, pins = now or datetime.now(timezone.utc), _pins(state)
    slot = next((s for s in state["slots"] if s["state"] == OPEN), None)
    live = slot["tasks"][-1] if slot and slot.get("tasks") and not slot["tasks"][-1].get("ended") else None
    if live:
        state_now = board.peek(live["task_id"])["state"]
        task = raw_task(board, live["task_id"])
        claim = task.get("claim") or {}
        other = _other_code(claim, pins)
        stray = [c for c in no_answer_claims(task) if _other_code(c, pins)]
        claims = len(slot_claims(board, slot, pins))
        if claims >= MAX_CLAIMS:
            _lose(board, slot, state_now, claims, say, now)
            return step(state, board, given, say, now, voids, code_on_disk, keeper)
        if state_now in ("done", "failed") and not other:
            opened, window = new_chat(state, board, live["posted_utc"], claim.get("claimed_utc"), keeper())
            rec = _answer(slot, task, given, now)
            if opened:
                slot["new_chat_utc"] = opened
            else:
                slot["no_new_chat"] = f"no new chat opened with no error in the keeper's actions {window}"
            if not pins:
                state["pins"] = {k: rec.get(k) for k in PINNED}
            changed = [f"{k} {state['pins'][k]} -> {rec.get(k)}" for k in PINNED if rec.get(k) != state["pins"][k]]
            if changed:
                slot["changed"] = changed
            say(f"slot {slot['slot']}: {state_now}" + (f"; changed since the pin: {', '.join(changed)}" if changed else "")
                + (f"; {slot['no_new_chat']} (reported, not void)" if not opened else ""))
            return step(state, board, given, say, now, voids, code_on_disk, keeper)
    why = stop_reason(state, now, voids(state))
    if why:
        if live and board.peek(live["task_id"])["state"] not in FINISHED:
            board.withdraw(live["task_id"], f"{STOPPED_WHY}{why}")
            _end(slot, "stopped", now)
        state["stopped"] = why
        say(f"stopped: {why}")
        return "stopped"
    state.pop("stopped", None)
    if live:
        if state_now in ("claimed", "done", "failed") and other:
            if state_now == "claimed":
                board.withdraw(live["task_id"], f"claimed under board code {claim['code']}; {TAG} reads under {pins['code']}")
            _end(slot, "code", now)
            say(f"slot {slot['slot']}: {live['task_id']} was claimed under code {claim['code']}, not {pins['code']}: "
                "posted again")
        elif state_now == "open" and stray:
            board.withdraw(live["task_id"], f"a claim under board code {stray[-1]['code']} ended with no answer; {TAG} "
                                            f"reads under {pins['code']}")
            _end(slot, "stray", now)
            say(f"slot {slot['slot']}: {live['task_id']} had a claim under code {stray[-1]['code']}, not {pins['code']}, "
                "that ended with no answer: posted again")
        elif state_now == "withdrawn":
            _end(slot, "withdrawn", now)
            say(f"slot {slot['slot']}: {live['task_id']} was withdrawn by another hand: posted again")
        else:
            say(f"slot {slot['slot']}: {state_now}, {claims} claim(s) ended with no answer")
            return "waiting"
    if slot is None:  # pragma: no cover - stop_reason catches it
        return "stopped"
    wrong = versions_wrong()
    if wrong:
        raise ReadError("; ".join(wrong))
    disk = (code_on_disk or _disk_code)()
    if pins.get("code") and disk != pins["code"]:
        raise ReadError(f"the board's code on disk is {disk}, not the pinned {pins['code']}: a claim under it would be "
                        "posted again without end, so nothing is posted")
    repo = state["repos"][str(slot["number"])]
    got = board.submit(KIND, repo["project"], repo["commit"], {"base": repo["base"]}, caller=CALLER, workers=list(WORKERS))
    slot.setdefault("tasks", []).append({"task_id": got["task_id"], "posted_utc": now.strftime(STAMP)})
    state.setdefault("first_post", now.strftime(STAMP))
    say(f"slot {slot['slot']} (round {slot['round']}, {repo['project']}): posted {got['task_id']}")
    return "posted"


def _disk_code() -> str:
    from tasks import board
    return board._code_hash()


def checkout_commit(run: Callable = subprocess.run) -> str:
    return _text(run, ROOT, "rev-parse", "HEAD")


def status(state: dict, say: Say) -> int:
    for s in state.get("slots") or []:
        tasks = ", ".join(t["task_id"] + (f" ({t['ended']})" if t.get("ended") else "") for t in s.get("tasks") or [])
        say(f"{s['slot']:2}. round {s['round']} repo-{s['number']}: {s['state']}"
            + (f" {s.get('task_state')}" if s["state"] == ANSWERED else "") + (f"; {tasks}" if tasks else "")
            + (f"; {s['no_new_chat']}" if s.get("no_new_chat") else ""))
    if state.get("pins"):
        say("pins: " + ", ".join(f"{k} {v}" for k, v in state["pins"].items()))
    if state.get("stopped"):
        say(f"stopped: {state['stopped']}")
    return 0


def _voids(state: dict, board, log: str, zone: str, allowed: List[str]) -> int:
    """The void reads: a read is checked against the log once, its verdict saved in its slot, so a log rotated past an
    early read's window stops no later step."""
    from tasks import lumo_dev_score as sc
    return sum(1 for v in sc.void_check(state, Path(board.dir), Path(log), zone, tuple(allowed), keep=True).values() if v)


def default_keeper_actions() -> Path:
    from tasks.board import records_dir
    return records_dir() / "keeper" / "actions.jsonl"


def keeper_rows(path: Path) -> List[dict]:
    """The keeper's action rows; a keeper that never acted has no file, so no row."""
    try:
        text = Path(path).read_text(encoding="utf-8")
    except FileNotFoundError:
        return []
    return [json.loads(line) for line in text.splitlines() if line.strip()]


def main(argv: Optional[List[str]] = None, say: Say = print) -> int:
    from tasks import keeper_log
    from tasks import lumo_dev_score as sc
    p = argparse.ArgumentParser(prog="python -m tasks.lumo_dev_read", description=__doc__.splitlines()[0])
    p.add_argument("action", choices=("build", "post", "status"),
                   help="build: the nine two-commit repositories under --folder, printing the project entries to add to "
                        "projects.json by hand; post: one step of the 27 slots (record an answer, and whether the "
                        "keeper opened a new chat before its claim, post again a task claimed under another code hash, "
                        "by its live claim or by one that ended with no answer, end a "
                        "slot lost after 4 claims ended with no answer, a claim under another code hash and the claims "
                        "on a task posted again for its live claim under another code hash outside the 4, post the "
                        "next), or every step with --watch, until a stop rule; "
                        "status: each slot and the pins")
    p.add_argument("--folder", help="build: a folder outside every clone for the nine repositories")
    p.add_argument("--source", help="build: the Havne clone the base trees are archived from")
    p.add_argument("--state", help="the slots file (default mcp_records/m90_reads/slots.json)")
    p.add_argument("--app-version", help="post: the Lumo desktop version, as the app shows it")
    p.add_argument("--model", help="post: the model name the app shows")
    p.add_argument("--log", help="post (required): Lumo's log, for the stop at 2 void reads, which no post runs without; "
                                 "each read is checked once, its verdict saved in its slot")
    p.add_argument("--log-timezone", default="utc", choices=keeper_log.TIMEZONES, help="post: the zone the log is stamped in")
    p.add_argument("--allow", nargs="*", default=list(sc.ALLOWED),
                   help=f"post: connectors a read may call (default {' '.join(sc.ALLOWED)})")
    p.add_argument("--keeper-actions", help="post: the keeper's actions.jsonl, for the new chat before each answer's claim "
                                            "(default mcp_records/keeper/actions.jsonl)")
    p.add_argument("--watch", type=float, metavar="SECONDS", help="post: step every SECONDS until a stop rule")
    a = p.parse_args(argv)
    path = Path(a.state) if a.state else default_state()
    state, manifest = load_state(path), load_manifest()
    try:
        if a.action == "build":
            if not (a.folder and a.source):
                raise ReadError("build takes --folder and --source")
            repos = build(Path(a.folder), Path(a.source), manifest)
            state.update(repos=repos)
            state.setdefault("slots", [{**s, "state": OPEN, "tasks": []} for s in plan(manifest)])
            save_state(path, state)
            say("add these entries under \"projects\" in the main checkout's projects.json (nothing here edits it):")
            say(json.dumps(project_entries(repos), indent=2))
            return 0
        if not state.get("repos"):
            raise ReadError(f"{path} holds no repositories: run build first")
        if a.action == "status":
            return status(state, say)
        if not (a.app_version and a.model and a.log):
            raise ReadError("post takes --app-version and --model, as the app shows them, and --log, Lumo's log for the "
                            "stop at 2 void reads")
        from tasks.board import Board
        board = Board()
        actions = Path(a.keeper_actions) if a.keeper_actions else default_keeper_actions()
        while True:
            given = {"commit": checkout_commit(), "app_version": a.app_version, "model": a.model}
            try:
                got = step(state, board, given, say, voids=lambda st: _voids(st, board, a.log, a.log_timezone, a.allow),
                           keeper=lambda: keeper_rows(actions))
            finally:
                save_state(path, state)
            if a.watch is None or got == "stopped":
                return 0
            time.sleep(a.watch)
    except (ReadError, TaskError, OSError, ValueError) as exc:
        say(f"error: {exc}")
        return 1


if __name__ == "__main__":
    sys.exit(main())
