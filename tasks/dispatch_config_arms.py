"""The dispatch block's arm keys, light_start, multi_read, job_lookup, plan_check and fix_model_arm, as tasks/dispatch_config.py parses them."""

from typing import NamedTuple, Optional


class LightStart(NamedTuple):
    """dispatch.light_start (absent: off; ADR-0216): one in `one_in` new jobs, by a hash of the item, starts without what the
    client's settings can take out of the first turn and no job uses (tasks/dispatch_light.py); the arm is in the job record."""
    one_in: int = 1


class MultiRead(NamedTuple):
    """dispatch.multi_read (absent: off; ADR-0219): one in `one_in` new jobs, by a hash of the item, has the one-call search and
    read command named in its brief and a hint after four single search or read turns in a row (tasks/dispatch_multi_read.py);
    the arm is in the job record."""
    one_in: int = 1


class JobLookup(NamedTuple):
    """dispatch.job_lookup (absent: off; ADR-0220): one in `one_in` new jobs, by a hash of the item, has the files and symbols
    its item names looked up at its base commit and listed in its brief (tasks/dispatch_job_lookup.py); the arm is in the job record."""
    one_in: int = 1


class PlanCheck(NamedTuple):
    """dispatch.plan_check (absent: off; ADR-0241): one in `one_in` new items of size M or tagged safety, by a hash of the
    item, writes its plan before any code and has one bounded read check it for blockers (tasks/dispatch_plan_check.py);
    the arm, the plan, the blockers, the read's cost and minutes are in the job record."""
    one_in: int = 2


def plan_check_key(value, name: str) -> Optional[PlanCheck]:
    """The plan_check key; None when it is absent or null. DispatchError is imported here, since tasks/dispatch_config.py
    imports this module."""
    from tasks.dispatch_config import DispatchError
    if value is None:
        return None
    one_in = value.get("one_in", 2) if isinstance(value, dict) else None
    if (not isinstance(value, dict) or set(value) - set(PlanCheck._fields) or not isinstance(one_in, int) or isinstance(one_in, bool)
            or one_in < 1):
        raise DispatchError(f"project {name!r}: dispatch.plan_check takes {{\"one_in\": <whole number over 0, default 2>}} (one in "
                            "that many new items of size M or tagged safety, by a hash of the item, writes its plan first and has "
                            "one read check it for blockers, the arm in the job record) or null (the default: off)")
    return PlanCheck(one_in)


class FixModelArm(NamedTuple):
    """dispatch.fix_model_arm (absent: off; docs/usage-dispatch.md): one in `one_in` new non-safety items, by a hash of the item, takes its
    fix rounds on `model` until a mechanical sign moves its lineage to the model the rounds get without the key
    (tasks/dispatch_fix_arm.py); the arm and the sign are in the job record."""
    model: str
    one_in: int = 2
