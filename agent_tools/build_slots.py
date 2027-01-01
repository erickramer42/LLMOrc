"""The build slots lanes.json's turn section names: how many builds each runs at once, the jobs a build takes, and the time a widened slot falls back to one build by itself."""

import re
from dataclasses import dataclass, field, replace
from datetime import datetime
from pathlib import Path

DEFAULT = "build"
NAME = re.compile(r"^[a-z][a-z0-9]*$")
FOLDER = re.compile(r"^build(?:-([a-z][a-z0-9]*))?(?:\.(\d+))?\.(lock|queue)$")
KEYS = ("count", "until", "jobs", "env", "counts_in", "gpu_idle")
GPU_IDLE = "gpu_idle"
SSH = "ssh"
SSH_KEYS = ("kind", "host_env", "fallback", "src", "connect_timeout_s", "lock_env")
VARIABLE = re.compile(r"^[A-Z_][A-Z0-9_]*$")
CONNECT_S = 10
JOBS = "{jobs}"


class SlotError(ValueError):
    """A slot rule that cannot be used; the message names the key and the fix."""


@dataclass(frozen=True)
class Rule:
    """One slot: `count` builds at once and `env` on each build until `until` (always, without one); one build and no env after.
    With `counts_in`, each of its builds also takes a place in that slot, the pool, or waits for one. A `kind` of ssh
    runs its builds on the Linux host the `host_env` variable names, in its `src` copy of the tree, and serves only the
    parity build and the mutation run of the slot named `fallback`, which takes them whenever the host cannot
    (ADR-0168). `lock_env` names the `env` variable whose value is the host's flock file on that copy (`host_lock`).
    With `idle_count` (lanes.json's `gpu_idle.count`), that count replaces `count` while no GPU run is on."""
    name: str = DEFAULT
    count: int = 1
    until: float | None = None
    jobs: int | None = None
    env: dict = field(default_factory=dict)
    counts_in: str | None = None
    kind: str = "local"
    host_env: str = ""
    fallback: str = ""
    src: str = ""
    connect_timeout_s: int = CONNECT_S
    idle_count: int | None = None
    lock_env: str = ""

    @property
    def remote(self) -> bool:
        return self.kind == SSH

    @property
    def host_lock(self) -> str:
        """The flock file on the host that the slot's copy step takes while it writes the tree, expanded there; empty
        without `lock_env`. Past `until` too, since it guards the tree, not the build's width."""
        return self.env.get(self.lock_env, "") if self.lock_env else ""

    @property
    def leveled(self) -> bool:
        """Whether the slot has a `gpu_idle` level, so its room depends on whether a GPU run is on."""
        return self.idle_count is not None

    @property
    def line(self) -> str:
        return DEFAULT if self.name == DEFAULT else f"{DEFAULT}-{self.name}"

    def wide(self, now: float) -> bool:
        return self.until is None or now < self.until

    def room(self, now: float, idle: bool = False) -> int:
        """The builds at once now: `idle_count` while `idle` (no GPU run on) and the slot has one, else `count`; one
        from `until` on."""
        if not self.wide(now):
            return 1
        return self.idle_count if idle and self.idle_count is not None else self.count

    def build_env(self, now: float) -> dict:
        if not self.wide(now):
            return {}
        return {k: v.replace(JOBS, str(self.jobs)) for k, v in self.env.items()}

    def note(self, now: float, level=None) -> str:
        """What a status line says of a widened slot: `2 at once until 12-25 02:00`, empty for one build. A slot with a
        `gpu_idle` level says it while widened, with the level in force and why (`level`, a `gpu_level.Level`):
        `3 at once, gpu_idle level: no GPU run`."""
        idle = bool(level is not None and level.idle)
        room = self.room(now, idle)
        if room < 2 and not (self.leveled and self.wide(now)):
            return ""
        until = "" if self.until is None else f" until {when(self.until)}"
        if not self.leveled:
            return f"{self.count} at once{until}"
        return f"{room} at once{until}" + (f", {level.text()}" if level is not None else "")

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
        remote = isinstance(entry, dict) and entry.get("kind", "local") != "local"
        if remote and entry["kind"] != SSH:
            _rule(name, entry)
        if remote and name in named:
            raise SlotError(f"turn.slots.{name} is an ssh slot, which takes only the parity build and the mutation run and never a queue's "
                            f"build or a whole lane: name it in no turn.queues.<q>.slot")
        if not remote and name not in named:
            raise SlotError(f"turn.slots.{name} is no slot a queue names: the slots are {', '.join(sorted(named))}")
        if remote and not NAME.match(name):
            raise SlotError(f"turn.slots.{name} is a slot name in lowercase letters and digits")
        rules[name] = _rule(name, entry)
    for rule in rules.values():
        _check_pool(rule, rules)
        _check_remote(rule, rules)
    return rules


def _check_remote(rule: Rule, rules: dict) -> None:
    if rule.counts_in is not None and rules[rule.counts_in].remote:
        raise SlotError(f"turn.slots.{rule.name}.counts_in names {rule.counts_in}, an ssh slot: name a slot on this "
                        f"machine")
    if not rule.remote:
        return
    back = rules.get(rule.fallback)
    if back is None or back.remote:
        raise SlotError(f"turn.slots.{rule.name}.fallback names a slot on this machine whose parity build the host "
                        f"takes and that takes it back when the host does not answer: the slots are "
                        f"{', '.join(sorted(n for n, r in rules.items() if not r.remote))}")
    twin = sorted(n for n, r in rules.items() if r.remote and r.fallback == rule.fallback and n != rule.name)
    if twin:
        raise SlotError(f"turn.slots.{rule.name} and turn.slots.{twin[0]} both fall back to {rule.fallback}: one ssh "
                        f"slot per slot on this machine")


def remote_for(rules: dict, slot: str) -> Rule | None:
    """The ssh slot that takes the given slot's parity build, None when no slot falls back to it."""
    return next((r for r in rules.values() if r.remote and r.fallback == slot), None)


def plan_remote(plan) -> Rule | None:
    """The ssh slot that falls back to a turn plan's slot, None without one (or for a plan with no slot rules)."""
    return remote_for(getattr(plan, "rules", None) or {}, getattr(getattr(plan, "rule", None), "name", ""))


def local_env(plan) -> dict:
    """The host variable of the ssh slot that falls back to the plan's slot, emptied, for a run that copies the tree and
    then builds through wsl.exe on this machine: its copy step (a sync script that reads the variable) then never sends
    the tree to the host while the build reads the local copy."""
    remote = plan_remote(plan)
    return {remote.host_env: ""} if remote else {}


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
    kind = entry.get("kind", "local")
    if kind not in ("local", SSH):
        raise SlotError(f"turn.slots.{name}.kind is local (this machine, the default) or {SSH} (a Linux host)")
    keys = KEYS + SSH_KEYS if kind == SSH else KEYS + ("kind",)
    unknown = sorted(set(entry) - set(keys))
    if unknown:
        raise SlotError(f"turn.slots.{name} has {unknown[0]}; it takes {', '.join(keys)}")
    if kind == SSH:
        return _ssh_rule(name, entry, _rule(name, {k: v for k, v in entry.items() if k in KEYS}))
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
    return replace(Rule(name, entry.get("count", 1), until, entry.get("jobs"), dict(env), pool),
                   idle_count=_idle_count(name, entry))


def _idle_count(name: str, entry: dict) -> int | None:
    """`turn.slots.<name>.gpu_idle.count` checked, None without the key."""
    if GPU_IDLE not in entry:
        return None
    value = entry[GPU_IDLE]
    count = value.get("count") if isinstance(value, dict) else None
    if not isinstance(value, dict) or set(value) != {"count"} or isinstance(count, bool) or not isinstance(count, int) \
            or count < 1:
        raise SlotError(f"turn.slots.{name}.{GPU_IDLE} is an object with count, a whole number, 1 or more: the builds "
                        f"at once while no GPU run is on (no Ollama model loaded and no run marker of a live process)")
    return count


def _ssh_rule(name: str, entry: dict, base: Rule) -> Rule:
    """An ssh slot's rule: the host comes from a variable at run time, never from the file, and its builds count in no
    pool on this machine, so their admission reads no free memory here."""
    at = f"turn.slots.{name}"
    host = entry.get("host_env")
    if not (isinstance(host, str) and VARIABLE.match(host)):
        raise SlotError(f"{at}.host_env is the name of the variable that holds the host (user@host), like "
                        f"HAVNE_LINUX_HOST: the host is never written in lanes.json")
    if base.counts_in is not None:
        raise SlotError(f"{at}.counts_in is not for an ssh slot: its builds run on the host, so they take no place "
                        f"and read no free memory on this machine")
    if base.leveled:
        raise SlotError(f"{at}.{GPU_IDLE} is not for an ssh slot: its builds run on the host, so this machine's GPU "
                        f"runs do not hold them back")
    for key in ("fallback", "src"):
        if not (isinstance(entry.get(key), str) and entry[key].strip()):
            raise SlotError(f"{at}.{key} is a non-empty string: " + (
                "the slot on this machine that takes the build when the host does not answer" if key == "fallback"
                else "the host's copy of the tree, like $HOME/src/havne"))
    if "sudo" in re.findall(r"[\w-]+", " ".join([entry["src"], *base.env.values()])):
        raise SlotError(f"{at} runs sudo: an ssh slot never does")
    wait = entry.get("connect_timeout_s", CONNECT_S)
    if isinstance(wait, bool) or not isinstance(wait, int) or not 1 <= wait <= 60:
        raise SlotError(f"{at}.connect_timeout_s is a whole number of seconds from 1 to 60: how long ssh waits for "
                        f"the host before the build falls back")
    lock = entry.get("lock_env", "")
    if lock != "" and not (isinstance(lock, str) and lock in base.env and base.env[lock].strip()
                           and '"' not in base.env[lock]):
        raise SlotError(f"{at}.lock_env names a variable of {at}.env whose value is the host's flock file on its copy "
                        f"of the tree, like HAVNE_SYNC_LOCK: the one its sync takes while it writes the tree")
    return Rule(name, base.count, base.until, base.jobs, base.env, None, SSH, host, entry["fallback"], entry["src"], wait,
                lock_env=lock)
