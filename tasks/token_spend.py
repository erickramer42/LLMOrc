"""Spend from the client's session transcripts at a prices table, by project and by kind (job, session); no model."""

import json
from collections import Counter, defaultdict
from datetime import datetime
from pathlib import Path
from typing import Dict, Iterable, List, NamedTuple, Optional, Sequence, Tuple

from tasks.client_adapter import PRICED
from tasks.dispatch_budget import price_of

JOB, SESSION, OTHER = "job", "session", "other"


class Message(NamedTuple):
    """One assistant message: when it was written, the session's folder, the transcript file, the model and its usage."""
    at: datetime
    cwd: str
    path: str
    model: str
    usage: dict


class Place(NamedTuple):
    """Where a project's work runs: its checkout (interactive sessions) and its job worktrees' root."""
    project: str
    repo: str
    jobs: str


def _norm(text: str) -> str:
    return str(text).replace("\\", "/").rstrip("/").lower()


def messages(root: Path, since: datetime, until: Optional[datetime] = None) -> List[Message]:
    """The assistant messages written from `since` (to `until`) in every transcript under `root`, each message id once; a
    transcript last changed before `since`, a line that is no JSON and a file that cannot be read are left out."""
    seen: Dict[str, Message] = {}
    for f in root.rglob("*.jsonl") if root.is_dir() else []:
        try:
            if f.stat().st_mtime < since.timestamp():
                continue
            text = f.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        for line in text.splitlines():
            if '"usage"' not in line or '"assistant"' not in line:
                continue
            try:
                e = json.loads(line)
                m = e.get("message") or {}
                u, mid = m.get("usage"), m.get("id")
                at = datetime.fromisoformat(str(e["timestamp"]).replace("Z", "+00:00")).astimezone()
            except (ValueError, KeyError, TypeError, AttributeError):
                continue
            if e.get("type") != "assistant" or not isinstance(u, dict) or not mid or at < since or (until and at >= until):
                continue
            old = seen.get(mid)
            if old and (old.usage.get("output_tokens") or 0) >= (u.get("output_tokens") or 0):
                continue
            seen[mid] = Message(at, str(e.get("cwd") or ""), str(f), str(m.get("model") or ""), u)
    return sorted(seen.values(), key=lambda m: m.at)


def cost(prices, model: str, usage: dict) -> Optional[float]:
    """The message's USD at the per-million-token prices of its model class (dispatch.prices); None when no class matches."""
    table = price_of(prices, model)
    if not table:
        return None
    return sum((usage.get(key) or 0) * table.get(kind, 0.0) for kind, key in PRICED.items()) / 1_000_000


def place(msg: Message, places: Sequence[Place]) -> Tuple[str, str]:
    """The project and kind of a message: a job when its folder is under a project's job root, a session when under its
    checkout (a session's helpers and worktrees with it), else the other project and kind."""
    cwd = _norm(msg.cwd)
    for p in places:
        if p.jobs and (cwd == p.jobs or cwd.startswith(p.jobs + "/")):
            return p.project, JOB
    for p in places:
        if p.repo and (cwd == p.repo or cwd.startswith(p.repo + "/")):
            return p.project, SESSION
    return OTHER, OTHER


def places(pairs: Iterable[Tuple[str, object, object]]) -> List[Place]:
    """Places from (project, checkout, job root), the longest job root and checkout first so a nested one wins."""
    out = [Place(name, _norm(repo) if repo else "", _norm(jobs) if jobs else "") for name, repo, jobs in pairs]
    return sorted(out, key=lambda p: -max(len(p.jobs), len(p.repo)))


class Split(NamedTuple):
    """USD by (project, kind), and the messages no price matched, by model."""
    usd: Dict[Tuple[str, str], float]
    unpriced: Counter


def split(msgs: Iterable[Message], where: Sequence[Place], prices) -> Split:
    usd: Dict[Tuple[str, str], float] = defaultdict(float)
    unpriced: Counter = Counter()
    for m in msgs:
        c = cost(prices, m.model, m.usage)
        if c is None:
            unpriced[m.model or "none"] += 1
            continue
        usd[place(m, where)] += c
    return Split(dict(usd), unpriced)
