"""`dispatch hold-arm` and `dispatch hold-fill`: a project's own hold on arming and on the automatic fills, one file in its state folder that every arm and every automatic fill reads when it is due; the projects.json keys stay the defaults."""

import json
import os
import time
from pathlib import Path
from typing import Callable, List, Optional

from tasks import dispatch_state
from tasks.dispatch_config import Config, DispatchError

KINDS = ("arm", "fill")
VERBS = ("on", "off", "status")
FILE = "holds.json"
WHAT = {"arm": "arming", "fill": "automatic fills"}
EFFECT = {"arm": "a clear job pull request stays ready and unarmed",
          "fill": "the webhook, a job's exit and the scheduled task start no fill and an event's job recovery starts no retry "
                  "round, `dispatch fill` and `dispatch fix` by hand still do"}
DEFAULT = {"arm": "dispatch.arm is hold in projects.json", "fill": "dispatch.pause_fill is on in projects.json"}
Say = Callable[[str], None]


def path(cfg: Config) -> Path:
    return cfg.state_dir / FILE


def read(cfg: Config) -> dict:
    """The holds that are on, by kind; none when the file is absent. A file that cannot be read holds both, so a damaged
    file never arms or fills."""
    try:
        text = path(cfg).read_text(encoding="utf-8")
    except FileNotFoundError:
        return {}
    except OSError as exc:
        return _unread(cfg, type(exc).__name__)
    try:
        holds = json.loads(text)
    except ValueError:
        return _unread(cfg, "not JSON")
    if not isinstance(holds, dict) or not all(k in KINDS and isinstance(v, dict) and str(v.get("why") or "").strip() for k, v in holds.items()):
        return _unread(cfg, "not a hold file")
    return holds


def _unread(cfg: Config, why: str) -> dict:
    said = f"the hold file {path(cfg)} could not be read ({why}); fix or delete it"
    return {kind: {"why": said, "since": None, "by": None, "unread": True} for kind in KINDS}


def _write(cfg: Config, holds: dict) -> None:
    write_file(path(cfg), holds)


def write_file(target: Path, data: dict) -> None:
    """One state file of the project's folder written whole to a temp file and moved into place (retried while another
    process holds it), removed when `data` is empty: the way the holds, and the saver's overlay (tasks/dispatch_saver.py),
    are kept."""
    target.parent.mkdir(parents=True, exist_ok=True)
    if not data:
        target.unlink(missing_ok=True)
        return
    tmp = target.with_suffix(f".{os.getpid()}.tmp")
    tmp.write_text(json.dumps(data, indent=1, sort_keys=True), encoding="utf-8")
    for attempt in range(dispatch_state.REPLACE_TRIES):
        try:
            os.replace(tmp, target)
            return
        except PermissionError:
            if attempt == dispatch_state.REPLACE_TRIES - 1:
                tmp.unlink(missing_ok=True)
                raise
            time.sleep(dispatch_state.REPLACE_WAIT_S)


def _said(hold: dict) -> str:
    who = f" ({hold['by']})" if hold.get("by") else ""
    since = f" since {hold['since']}" if hold.get("since") else ""
    return f"held by the project{since}{who}: {' '.join(str(hold['why']).split())}"


def arm_held(cfg: Config) -> Optional[str]:
    """Why no job pull request is armed now: the project's hold, else the `dispatch.arm` default; None when arming is on."""
    hold = read(cfg).get("arm")
    if hold:
        return _said(hold)
    return DEFAULT["arm"] if cfg.arm == "hold" else None


def fill_paused(cfg: Config) -> Optional[str]:
    """Why no automatic fill starts now: the project's hold, else the `dispatch.pause_fill` default; None when they run."""
    hold = read(cfg).get("fill")
    if hold:
        return _said(hold)
    return DEFAULT["fill"] if cfg.pause_fill else None


def lines(cfg: Config) -> List[str]:
    """One line for each hold the project set, for `status` and the nightly report."""
    holds = read(cfg)
    return [f"{WHAT[kind]} {_said(holds[kind])}; {EFFECT[kind]}; `dispatch hold-{kind} off --project {cfg.project}` lifts it"
            for kind in KINDS if kind in holds]


def _state(cfg: Config, kind: str) -> str:
    held = arm_held(cfg) if kind == "arm" else fill_paused(cfg)
    return f"{WHAT[kind]}: {held}" if held else f"{WHAT[kind]}: on, no hold"


def restore(cfg: Config, kind: str, hold: Optional[dict]) -> None:
    """Sets the project's hold of one kind back to exactly `hold` (None: no hold), under the start lock, with no settle or
    disarm: for a state kept before a change, where `on` and `off` would rewrite its reason and time."""
    with dispatch_state.start_lock(cfg.state_dir):
        holds = read(cfg)
        if any(h.get("unread") for h in holds.values()):
            raise DispatchError(holds[kind]["why"])
        holds.pop(kind, None)
        if hold:
            holds[kind] = hold
        _write(cfg, holds)


def command(cfg: Config, kind: str, verb: Optional[str], why: str, say: Say, settle: Callable[[int], object],
            disarm: Callable[[], object]) -> None:
    """`hold-<kind> on|off|status`: sets or lifts the project's hold under the start lock, so two changes never lose one,
    and says what holds now. Setting the arm hold then disarms each job pull request that is armed already, so none merges
    under the hold. Lifting it settles each job pull request it left ready, so each is armed through the same checks as at
    any event, with no person's step; a safety pull request stays the owner's to arm."""
    if verb not in VERBS:
        raise DispatchError(f"hold-{kind} takes on, off or status")
    if verb == "on" and not why.strip():
        raise DispatchError(f'hold-{kind} on needs --why "<text>"')
    lifted = False
    if verb != "status":
        with dispatch_state.start_lock(cfg.state_dir):
            holds = read(cfg)
            if any(h.get("unread") for h in holds.values()):
                raise DispatchError(holds[kind]["why"])
            lifted = verb == "off" and kind in holds
            holds.pop(kind, None)
            if verb == "on":
                holds[kind] = {"why": why.strip(), "since": dispatch_state.stamp(), "by": os.environ.get(cfg.role_env or "") or None}
            _write(cfg, holds)
    say(_state(cfg, kind))
    if verb == "on" and kind == "arm":
        disarm()
    if lifted and kind == "arm" and not arm_held(cfg):
        for rec in dispatch_state.latest_per_pr(dispatch_state.read_all(cfg.state_dir)):
            if rec["state"] == "ready" and not rec["safety"]:
                try:
                    settle(rec["pr"])
                except (OSError, ValueError, RuntimeError) as exc:
                    say(f"#{rec['pr']}: not settled, its next event does it: {exc}")
