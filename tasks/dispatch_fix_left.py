"""The end of a fix round that settles at the head it started from (#679): its body file applied, report_to told of each pre-read finding it left, and its unexplained blockers kept as `left`."""

import hashlib
from pathlib import Path
from typing import Callable, List, Optional

from tasks import dispatch_preread, dispatch_secrets, dispatch_state
from tasks.dispatch_config import Config
from tasks.dispatch_end import COLD, DESIGN
from tasks.dispatch_hub import Hub, HubError, Pull
from tasks.dispatch_unpushed import BODY_FILE
from tasks.stop_writes import WritesStopped

NO_REASON = "no reason given"
APPLIED, UNCHANGED, SAME, REFUSED = "applied", "unchanged", "same", "refused"
REASON_CHARS = 200
Notify = Callable[[str, str], str]


def _text(tree: Optional[Path]) -> Optional[str]:
    """The worktree's body file, None when there is none, it is a link or it cannot be read."""
    path = Path(tree) / BODY_FILE if tree else None
    if path is None or path.is_symlink() or not path.is_file():
        return None
    try:
        return path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return None


def body_sha(tree: Optional[Path]) -> Optional[str]:
    """The sha-256 of the worktree's body file (_text), None when there is none; a fix round keeps it as `start_body`."""
    text = _text(tree)
    return None if text is None else hashlib.sha256(text.encode("utf-8")).hexdigest()


def _plain(text: str) -> str:
    return (text or "").replace("\r\n", "\n").strip()


def _bare(text: str) -> str:
    """The body without its Design intent and cold-read lines, which the runner writes itself."""
    return "\n".join(ln for ln in _plain(text).split("\n") if not DESIGN.match(ln) and not COLD.match(ln)).strip()


def _wanted(text: str, body: str) -> str:
    """The file's text with the Design intent line and the cold-read line the body on GitHub holds kept first and last."""
    lines = _plain(body).split("\n")
    intent = [ln for ln in lines if DESIGN.match(ln)][:1]
    cold = [ln for ln in lines if COLD.match(ln)][-1:]
    return "\n\n".join(p for p in (*intent, _bare(text), *cold) if p)


def _apply(hub: Hub, rec: dict, pull: Pull, tree: Optional[Path]) -> str:
    """The body file written as the pull request body when the round changed it (its sha is not the round's `start_body`; a
    record with no `start_body` applies nothing) and it differs from the body on GitHub, through the secret scan and the
    body's text check (hub.edit_body, TextHeld) and read back. APPLIED, UNCHANGED, SAME, or REFUSED with the reason."""
    text = _text(tree)
    if text is None or "start_body" not in rec or body_sha(tree) == rec["start_body"]:
        return UNCHANGED
    if _bare(text) == _bare(pull["body"]):
        return SAME
    want = _wanted(text, pull["body"])
    leaks = dispatch_secrets.scan_text("the body", want)
    if leaks:
        return f"{REFUSED}: {'; '.join(leak.said() for leak in leaks[:3])}"
    try:
        hub.edit_body(pull["number"], want + "\n")
        fresh = hub.view(pull["number"])
    except (HubError, WritesStopped) as exc:
        return f"{REFUSED}: {exc}"
    if _plain(fresh["body"]) != want:
        return f"{REFUSED}: the body did not read back as written"
    return APPLIED


def _findings(rec: dict, records: List[dict], head: str) -> List[dict]:
    """The pre-read findings at `head` of the pull request's newest other record whose pre-read found some there."""
    mine = (rec.get("item"), rec.get("round"))
    reads = [r for r in records if r.get("pr") == rec.get("pr") and (r.get("item"), r.get("round")) != mine
             and (r.get("pre_read") or {}).get("state") == dispatch_preread.FINDINGS and r["pre_read"].get("head") == head]
    return list(max(reads, key=dispatch_state.newest)["pre_read"].get("findings") or []) if reads else []


def _reason(where: str, texts: List[str]) -> Optional[str]:
    """The first line of `texts` that names the finding at `where` (file:line) or its file's base name and line."""
    short = f"{Path(where.rsplit(':', 1)[0]).name}:{where.rsplit(':', 1)[-1]}"
    for text in texts:
        for line in _plain(text).split("\n"):
            if dispatch_preread._names(line, where) or dispatch_preread._names(line, short):
                return line.strip().lstrip("-* ").strip()[:REASON_CHARS]
    return None


def settle(hub: Hub, rec: dict, pull: Pull, tree: Optional[Path], records: List[dict], notify: Optional[Notify]) -> dict:
    """The fix round's change when it settles at the head it started from: the body file applied (_apply); one message to
    report_to, before anything makes the pull request ready or arms it, that names each pre-read finding at that head with
    the reason the body file or the body gives for it, else NO_REASON, and a refused body; `left` names the blockers with
    no reason given, which hold the arm until a push, a drop or a hand check (dispatch_preread.left_held)."""
    head = rec["head"]
    body = _apply(hub, rec, pull, tree)
    texts = [t for t in (_bare(t or "") for t in ((_text(tree) if body != UNCHANGED else None), pull["body"])) if t]
    said, blockers = [], []
    for found in _findings(rec, records, head):
        where = f"{found.get('file')}:{found.get('line')}"
        why = _reason(where, texts)
        blocker = found.get("severity") != dispatch_preread.CONCERN
        if blocker and why is None:
            blockers.append(where)
        said.append(f"{where} ({'blocker' if blocker else 'concern'}): {why or NO_REASON}")
    refused = body.startswith(REFUSED)
    if (said or refused) and notify is not None:
        lines = [f"{rec['item']} #{pull['number']} fix round {rec.get('round')} ended at {head[:7]} with no push",
                 *(f"left {line}" for line in said),
                 *([f"{BODY_FILE} not applied, {body}"] if refused else [])]
        notify(f"dispatch:{rec['item']}:{rec.get('round')}:left", "\n".join(lines))
    return {"left": {"head": head, "blockers": blockers}, "left_body": body}


def start(rec: dict, tree: Path) -> dict:
    """A fix round's `start_body` (body_sha) as it starts; nothing for another round."""
    return {"start_body": body_sha(tree)} if rec["kind"] == "fix" else {}


def at_end(cfg: Config, hub: Hub, rec: dict, settled: bool, notify: Optional[Notify]) -> dict:
    """settle, its change also made on `rec`, for a fix round with a pull request and no report that `settled` (it ended,
    clean, at the head it started from) on the pull request as GitHub gives it and the dispatcher's records; {} for another
    round and when either cannot be read."""
    if not settled or not rec.get("pr") or rec.get("report"):
        return {}
    try:
        pull = hub.view(rec["pr"])
        records = dispatch_state.read_all(cfg.state_dir)
    except (HubError, OSError, ValueError):
        return {}
    if pull["state"] != "OPEN":
        return {}
    out = settle(hub, rec, pull, Path(rec["worktree"]) if rec.get("worktree") else None, records, notify)
    rec.update(out)
    return out
