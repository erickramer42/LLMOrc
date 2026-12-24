"""`dispatch requeue`: a dropped job's item runs again under the same id, the dropped records kept as superseded."""

from typing import Callable

from tasks import dispatch_state
from tasks.dispatch_config import Config, DispatchError


def _old_id(item_id: str, records: list) -> str:
    """The id the superseded records take: the item's id with -was<n>, the first n no record uses."""
    used = {r["item"] for r in records}
    n = 1
    while f"{item_id}-was{n}" in used:
        n += 1
    return f"{item_id}-was{n}"


def requeue(cfg: Config, item_id: str, why: str, say: Callable[[str], None], dry_run: bool = False) -> None:
    if not why.strip():
        raise DispatchError('requeue needs --why "<text>"')
    with dispatch_state.start_lock(cfg.state_dir):
        records = dispatch_state.read_all(cfg.state_dir)
        mine = [r for r in records if r["item"] == item_id]
        latest = dispatch_state.latest(records, item_id)
        if latest is None:
            raise DispatchError(f"no job record for {item_id!r}")
        if latest["state"] != "dropped":
            raise DispatchError(f"{item_id} is {latest['state']}: only a dropped job can be requeued (dispatch drop {item_id} --why <text> first)")
        if any(r.get("batch") for r in mine):
            raise DispatchError(f"{item_id} ran in a batch: retag its line with a new slug= instead")
        new_id = _old_id(item_id, records)
        if dry_run:
            say(f"{item_id} would be requeued: its {len(mine)} record{'s' if len(mine) != 1 else ''} kept as {new_id}, "
                f"fill starts {item_id} on a branch of its own: {why.strip()}")
            return
        now = dispatch_state.stamp()
        for rec in mine:
            old_path = dispatch_state.record_path(cfg.state_dir, rec)
            rec.update(item=new_id, superseded=now, superseded_why=why.strip(), requeued=item_id)
            dispatch_state.write(cfg.state_dir, rec)
            old_path.unlink(missing_ok=True)
    say(f"{item_id} requeued: its records are kept as {new_id}, and the next fill starts {item_id} on a branch of its own: {why.strip()}")
    pr = latest.get("pr")
    if pr:
        say(f"pull request #{pr} of the dropped job is not touched (dispatch drop --close closes one)")
