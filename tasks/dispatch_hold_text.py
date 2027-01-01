"""`dispatch hold-text <batch> --body-file F [--title T]`: a person's reworded pull request text for a batch whose own text the prose rules hold. It is checked by the same rules at the command, kept beside fill-holds.json until the next fill opens the pull request with it, and dropped once the pull request is open."""

import contextlib
import json
import os
from pathlib import Path
from typing import Callable, List, Optional

from tasks import dispatch_fill_holds, dispatch_hub, dispatch_state, replace_retry
from tasks.dispatch_config import Config, DispatchError

FILE = "fill-hold-text.json"
Say = Callable[[str], None]


def path(cfg: Config) -> Path:
    return cfg.state_dir / FILE


def read(cfg: Config) -> dict:
    """The kept texts by batch, each {"body", "title", "since"}; none when the file is absent or cannot be read."""
    try:
        data = json.loads(path(cfg).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return {k: v for k, v in data.items() if isinstance(v, dict) and v.get("body")} if isinstance(data, dict) else {}


def _write(cfg: Config, texts: dict) -> None:
    target = path(cfg)
    if not texts:
        target.unlink(missing_ok=True)
        return
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_suffix(f".{os.getpid()}.tmp")
    tmp.write_text(json.dumps(texts, indent=1, sort_keys=True), encoding="utf-8")
    replace_retry.replace(tmp, target)


def get(cfg: Config, batch: str) -> Optional[dict]:
    return read(cfg).get(batch)


def _drop(cfg: Config, gone: Callable[[str], bool]) -> None:
    """Drops each kept text whose batch `gone` names, under the lock, so a text a person keeps meanwhile stays."""
    with contextlib.suppress(OSError), dispatch_fill_holds.locked(path(cfg)):
        texts = read(cfg)
        left = {k: v for k, v in texts.items() if not gone(k)}
        if left != texts:
            _write(cfg, left)


def drop(cfg: Config, batch: str) -> None:
    _drop(cfg, lambda b: b == batch)


def drop_except(cfg: Config, keep: frozenset) -> None:
    """Drops each kept text whose batch is not one still closing (keep): its pull request opened or the batch is gone."""
    _drop(cfg, lambda b: b not in keep)


def lines(cfg: Config) -> List[str]:
    return [f"fill hold text for batch {b}: a reworded body of {len(v['body'].splitlines())} lines"
            + (" and a title" if v.get("title") else "") + f" is waiting since {v.get('since')}; the next fill opens the pull request with it"
            for b, v in sorted(read(cfg).items())]


def keep(cfg: Config, batch: str, body: str, title: Optional[str], say: Say) -> None:
    """Checks the text by the pull request text rules and keeps it for the batch; a text they refuse is named, nothing kept."""
    if not dispatch_fill_holds.read(cfg).get(f"{dispatch_fill_holds.BATCH}{batch}"):
        raise DispatchError(f"batch {batch} has no pull request text held: see `dispatch status` for the held batches")
    if not body.strip():
        raise DispatchError("the body file is empty")
    try:
        dispatch_hub._pull_text(f"the text for batch {batch}", title or None, body)
    except dispatch_hub.TextHeld as held:
        shown = "; ".join(f"{where} line {f.line} {f.rule}: {f.text.strip()[:80]}" for where, f in held.findings[:5])
        raise DispatchError(f"batch {batch}: the text rules refuse this text, nothing kept: {len(held.findings)} findings: {shown}") from held
    with dispatch_fill_holds.locked(path(cfg)):
        texts = read(cfg)
        texts[batch] = {"body": body, "title": title or None, "since": dispatch_state.stamp()}
        _write(cfg, texts)
    say(f"batch {batch}: the text is kept; the next fill opens its pull request with it")


def command(cfg: Config, batch: str, body_file: Optional[str], title: Optional[str], say: Say) -> None:
    if not batch or not body_file:
        raise DispatchError("hold-text needs the batch and --body-file")
    try:
        body = Path(body_file).read_text(encoding="utf-8")
    except OSError as exc:
        raise DispatchError(f"cannot read the body file: {exc}") from exc
    keep(cfg, batch, body, (title or "").strip() or None, say)
