"""`dispatch mark`: a job pull request folded into another or held for merge order, which max_open does not count (ADR-0143)."""

from typing import Callable, List, Optional

from tasks import dispatch_state
from tasks.dispatch_config import Config, DispatchError


def _number(target: str, records: List[dict]) -> int:
    if target.isdigit():
        return int(target)
    rec = dispatch_state.latest(records, target)
    if rec is None or not rec.get("pr"):
        raise DispatchError(f"{target!r} is no pull request number and no job with a pull request: give #N as N, or an item id")
    return int(rec["pr"])


def mark(cfg: Config, target: str, kind: Optional[str], why: str, clear: bool, say: Callable[[str], None]) -> None:
    """Sets or clears the mark on every record of the pull request; max_open stops counting a marked one at the next plan.
    The records are read under the start lock and each is read again just before its write, so a record whose state changed
    since (a runner's close) is not written back as it was; that runner keeps the mark when it closes (keep_marks)."""
    if bool(kind) == clear:
        raise DispatchError(f"mark takes --as {'|'.join(dispatch_state.CAP_SKIPS)} to set a mark, or --clear to remove it, not both or neither")
    with dispatch_state.start_lock(cfg.state_dir):
        records = dispatch_state.read_all(cfg.state_dir)
        number = _number(target, records)
        found = [r for r in records if r.get("pr") == number]
        if not found:
            raise DispatchError(f"#{number} is not a dispatcher job's pull request")
        for rec in found:
            rec = dispatch_state.on_disk(cfg.state_dir, rec) or rec
            if clear:
                rec.pop("cap_skip", None)
                rec.pop("cap_skip_why", None)
            else:
                rec.update(cap_skip=kind, cap_skip_why=why.strip() or None)
            dispatch_state.write(cfg.state_dir, rec)
    said = "counts against max_open again" if clear else f"marked {kind}: max_open no longer counts it" + (f" ({why.strip()})" if why.strip() else "")
    say(f"#{number} ({', '.join(sorted({r['item'] for r in found}))}) {said}")
