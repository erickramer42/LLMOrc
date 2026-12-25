"""The build slots lanes.json's turn section names: how many builds each runs at once, the jobs a build takes, and the time a widened slot falls back to one build by itself."""

import re
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

DEFAULT = "build"
NAME = re.compile(r"^[a-z][a-z0-9]*$")
FOLDER = re.compile(r"^build(?:-([a-z][a-z0-9]*))?(?:\.(\d+))?\.(lock|queue)$")
KEYS = ("count", "until", "jobs", "env", "counts_in")
JOBS = "{jobs}"


class SlotError(ValueError):
    """A slot rule that cannot be used; the message names the key and the fix."""


@dataclass(frozen=True)
class Rule:
    """One slot: `count` builds at once and `env` on each build until `until` (always, without one); one build and no env after.
    With `counts_in`, each of its builds also takes a place in that slot, the pool, or waits for one."""
    name: str = DEFAULT
    count: int = 1
    until: float | None = None
    jobs: int | None = None
    env: dict = field(default_factory=dict)
    counts_in: str | None = None

    @property
    def line(self) -> str:
        return DEFAULT if self.name == DEFAULT else f"{DEFAULT}-{self.name}"

    def wide(self, now: float) -> bool:
        return self.until is None or now < self.until

    def room(self, now: float) -> int:
        return self.count if self.wide(now) else 1

    def build_env(self, now: float) -> dict:
        if not self.wide(now):
            return {}
        return {k: v.replace(JOBS, str(self.jobs)) for k, v in self.env.items()}

    def note(self, now: float) -> str:
        """What a status line says of a widened slot: `2 at once until 12-25 02:00`, empty for one build."""
        if self.room(now) < 2:
            return ""
        return f"{self.count} at once" + ("" if self.until is None else f" until {when(self.until)}")

    def label(self) -> str:
        return "build lock" if self.name == DEFAULT else f"{self.name} build lock"


def when(stamp: float) -> str:
    return datetime.fromtimestamp(stamp).strftime("%m-%d %H:%M")


def lock_name(line: str, index: int) -> str:
    """The lock folder of a line's nth build: `build.lock`, then `build.2.lock`."""
    return f"{line}.lock" if index <= 1 else f"{line}.{index}.lock"


def folder_slot(name: str, kind: str = "lock") -> tuple[str, int] | None:
    """The slot and the place a state folder's name holds, None for a folder that is no build lock (or queue)."""
    found = FOLDER.match(name)
    if not found or found.group(3) != kind:
        return None
    return found.group(1) or DEFAULT, int(found.group(2) or 1)


def lock_folders(root: Path, slot: str | None = None) -> list[tuple[str, int, Path]]:
    """Every build lock folder in the state folder as (slot, place, path), the default slot first; one slot's when named."""
    try:
        names = [p.name for p in root.iterdir() if p.is_dir()]
    except OSError:
        return []
    found = [(*hit, root / name) for name in names if (hit := folder_slot(name)) and slot in (None, hit[0])]
    return sorted(found, key=lambda f: (f[0] != DEFAULT, f[0], f[1]))


def lines(root: Path) -> list[str]:
    """The slots that have a queue folder, the default slot first whether it has one or not."""
    try:
        names = [p.name for p in root.iterdir() if p.is_dir()]
    except OSError:
        names = []
    found = {hit[0] for name in names if (hit := folder_slot(name, "queue"))}
    return [DEFAULT] + sorted(found - {DEFAULT})


def test_lines(root: Path, first: str) -> list[str]:
    """The test queues in the state folder: `first`, then every other queue folder that is no build line."""
    try:
        names = [p.name[:-len(".queue")] for p in root.iterdir() if p.is_dir() and p.name.endswith(".queue")]
    except OSError:
        names = []
    return [first] + sorted(n for n in names if n != first and not folder_slot(f"{n}.queue", "queue"))


def _until(value) -> float | None:
    try:
        return datetime.fromisoformat(value).timestamp() if isinstance(value, str) else None
    except (ValueError, OverflowError, OSError):
        return None


def parse(section, queues: dict) -> dict:
    """turn.slots checked, as {name: Rule}, with a plain rule for each slot a queue names and for the default slot."""
    if section is None:
        section = {}
    if not isinstance(section, dict):
        raise SlotError("turn.slots is an object: a slot name, then count, jobs, env, until and counts_in")
    named = {DEFAULT}
    for queue, entry in queues.items():
        slot = entry.get("slot", DEFAULT) if isinstance(entry, dict) else DEFAULT
        if not isinstance(slot, str) or not NAME.match(slot):
            raise SlotError(f"turn.queues.{queue}.slot is a slot name in lowercase letters and digits: the build slot "
                            f"the queue's build takes ({DEFAULT} when it is left out)")
        named.add(slot)
    rules = {name: Rule(name) for name in named}
    for name, entry in section.items():
        if name not in named:
            raise SlotError(f"turn.slots.{name} is no slot a queue names: the slots are {', '.join(sorted(named))}")
        rules[name] = _rule(name, entry)
    for rule in rules.values():
        _check_pool(rule, rules)
    return rules


def _check_pool(rule: Rule, rules: dict) -> None:
    pool = rule.counts_in
    if pool is None:
        return
    if pool == rule.name or pool not in rules:
        raise SlotError(f"turn.slots.{rule.name}.counts_in names another slot whose places its builds also take: "
                        f"the slots are {', '.join(sorted(set(rules) - {rule.name}))}")
    if rules[pool].counts_in is not None:
        raise SlotError(f"turn.slots.{rule.name}.counts_in names {pool}, which counts in {rules[pool].counts_in}: "
                        f"name a slot that counts in no other")


def _rule(name: str, entry) -> Rule:
    if not isinstance(entry, dict):
        raise SlotError(f"turn.slots.{name} is an object with {', '.join(KEYS)}")
    unknown = sorted(set(entry) - set(KEYS))
    if unknown:
        raise SlotError(f"turn.slots.{name} has {unknown[0]}; it takes {', '.join(KEYS)}")
    for key in ("count", "jobs"):
        value = entry.get(key, 1)
        if isinstance(value, bool) or not isinstance(value, int) or value < 1:
            raise SlotError(f"turn.slots.{name}.{key} is a whole number, 1 or more")
    env = entry.get("env", {})
    if not isinstance(env, dict) or not all(isinstance(v, str) for v in env.values()):
        raise SlotError(f"turn.slots.{name}.env is an object of strings")
    if "jobs" not in entry and any(JOBS in v for v in env.values()):
        raise SlotError(f"turn.slots.{name}.env names {JOBS} and the slot has no jobs: add jobs")
    until = None
    if "until" in entry:
        until = _until(entry["until"])
        if until is None:
            raise SlotError(f"turn.slots.{name}.until is a local time like 2026-01-31T02:00: when the slot goes back "
                            f"to one build and drops its env")
    pool = entry.get("counts_in")
    if pool is not None and not (isinstance(pool, str) and NAME.match(pool)):
        raise SlotError(f"turn.slots.{name}.counts_in is a slot name in lowercase letters and digits: the slot whose "
                        f"places this slot's builds also take")
    return Rule(name, entry.get("count", 1), until, entry.get("jobs"), dict(env), pool)
