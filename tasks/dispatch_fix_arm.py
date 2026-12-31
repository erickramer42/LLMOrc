"""dispatch.fix_model_arm: which new items take their fix rounds on the arm's model, and the signs that move them up."""

import hashlib
import re
import subprocess
from pathlib import Path
from typing import Callable, Dict, List, Optional, Set, Tuple

from tasks.dispatch_config import Config

FIELD = "fix_model_arm"
SIGN = "fix_model_sign"
CONTROL = "control"
RED_TWICE, UNPUSHED, UNVERIFIED, SERIOUS, STALL, TOOL = (
    "same check red twice", "unpushed", "unverified", "serious finding on its lines", "stall", "tool stop")
SIGNS = (STALL, TOOL, RED_TWICE, UNVERIFIED, UNPUSHED, SERIOUS)
BLOCKER = "blocker"
HELD_ITEM = re.compile(r"^blocker (?P<file>[^\s:][^:]*):(?P<line>\d+):")
HUNK = re.compile(r"^@@ -\d+(?:,\d+)? \+(?P<start>\d+)(?:,(?P<count>\d+))? @@")


def drawn(item: str, one_in: int) -> bool:
    """Whether the item is one of the `one_in`: the SHA-256 of `fix-model-arm:<item>` mod `one_in` is 0, a draw of its own,
    not dispatch.light_start's or another key's."""
    return int(hashlib.sha256(f"fix-model-arm:{item}".encode()).hexdigest(), 16) % one_in == 0


def arm(cfg: Config, rec: dict) -> Optional[str]:
    """The item's arm model, drawn into a new job's record (round 0) when the key is on and the record has none yet: the
    key's model when the item is drawn, False when not (its fix rounds as before). A safety item and a report job never draw
    and get no field, as with the key off; a later round keeps what dispatch_state.carry copied from its lineage, so a
    lineage is never split when the key or one_in changes. None for every item outside the arm."""
    key = getattr(cfg, FIELD, None)
    if (FIELD not in rec and rec.get("round") == 0 and key is not None and not rec.get("safety") and not rec.get("report")):
        rec[FIELD] = key.model if drawn(rec["item"], key.one_in) else False
    return rec.get(FIELD) or None


def label(rec: dict) -> Optional[str]:
    """The arm a round-0 record names for the outcome report: its model, CONTROL for an item the draw left out, None for an
    item outside the draw (the key off, a safety item or a record from before the key)."""
    if FIELD not in rec:
        return None
    return str(rec[FIELD]) if rec[FIELD] else CONTROL


def without_key(cfg: Config, model: str, rnd: int) -> str:
    """The model fix round `rnd` of an item whose round 0 ran on `model` gets with no arm: round 0's before fix_step_from,
    one step up fix_models at each round from there (dispatch_run._fix_locked)."""
    for n in range(1, rnd + 1):
        if n >= cfg.fix_step_from:
            model = cfg.stepped(model)
    return model


def own_lines(repo: Path, base: str, head: str, run: Callable = subprocess.run) -> Dict[str, Set[int]]:
    """The lines a round wrote, per file: the new side of `git diff -U0 base head` in the repository, whose objects a
    worktree's commits share; nothing when git cannot read the two commits."""
    out = run(["git", "-C", str(repo), "diff", "--no-color", "--no-ext-diff", "-U0", base, head], capture_output=True, text=True,
              encoding="utf-8", errors="replace", check=False)
    if out.returncode != 0:
        return {}
    lines: Dict[str, Set[int]] = {}
    path: Optional[str] = None
    for text in (out.stdout or "").splitlines():
        if text.startswith("+++ "):
            name = text[4:].strip()
            path = name[2:] if name.startswith("b/") else None
            continue
        hunk = HUNK.match(text)
        if hunk and path:
            start, count = int(hunk["start"]), int(hunk["count"] if hunk["count"] is not None else 1)
            lines.setdefault(path, set()).update(range(start, start + count))
    return lines


def serious(rec: dict, held: List[str]) -> List[Tuple[str, int]]:
    """The serious findings at the round's head, as (file, line): its pre-read's blockers made at that head, and the held
    review items of blocker severity (dispatch_end.held_items' `blocker <file>:<line>: <claim>`)."""
    pre = rec.get("pre_read") or {}
    found = [(str(f["file"]), int(f["line"])) for f in pre.get("findings") or []
             if pre.get("head") and pre.get("head") == rec.get("head") and f.get("severity", BLOCKER) == BLOCKER
             and f.get("file") and isinstance(f.get("line"), int)]
    for item in held:
        at = HELD_ITEM.match(item)
        if at:
            found.append((at["file"].strip().replace("\\", "/").lstrip("/"), int(at["line"])))
    return found


def sign(cfg: Config, who: dict, rec: dict, known: List[dict], failed: Optional[List[dict]], held: Callable[[], List[str]],
         run: Callable = subprocess.run) -> Optional[str]:
    """The first mechanical sign, in SIGNS order, that the lineage's (`who`'s item's) fix rounds so far (all on the arm's
    model while none moved, a continued round of a stopped one included) need the stronger model: one stalled or stopped on
    a tool; a check red now (`failed`, the red read's jobs) that was red when an earlier round of the lineage started; one
    ended unverified; one ended unpushed (its own push refused, its work left uncommitted, or its head where it started); a
    serious finding (`serious`) on a line the round which ended (`rec`, the pull request's record) wrote. For batches closed
    as one pull request `who` is the fold member the round goes to, so another member's rounds never count. None when the
    round which ended is a task round, whose model is the item's own, and when no sign holds."""
    from tasks.dispatch_job import KEPT_STOP
    if rec.get("kind") != "fix":
        return None
    top = rec if rec["item"] == who["item"] else who
    rounds = {r["round"]: r for r in known if r.get("item") == top["item"] and r.get("kind") == "fix" and r["round"] <= top["round"]}
    if top.get("kind") == "fix":
        rounds[top["round"]] = top
    rounds = [r for _, r in sorted(rounds.items())]
    for stop, why in (("stall", STALL), ("tool", TOOL)):
        if any(r.get("stop") == stop for r in rounds):
            return why
    now = {f.get("job") for f in failed or [] if f.get("job")}
    before = {f.get("job") for r in known if r.get("item") == who["item"] for f in r.get("start_failed") or []}
    if now & before:
        return RED_TWICE
    if any(r.get("state") == "unverified" or r.get("fault") == "unverified" for r in rounds):
        return UNVERIFIED
    if any(r.get("round_push_failed") or r.get("stop") == KEPT_STOP or r.get("state") == "unfinished"
           or (r.get("start_head") and r.get("head") == r["start_head"]) for r in rounds):
        return UNPUSHED
    if rec.get("start_head") and rec.get("head"):
        found = serious(rec, held())
        if found:
            mine = own_lines(cfg.repo, rec["start_head"], rec["head"], run)
            if any(line in mine.get(path, ()) for path, line in found):
                return SERIOUS
    return None


def pick(cfg: Config, who: dict, rec: dict, known: List[dict], failed: Optional[List[dict]], held: Callable[[], List[str]],
         first: str, rnd: int, run: Callable = subprocess.run) -> Tuple[str, dict]:
    """Fix round `rnd`'s model and the fields its record gains: today's outside the arm (`who`'s model, one step up
    fix_models from fix_step_from on); for an armed lineage (`who`'s arm, not a safety item) the arm's model until a sign
    moves it, then, for this round and every later one, the model the round gets without the key from round 0's (`first`),
    the sign kept on the round it moved."""
    armed = who.get(FIELD)
    if not armed or who.get("safety"):
        return (cfg.stepped(who["model"]) if rnd >= cfg.fix_step_from else who["model"]), {}
    if who.get(SIGN):
        return without_key(cfg, first, rnd), {}
    why = sign(cfg, who, rec, known, failed, held, run)
    if why:
        return without_key(cfg, first, rnd), {SIGN: why}
    return str(armed), {}
