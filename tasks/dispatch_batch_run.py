"""A batch at a member's exit and at a fill: the batch branch moved to the member's push, a member that ended another way taken out, and the one draft pull request opened when the batch closes (ADR-0169)."""

import copy
import os
import subprocess
from pathlib import Path
from typing import Callable, List, Optional

from tasks import (
    dispatch_batch,
    dispatch_batch_areas,
    dispatch_batch_rebuild,
    dispatch_batch_text,
    dispatch_fill_holds,
    dispatch_fold,
    dispatch_hold_text,
    dispatch_job,
    dispatch_push,
    dispatch_push_guard,
    dispatch_readback,
    dispatch_state,
    stop_writes,
)
from tasks.dispatch_config import Config
from tasks.dispatch_hub import Hub, HubError, TextHeld
from tasks.stop_writes import WritesStopped

Say = Callable[[str], None]
TITLE_CHARS = 100
NOTE_CHARS = 200


def take_body(tree: Path, rec: dict) -> str:
    """The member's part of the pull request body, read from its body file and the file removed; the item's text when it wrote none."""
    path = tree / dispatch_job.BODY_FILE
    try:
        text = path.read_text(encoding="utf-8").strip()
        path.unlink()
    except OSError:
        text = ""
    return text or rec["text"]


def _own_commits(tree: Path, since: str, head: str, run: Callable) -> Optional[int]:
    out = run(["git", "-C", str(tree), "rev-list", "--count", f"{since}..{head}"], capture_output=True, text=True,
              encoding="utf-8", check=False)
    text = (out.stdout or "").strip()
    return int(text) if out.returncode == 0 and text.isdigit() else None


def _git(tree: Path, run: Callable, *args: str, **kw) -> tuple:
    out = run(["git", "-C", str(tree), *args], capture_output=True, text=True, encoding="utf-8", check=False, **kw)
    return out.returncode, (out.stdout or "").strip()


def _replay(tree: Path, base: str, head: str, run: Callable) -> tuple:
    """(the head base..head gives replayed onto base, the refusal): each commit merged onto the one before with its own
    parent as the merge base and recommitted with its author and message; refused at a merge commit, at a conflict, or when
    the replayed tree is not the job's tree, since then the job dropped or changed work of the batch head."""
    code, text = _git(tree, run, "rev-list", "--reverse", "--parents", f"{base}..{head}")
    rows = [line.split() for line in text.splitlines()]
    if code != 0 or not rows or any(len(row) != 2 for row in rows):
        return head, f"its commits past {base[:7]} cannot be read as a line of single-parent commits"
    at = base
    for commit, parent in rows:
        code, out = _git(tree, run, "merge-tree", "--write-tree", f"--merge-base={parent}", at, commit)
        code_meta, meta = _git(tree, run, "show", "-s", "--date=raw", "--format=%an%x00%ae%x00%ad%x00%B", commit)
        parts = meta.split("\0", 3)
        if code != 0 or not out or code_meta != 0 or len(parts) != 4:
            return head, f"its commit {commit[:7]} does not apply on {base[:7]}"
        name, email, date, message = parts
        env = {**os.environ, "GIT_AUTHOR_NAME": name, "GIT_AUTHOR_EMAIL": email, "GIT_AUTHOR_DATE": date}
        code, at = _git(tree, run, "commit-tree", out.split()[0], "-p", at, "-F", "-", input=message + "\n", env=env)
        if code != 0 or not at:
            return head, f"its commit {commit[:7]} could not be recommitted on {base[:7]}"
    if _git(tree, run, "rev-parse", f"{at}^{{tree}}")[1] != _git(tree, run, "rev-parse", f"{head}^{{tree}}")[1]:
        return head, (f"its commits replayed onto {base[:7]} do not give its tree: it dropped or changed work of the batch "
                      "head (an amend or a rebase of it?)")
    return at, ""


def onto_batch_head(tree: Path, target: str, head: str, run: Callable) -> tuple:
    """(the head to push, the refusal) for a member that starts from the batch branch: its own head while that holds the
    batch head; else its commits past the batch head replayed onto it (see _replay), as when the job amended the batch
    head and folded its work into it. An unread batch head leaves the head as it is, for the push to judge."""
    _git(tree, run, "fetch", "--quiet", "origin", target)
    code, base = _git(tree, run, "rev-parse", "--verify", "--quiet", f"origin/{target}^{{commit}}")
    if code != 0 or not base or base == head or _git(tree, run, "merge-base", "--is-ancestor", base, head)[0] != 1:
        return head, ""
    return _replay(tree, base, head, run)


def _forward(cfg: Config, tree: Path, head: str, target: str, run: Callable, where: str = dispatch_push.RUNNER) -> Optional[str]:
    """The batch branch pushed to the head with no force, so git refuses anything but a fast-forward; the failure, or None.
    The runner pushes from the member's tree with the repository's own hooks in place of the job's push guard, which refuses
    every ref but the job's own branch, the batch branch included (ADR-0143, Push guard). Its tries and limit are those of
    `where` (dispatch_push.push_from): the member's own runner tries a timed-out push again alone under the hook limit, a
    person's recheck tries once under it, and under the start lock it is one short try, only when precheck has no long run
    to make."""
    try:
        hooks = dispatch_push_guard.own_hooks(cfg.repo, run)
    except dispatch_push_guard.GuardError as exc:
        return str(exc)
    argv = ["git", "-C", str(tree), "-c", f"core.hooksPath={hooks.as_posix()}", "push", "origin", f"{head}:refs/heads/{target}"]
    _, failed = dispatch_push.push_from(where, tree, argv, target, head, hooks, run)
    return failed[:NOTE_CHARS] or None


def push_only(rec: dict) -> bool:
    """Whether the record is a batch member blocked only because its push to the batch branch did not finish: its work is
    committed, so what is due is that push again, never a task round."""
    note = str(rec.get("note") or "")
    return (rec["kind"] == "task" and rec["state"] == "blocked" and bool(rec.get("batch")) and bool(rec.get("head"))
            and bool(rec.get("worktree")) and "did not fast-forward" in note and dispatch_push.NOT_DONE in note)


def push_blocked(records: List[dict]) -> List[dict]:
    """The newest record of each item when it is a push-only block (push_only): the member stays in its batch, which waits
    for it as for a member whose retry is due, so a person's `dispatch recheck` still finds it there."""
    return [r for r in dispatch_state.latest_per_item(records) if push_only(r)]


def finish(cfg: Config, rec: dict, pushed: Optional[str], run: Callable, head_of: Callable, landed: bool = False,
           where: str = dispatch_push.RUNNER) -> dict:
    """A batch member's end: `batched` once its pushed head has a commit of its own, its tree is clean and the batch branch
    fast-forwarded to that head and reads back there; else blocked with the reason, the batch branch not moved. A push that
    timed out or failed counts as done when origin's batch branch holds the head; `landed` skips the push for a member whose
    earlier push is known to have landed (`dispatch recheck`), and so does a resumed round that went on from the head the
    batch branch already held (`landed_head`) and pushed nothing past it. A member from the batch branch whose head no longer
    holds the batch head (it amended or rebased it) has its commits replayed onto the batch head first, and the replayed head
    is the one pushed and kept (`replayed_from` names the job's own), or it is blocked when the replay fails its tree check.
    `where` says who pushes (dispatch_push.push_from): the member's own runner by default."""
    tree = Path(rec["worktree"])
    text = rec.get("body") if landed and rec.get("body") else take_body(tree, {**rec, "text": rec.get("body") or rec["text"]})
    target = dispatch_batch.branch(rec["batch"])
    if not pushed:
        return {"state": "blocked", "note": "the batch job pushed no branch"}
    if dispatch_job.dirty(tree, run):
        return {"state": "blocked", "head": pushed, "note": f"the batch branch {target} was not moved"}
    since = f"origin/{rec.get('base') or cfg.trunk}"
    went_on = bool(rec.get("landed_head")) and pushed == rec["landed_head"] \
        and dispatch_readback.holds(tree, target, pushed, run)
    landed = landed or went_on
    if not went_on and _own_commits(tree, since, pushed, run) == 0:
        return {"state": "blocked", "head": pushed, "note": f"the batch job pushed no commit of its own past {since}"}
    why = stop_writes.reason(project=cfg.project, repo=cfg.github)
    if why:
        return {"state": "blocked", "head": pushed, "note": f"the batch branch {target} was not moved: {why}"}
    head, refused = (pushed, "") if landed or rec.get("base") != target else onto_batch_head(tree, target, pushed, run)
    if refused:
        return {"state": "blocked", "head": pushed, "body": text, "note": f"the batch branch {target} was not moved: {refused}"}
    failed = None if landed else _forward(cfg, tree, head, target, run, where)
    if failed:
        transient = dispatch_push.BLOCK if failed.startswith(dispatch_push.NOT_DONE) else "rejected" not in failed
        return {"state": "blocked", "head": pushed, "transient": transient, "body": text,
                "note": f"the batch branch {target} did not fast-forward to {head[:7]}: {failed}"}
    now = head_of(tree, target, run)
    if now != head:
        return {"state": "blocked", "head": pushed,
                "note": f"moved: the batch branch head {str(now)[:7]} is not the job's push {head[:7]}"}
    replayed = {"replayed_from": pushed} if head != pushed else {}
    return {"state": dispatch_batch.DONE, "head": head, "body": text, "note": None, **replayed}


RETRY_ENDS = ("stopped", "blocked", "failed", "lost", "unfinished")
STILL = "still blocked"


def _retry_of_blocked(rec: dict, records: list, run: Callable) -> tuple:
    """(the blocked round, the retry round, the refusal) when the newest record is a retry of a blocked round: the retry must
    have ended (a stop, a block, a fault) with no push and no commit past the blocked round's head. Not a retry: (rec, None, "")."""
    before = next((r for r in records if r["item"] == rec["item"] and r["round"] == rec["round"] - 1), None)
    if before is None or before["state"] != "blocked" or rec.get("retry") not in dispatch_state.AUTO_RETRIES:
        return rec, None, ""
    item, head = rec["item"], before.get("head") or ""
    if rec["state"] not in RETRY_ENDS:
        return rec, None, f"{item}: its retry round {rec['round']} is {rec['state']}, not ended: no recheck"
    tree = rec.get("worktree")
    ahead = _own_commits(Path(tree), head, "HEAD", run) if tree and Path(tree).is_dir() else 0
    if rec.get("head") != before.get("head") or ahead != 0:
        return rec, None, f"{item}: its retry round {rec['round']} pushed or committed past {head[:7]}: no recheck, read it first"
    return before, rec, ""


def _member(rec: dict, records: list, run: Callable) -> tuple:
    """(the blocked round, the retry round or None, the refusal) a recheck of the newest record works on (_retry_of_blocked),
    refused unless the blocked round is a push-only block (push_only)."""
    rec, retry, refused = _retry_of_blocked(rec, records, run)
    if not refused and not push_only(rec):
        refused = f"{rec['item']}: not a batch member blocked on a push that did not finish: no recheck"
    return rec, retry, refused


def _landed(rec: dict, run: Callable) -> bool:
    return dispatch_readback.holds(Path(rec["worktree"]), dispatch_batch.branch(rec["batch"]), rec["head"], run)


def _settle(cfg: Config, rec: dict, retry: Optional[dict], changes: dict, landed: bool) -> str:
    """The rechecked member written `batched` with finish's changes, its retry round, if any, `dropped` under it; the line."""
    rec.update(changes, transient=None, rechecked=dispatch_state.stamp(), **({} if landed else {"repushed": True}))
    dispatch_state.write(cfg.state_dir, rec)
    if retry is not None:
        retry.update(state="dropped", dropped_why=f"settled under round {rec['round']} by its recheck", dropped=dispatch_state.stamp(),
                     settled_under=rec["round"])
        dispatch_state.write(cfg.state_dir, retry)
    how = "a recheck of the batch branch" if landed else "its push alone was tried again"
    return f"{rec['item']}: batched at {rec['head'][:7]} after {how}"


def recheck(cfg: Config, rec: dict, run: Callable, head_of: Callable, records: Optional[list] = None) -> str:
    """A member blocked because its push to the batch branch did not finish, whose tree is clean, finished as `batched` with
    `finish`'s checks and no agent, under the start lock (a fill's or an event's retry pass, and by_hand once origin holds
    the head): with no push when origin's batch branch now holds its head, else with that push alone, one short try and
    only when precheck has no long run to make (dispatch_push.LOCKED); the line saying what happened. The record is written
    only when it ends batched, and no retry is counted. When the newest record is the automatic retry of that blocked round,
    ended with no push and no commit past the blocked head, the blocked round is rechecked and the retry round is written
    `dropped`, settled under it and out of the reads (ADR-0143, Push guard)."""
    rec, retry, refused = _member(rec, records or [], run)
    if refused:
        return refused
    landed = _landed(rec, run)
    changes = finish(cfg, rec, rec["head"], run, head_of, landed=landed, where=dispatch_push.LOCKED)
    if changes["state"] != dispatch_batch.DONE:
        return f"{rec['item']}: {STILL}: {changes.get('note')}"
    return _settle(cfg, rec, retry, changes, landed)


def by_hand(cfg: Config, item: str, run: Callable, head_of: Callable, lock: Callable = dispatch_state.start_lock) -> Optional[str]:
    """`dispatch recheck <item>`, a person's: `recheck` with its push made with the start lock released, one try under the
    hook limit (dispatch_push.HAND), so no fill or event pass waits on the precheck that push runs. The records are read and
    the member checked under the lock, and one whose head origin's batch branch already holds is finished there with no
    push. Else the lock is let go for `finish`'s checks and the push, then taken again, and the member is written batched
    only while its blocked round and its retry round read as they did before the push; else the line says the record moved
    and nothing is written. None when the item has no record."""
    with lock(cfg.state_dir):
        records = dispatch_state.read_all(cfg.state_dir)
        rec = dispatch_state.latest(records, item)
        if rec is None:
            return None
        blocked, retry, refused = _member(rec, records, run)
        if refused or _landed(blocked, run):
            return refused or recheck(cfg, rec, run, head_of, records)
        seen = copy.deepcopy((blocked, retry))
    changes = finish(cfg, copy.deepcopy(blocked), blocked["head"], run, head_of, where=dispatch_push.HAND)
    if changes["state"] != dispatch_batch.DONE:
        return f"{item}: {STILL}: {changes.get('note')}"
    with lock(cfg.state_dir):
        records = dispatch_state.read_all(cfg.state_dir)
        rec = dispatch_state.latest(records, item)
        blocked, retry, refused = _member(rec, records, run) if rec is not None else (None, None, "no record")
        if refused or (blocked, retry) != seen:
            return (f"{item}: its push landed at {changes['head'][:7]}, but its record changed while the push ran, so nothing "
                    f"was written: read `dispatch status`, then run `dispatch recheck {item}` again")
        return _settle(cfg, blocked, retry, changes, False)


def push_retried(records: List[dict]) -> List[dict]:
    """The newest record of each item when it is an ended automatic retry round of a push-only block (push_only) that pushed
    and committed nothing past the blocked head: `recheck` finishes it as the push alone, with no further round. A retry
    round a fill already tried that way (`repushed`) is a person's to finish, so no later pass pushes it again."""
    found = []
    for rec in dispatch_state.latest_per_item(records):
        before = next((r for r in records if r["item"] == rec["item"] and r["round"] == rec["round"] - 1), None)
        if (before is not None and push_only(before) and rec.get("retry") in dispatch_state.AUTO_RETRIES
                and rec["state"] in RETRY_ENDS and not rec.get("repushed")):
            found.append(rec)
    return found


def repush(cfg: Config, rec: dict, run: Callable, head_of: Callable) -> Optional[str]:
    """A push-only block (push_only) at the automatic retry, which runs under the start lock: the push alone, with no model
    and no new round, one try under the short limit and only when precheck has no long run to make (dispatch_push.LOCKED),
    so no fill or event pass waits on a precheck run; the line when it ends batched, else None with the record blocked for
    a person with the `dispatch recheck` line (HAND), the reason kept and no retry left."""
    changes = finish(cfg, rec, rec["head"], run, head_of, where=dispatch_push.LOCKED)
    if changes["state"] == dispatch_batch.DONE:
        rec.update(changes, transient=None, repushed=dispatch_state.stamp())
        dispatch_state.write(cfg.state_dir, rec)
        return f"{rec['item']}: batched at {rec['head'][:7]} after its push alone was tried again"
    rec.update(transient=None, repushed=dispatch_state.stamp(), body=changes.get("body") or rec.get("body"),
               note=f"{changes.get('note')}; no round started: {by_hand_line(rec['item'])}")
    return None


def by_hand_line(item: str) -> str:
    """What a person runs for a push-only block a fill or an event pass left (by_hand)."""
    return (f"run `dispatch recheck {item}`, which pushes it once under the hook limit with no start lock held, or push it "
            "by hand and run that")


def title(good: List[dict]) -> str:
    """The first member's title, the first line of its body part, with the count of the other members."""
    text = good[0].get("body") or good[0]["item"]
    first = next((ln.strip("# ").strip() for ln in text.splitlines() if ln.strip("# ").strip()), good[0]["item"])
    more = f" (+{len(good) - 1} more)" if len(good) > 1 else ""
    return first[:TITLE_CHARS - len(more)] + more


def body(good: List[dict]) -> str:
    return "\n\n".join(f"## {r['item']}\n\n{(r.get('body') or r['text']).strip()}" for r in good) + "\n"


def _create(cfg: Config, hub: Hub, target: str, good: List[dict], run: Callable, batch: str = "") -> int:
    """The pull request opened with the drafted title and body, or with the text a person gave (dispatch_hold_text); when the
    text check refuses them, once more with the model names out of the body and, when the title was refused, the title of the
    batch's first commit. What it still refuses raises TextHeld."""
    drafted, text = title(good), body(good)
    given = dispatch_hold_text.get(cfg, batch) if batch else None
    if given:
        drafted, text = given.get("title") or drafted, given["body"]
    try:
        return hub.create(target, drafted, text, cfg.trunk, [])
    except TextHeld as held:
        cleaned = dispatch_batch_text.strip_models(text)
        subject = drafted
        if any(where == "title" for where, _ in held.findings):
            subject = dispatch_batch_text.commit_title(cfg.repo, cfg.trunk, good[-1].get("head"), run) \
                or dispatch_batch_text.strip_models(drafted).strip() or good[0]["item"]
            more = f" (+{len(good) - 1} more)" if len(good) > 1 else ""
            subject = subject[:TITLE_CHARS - len(more)] + more
        if (subject, cleaned) == (drafted, text):
            raise
        return hub.create(target, subject, cleaned, cfg.trunk, [])


def open_pull(cfg: Config, hub: Hub, batch: str, good: List[dict], notify: Optional[Callable], say: Say,
              run: Callable = subprocess.run) -> Optional[int]:
    """The batch's one draft pull request, from the batch branch: opened, or the open one of that branch taken. Every member's
    record gets its number, and the newest member's becomes the pull request's record: `draft`, on the batch branch, which
    starts from the trunk, so a later round of it compares against the trunk, and holding every member's inputs, in member order. A title or body the text check refuses is cleaned
    once (_create); a refusal that remains is a fill hold (dispatch_fill_holds), shown in status and told to the coordinator once."""
    target = dispatch_batch.branch(batch)
    lead = good[-1]
    try:
        found = hub.for_branch(target)
        number = found[0] if found else _create(cfg, hub, target, good, run, batch)
    except (HubError, WritesStopped) as exc:
        say(f"batch {batch}: its pull request is not open yet: {exc}")
        if isinstance(exc, TextHeld):
            dispatch_fill_holds.put(cfg, f"{dispatch_fill_holds.BATCH}{batch}", str(exc), notify)
        return None
    dispatch_fill_holds.clear(cfg, f"{dispatch_fill_holds.BATCH}{batch}")
    dispatch_hold_text.drop(cfg, batch)
    names = ", ".join(r["item"] for r in good)
    inputs = list(dict.fromkeys(p for r in good for p in r.get("inputs") or ()))
    for rec in good:
        rec["pr"] = number
        if rec is lead:
            rec.update(state="draft", member_branch=rec["branch"], branch=target, base=None, note=None)
            if inputs:
                rec["inputs"] = inputs
            if notify:
                notify(f"dispatch:batch:{batch}:draft", f"batch {batch} #{number} draft: {names}")
                rec["reported"] = dispatch_state.stamp()
        dispatch_state.write(cfg.state_dir, rec)
    say(f"batch {batch}: #{number} draft for {names}")
    return number


def settle(cfg: Config, records: List[dict], items: list, hub: Optional[Hub], notify: Optional[Callable], say: Say,
           waits: tuple = (), landed: frozenset = frozenset(), known: frozenset = frozenset(), admit: Optional[Callable] = None,
           run: Callable = subprocess.run) -> None:
    """Each batch with no job at work: a member that did not end batched leaves it and goes on as a job of its own on its own
    branch, and a batch that closes gets its pull request for the members before that one. A batch with a member dropped as
    landed is rebuilt without it first, and a batch pull request has its conflicts with the trunk read for status. With
    `dispatch.fold_areas`, batches that are ready to close together get one pull request, and one may wait for another
    (dispatch_batch_areas)."""
    closing, ready = set(), []
    dispatch_batch_rebuild.rebuild(cfg, records, say, run)
    for verdict in dispatch_batch.review(records, items, cfg.batch_max, waits, landed=landed, caps=dispatch_fold.caps(cfg), known=known,
                                         per_area=cfg.areas(), admit=admit, age_h=cfg.batch_age_h):
        for rec in verdict.left:
            rec.update(batch=None, left_batch=verdict.batch, left_from=verdict.good[-1].get("head") if verdict.good else None)
            dispatch_state.write(cfg.state_dir, rec)
            say(f"{rec['item']} left batch {verdict.batch} ({rec['state']}): it goes on as a job of its own on {rec['branch']}")
        if verdict.close and verdict.good and hub is not None:
            ready.append(verdict)
    for batch, good in dispatch_batch_areas.plan(cfg, records, ready, say, run):
        closing.add(batch)
        open_pull(cfg, hub, batch, good, notify, say, run)
    if hub is not None:
        dispatch_fill_holds.clear_batches(cfg, frozenset(closing))
        dispatch_hold_text.drop_except(cfg, frozenset(closing))
    dispatch_batch_rebuild.conflicts(cfg, records, run)
