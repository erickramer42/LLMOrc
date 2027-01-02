"""Placement of a step on the registry's hosts, this machine last (ADR-0242 step 2); no model."""

import json
import re
import time
from dataclasses import dataclass, field, replace
from pathlib import Path
from types import SimpleNamespace
from typing import Callable
from urllib.parse import urlsplit

from agent_tools import build_lock, build_slots, hosts_state, test_lock
from agent_tools.hosts import OSES, ROLES, TOOL, Host, HostsError, _strings, hosts_path, load, places_dir

STEPS = ("parity", "verify", "overflow", "mutation", "tidy", "gpu", "review", "mirror", "backup", "agent")
STEP_KEYS = ("role", "os", "tools", "prefer")
PREFER = ("remote", "local")
LOCKED = ("verify", "mutation")
LOCK_ENV = "LLMORCH_HOST_LOCK"
HERE = "this machine"
NONE = "no host takes it"


class Red(Exception):
    """A second run of the step lost in mid-run: the step ends red with both hosts named."""


@dataclass(frozen=True)
class Step:
    """What a step needs of a host (lanes.json's `hosts.steps.<step>`): a role, the host's os and tools, and whether
    it goes remote first or only when this machine's own admission fails."""
    role: str
    os: tuple = ()
    tools: tuple = ()
    prefer: str = "remote"


IMPLIED = {"parity": Step("build", ("linux",)), "mutation": Step("mutation", ("linux",)),
           "verify": Step("test", ("linux",), prefer="local"), "overflow": Step("test", ("windows",), prefer="local")}


@dataclass
class Target:
    """One host a step may run on: `host` from hosts.json (None for the old key's implied host), `rule` the setup's
    rule or section pointed at it and `env` the environment whose setup variables reach it."""
    host: Host | None
    rule: object
    env: dict
    label: str = ""

    @property
    def name(self) -> str:
        return self.host.name if self.host else getattr(self.rule, "name", "") or getattr(self.rule, "slot", "")


@dataclass
class Outcome:
    """What one try on a host gave: the value when it ran, else why not, and whether the run was lost in mid-run."""
    value: object = None
    why: str = ""
    lost: bool = False


@dataclass
class Placement:
    """A step's hosts in the order they are tried, and this machine's name for the `host:` line."""
    step: str
    spec: Step | None
    targets: list = field(default_factory=list)
    here: str = HERE

    @property
    def filed(self) -> bool:
        return any(t.host is not None for t in self.targets)


def steps(block) -> dict:
    """lanes.json's `hosts` block checked, as {step: Step}; HostsError names the key and the fix."""
    at = "lanes.json: hosts"
    if block is None:
        return {}
    if not isinstance(block, dict) or set(block) - {"steps"}:
        raise HostsError(f"{at} is an object with steps: {{<step>: {{role, os, tools, prefer}}}}")
    section = block.get("steps", {})
    if not isinstance(section, dict):
        raise HostsError(f"{at}.steps is an object keyed by step: {', '.join(STEPS)}")
    out = {}
    for name, entry in section.items():
        where = f"{at}.steps.{name}"
        if name not in STEPS:
            raise HostsError(f"{at}.steps has {name!r}, which is no step: the steps are {', '.join(STEPS)}")
        if not isinstance(entry, dict):
            raise HostsError(f"{where} is an object with {', '.join(STEP_KEYS)}")
        unknown = sorted(set(entry) - set(STEP_KEYS))
        if unknown:
            raise HostsError(f"{where} has {unknown[0]}; it takes {', '.join(STEP_KEYS)}")
        if entry.get("role") not in ROLES:
            raise HostsError(f"{where}.role is one of {', '.join(ROLES)}: the role a host needs to take the step")
        oses = _strings(where, "os", entry.get("os", []))
        if any(o not in OSES for o in oses):
            raise HostsError(f"{where}.os is a list of {', '.join(OSES)}")
        prefer = entry.get("prefer", IMPLIED.get(name, Step("build")).prefer)
        if prefer not in PREFER:
            raise HostsError(f"{where}.prefer is remote (a host first) or local (a host only when this machine's own "
                             f"admission fails)")
        out[name] = Step(entry["role"], oses, _strings(where, "tools", entry.get("tools", []), pattern=TOOL), prefer)
    return out


def _config(step: str, plan, say) -> tuple:
    """(the step's Step from lanes.json, None when the block leaves it out; hosts.json's hosts). A block or a file that
    cannot be used is said in one line and read as none, so the step runs as it did before the registry."""
    try:
        data = json.loads(Path(plan.source).read_text(encoding="utf-8")) if getattr(plan, "source", None) else {}
        spec = steps(data.get("hosts") if isinstance(data, dict) else None).get(step)
        filed = load(hosts_path()) if spec is not None else []
    except (OSError, ValueError) as exc:
        say(f"host: {step}: the registry is not read ({exc}), so the step runs as set in lanes.json")
        return None, []
    return spec, filed


def fits(host: Host, step: str, spec: Step) -> bool:
    """Whether a hosts.json host may take the step: on, reached over ssh, holding the role, the os and the tools, with a
    copy of the tree (and a lock on it for a step that edits or tests it in place)."""
    return (host.on and host.transport == "ssh" and bool(host.address_env) and spec.role in host.roles
            and (not spec.os or host.os in spec.os) and all(t in host.tools for t in spec.tools) and bool(host.src)
            and (bool(host.lock) or step not in LOCKED))


def _fill(text: str, project: str) -> str:
    return text.replace("{project}", project)


def as_rule(host: Host, base, fallback: str, project: str) -> build_slots.Rule:
    """An ssh slot's rule pointed at a hosts.json host: the setup's own variable names (so its copy step reads them as
    before), the host's copy, lock, connect bound and places."""
    host_env = base.host_env if base is not None else host.address_env
    lock_env = (base.lock_env or LOCK_ENV) if base is not None else LOCK_ENV
    env = {k: v for k, v in (base.env if base is not None else {}).items() if k != lock_env}
    if host.lock:
        env[lock_env] = _fill(host.lock, project)
    return build_slots.Rule(host.name, host.max_jobs, base.until if base is not None else None,
                            base.jobs if base is not None else None, env, None, build_slots.SSH, host_env, fallback,
                            _fill(host.src, project), host.connect_timeout_s, lock_env=lock_env if host.lock else "")


def _here(filed: list) -> str:
    return next((h.name for h in filed if h.transport == "local"), HERE)


def _replaced(filed: list, name: str, variable: str) -> bool:
    return any(h.name == name or (variable and h.address_env == variable) for h in filed)


def rule_targets(step: str, plan, environ: dict, implied, fallback: str, project: str, say=build_lock.say_stderr) -> Placement:
    """The hosts of a step an ssh slot serves today (parity, mutation, verify): hosts.json's that fit in file order,
    then the ssh slot's own host (`implied`) unless the file names it; only that slot's host, as before, when
    lanes.json's hosts.steps leaves the step out."""
    spec, filed = _config(step, plan, say)
    if spec is None:
        return Placement(step, None, [Target(None, implied, environ)] if implied is not None else [])
    if spec.prefer == "local" and step in ("parity", "mutation"):
        return Placement(step, spec, [], _here(filed))
    out = [Target(h, rule, {**environ, rule.host_env: (environ.get(h.address_env) or "").strip()}, h.name)
           for h in filed if fits(h, step, spec) for rule in [as_rule(h, implied, fallback, project)]]
    if implied is not None and (not spec.os or "linux" in spec.os) and not _replaced(filed, implied.name, implied.host_env):
        out.append(Target(None, implied, environ))
    return Placement(step, spec, out, _here(filed))


def overflow_targets(plan, cfg, environ: dict, project: str, say=build_lock.say_stderr) -> Placement:
    """The hosts of the overflow run: hosts.json's that fit in file order, then the queue's laptop (the overflow
    section's variables) unless the file names it; only the laptop, as before, when hosts.steps leaves it out."""
    spec, filed = _config("overflow", plan, say)
    laptop = Target(None, cfg, environ, "the laptop")
    if spec is None:
        return Placement("overflow", None, [laptop])
    out = [Target(h, replace(cfg, slot=h.name.replace("-", ""), connect_timeout_s=h.connect_timeout_s),
                  {**environ, cfg.host_env: (environ.get(h.address_env) or "").strip(),
                   cfg.src_env: _fill(h.src, project)}, h.name)
           for h in filed if fits(h, "overflow", spec)]
    if (not spec.os or "windows" in spec.os) and not _replaced(filed, cfg.slot, cfg.host_env):
        out.append(laptop)
    return Placement("overflow", spec, out, _here(filed))


def marked(host: Host, folder: Path, clock: Callable[[], float] = time.time) -> str:
    """Why a mark on this machine keeps a host out now, drained or down after a lost run, else empty."""
    if hosts_state.drained(host.name, folder):
        return "drained"
    since = hosts_state.down_since(host.name, folder, clock())
    if since is not None:
        return f"{hosts_state.down_text(since)}, after a run lost there"
    return ""


def admit(host: Host, environ: dict, folder: Path, clock: Callable[[], float] = time.time) -> str:
    """Empty when this machine may try the host now, else why not: drained, marked down after a lost run, or its
    address variable unset. Read with no network call; the step's own probe asks the host."""
    why = marked(host, folder, clock)
    if why:
        return why
    if not (environ.get(host.address_env) or "").strip():
        return f"{host.address_env} is not set"
    return ""


@dataclass(frozen=True)
class Reached:
    """The hosts.json host a step that sends to one machine by its address takes (None when none admits it), the
    address its variable holds, and each host of the file that fits the step but was passed over, with why; `place`
    the host's place a model server's read holds until the caller drops it."""
    host: Host | None
    address: str = ""
    tried: tuple = ()
    place: object = None
    here: str = HERE

    def line(self, step: str, fallback: str) -> str:
        """The step's `host:` line: the host it goes to, else the old key's address, and the hosts passed over."""
        why = "; ".join(self.tried) or ("" if self.host else "no host fits it")
        return f"host: {step} on {self.host.name if self.host else fallback}" + (f" ({why})" if why else "")


def fits_address(host: Host, spec: Step) -> bool:
    """Whether a hosts.json host may take a step that needs no copy of the tree: on, reached over ssh, holding the
    role, the os and the tools."""
    return host.transport == "ssh" and bool(host.address_env) and holds(host, spec)


def holds(host: Host, spec: Step) -> bool:
    """Whether a hosts.json host is on and holds the step's role, os and tools, however it is reached."""
    return (host.on and spec.role in host.roles and (not spec.os or host.os in spec.os)
            and all(t in host.tools for t in spec.tools))


def reach(step: str, lanes: Path | None, environ: dict, say=build_lock.say_stderr, folder: Path | None = None,
          clock: Callable[[], float] = time.time) -> Reached | None:
    """The host of a step that sends to one machine by its address (mirror, backup; ADR-0242 step 5): the first
    hosts.json host in file order that fits the step and that admit passes, its variable holding a user@host ssh can
    take, with no place taken and no probe. None when lanes.json's hosts.steps leaves the step out (or the registry
    cannot be read, said in one line), so the step reads its old key as before."""
    from agent_tools.backup_remote import HOST
    spec, filed = _config(step, SimpleNamespace(source=lanes), say)
    if spec is None:
        return None
    folder = folder or places_dir()
    tried = []
    for host in filed:
        if not fits_address(host, spec):
            continue
        why = admit(host, environ, folder, clock)
        address = (environ.get(host.address_env) or "").strip()
        if not why and not HOST.fullmatch(address):
            why = f"{host.address_env} holds no user@host name ssh can take"
        if not why:
            return Reached(host, address, tuple(tried))
        tried.append(f"{host.name}: {why}")
    return Reached(None, "", tuple(tried))


def tree_targets(step: str, lanes: Path | None, environ: dict, project: str, say=build_lock.say_stderr
                 ) -> Placement | None:
    """The hosts of a step whose tree is sent into the host's copy as a bundle (tidy; ADR-0242 step 6): hosts.json's
    that fit it in file order and run sh (not windows), each reached by its own address variable. None when
    lanes.json's hosts.steps leaves the step out (or the registry cannot be read, said in one line), so the step runs
    on this machine as before; an old key implies no host for it."""
    spec, filed = _config(step, SimpleNamespace(source=lanes), say)
    if spec is None:
        return None
    out = [Target(h, as_rule(h, None, "", project), environ, h.name) for h in filed
           if fits(h, step, spec) and h.os != "windows"]
    return Placement(step, spec, out, _here(filed))


def server_why(host: Host, environ: dict) -> str:
    """Why a host's model server cannot be read from its model_url_env now, naming the variable and never its value,
    else empty."""
    name = host.model_url_env
    if not name:
        return "no model_url_env names the variable that holds its model server's URL"
    value = (environ.get(name) or "").strip()
    if not value:
        return f"{name} is not set"
    try:
        parts = urlsplit(value)
        usable = parts.scheme in ("http", "https") and bool(parts.hostname) and not re.search(r"\s", value)
    except ValueError:
        usable = False
    return "" if usable else f"{name} holds no http or https URL with a host"


def model_server(step: str, lanes: Path | None, environ: dict, refused: Callable[[str], str], label: str, top: str,
                 say=build_lock.say_stderr, folder: Path | None = None, clock: Callable[[], float] = time.time
                 ) -> Reached | None:
    """The host of a read sent to a model server (review; ADR-0242 step 6): the first hosts.json host in file order
    that holds the step's role, os and tools however it is reached, is neither drained nor down, names its server by
    model_url_env with that variable holding an http(s) URL, whose send `refused` (the project's route check, given
    the URL) does not refuse, and has a free place, held in the Reached under `label` until the caller drops it. The
    URL is in `address` alone; a host passed over is named with the variable, never its value. None when lanes.json's
    hosts.steps leaves the step out (or the registry cannot be read, said in one line), so the read goes to this
    machine's model server as before."""
    spec, filed = _config(step, SimpleNamespace(source=lanes), say)
    if spec is None:
        return None
    folder = folder or places_dir()
    tried = []
    for host in filed:
        if not holds(host, spec):
            continue
        why = marked(host, folder, clock) or server_why(host, environ)
        url = "" if why else environ[host.model_url_env].strip()
        why = why or refused(url)
        if not why:
            folder.mkdir(parents=True, exist_ok=True)
            place = place_lock(host, folder, top, environ)
            if place.take_now(False, label, say):
                return Reached(host, url, tuple(tried), place, _here(filed))
            why = f"places {host.max_jobs}/{host.max_jobs} taken"
        tried.append(f"{host.name}: {why}")
    return Reached(None, "", tuple(tried), None, _here(filed))


def place_lock(host: Host, folder: Path, top: str, environ: dict) -> build_lock.BuildLock:
    """The host's places, shared by every project of this machine: `host-<name>.lock`, `.2` and on to max_jobs."""
    q = test_lock.Queue(folder, f"host-{host.name}", test_lock.who(top, env=environ), room=lambda: host.max_jobs,
                        environ=environ)
    return build_lock.BuildLock(q, 0.0, environ, rule=build_slots.Rule(host.name))


def serve(placement: Placement, attempt: Callable[[Target], Outcome], say, project: str, top: str,
          folder: Path | None = None, clock: Callable[[], float] = time.time,
          head: Callable[[str], str] = hosts_state.tree_head) -> Outcome:
    """The first try that ran the step, in the placement's order; else an Outcome with the last try's why, after one
    `host:` line when hosts.json named a host for it. A place is labeled `<project> <step> <short head>`, which
    `hosts list` and `dispatch status` show. A run lost in mid-run marks its host down and the step goes on to the
    next host; Red on a second loss."""
    folder = folder or places_dir()
    tried, lost, last, label = [], [], Outcome(why=NONE), None
    for target in placement.targets:
        host, place = target.host, None
        if host is not None:
            why = admit(host, target.env, folder, clock)
            if not why:
                folder.mkdir(parents=True, exist_ok=True)
                place = place_lock(host, folder, top, target.env)
                label = label if label is not None else " ".join(filter(None, (project, placement.step, head(top))))
                if not place.take_now(False, label, say):
                    why, place = f"places {host.max_jobs}/{host.max_jobs} taken", None
            if why:
                tried.append(f"{host.name}: {why}")
                continue
        try:
            last = attempt(target)
        finally:
            if place is not None:
                place.drop()
        if not last.why:
            return last
        tried.append(f"{target.name}: {last.why}")
        if last.lost:
            if host is not None:
                hosts_state.mark_down(host.name, folder, clock())
            lost.append(tried[-1])
            if len(lost) == 2:
                raise Red(f"host: {placement.step} lost in mid-run twice, so it ends red: {lost[0]}; {lost[1]}")
    if placement.filed or (placement.spec is not None and tried):
        say(f"host: {placement.step} on {placement.here} ({'; '.join(tried) or 'no host fits it'})")
    return last if last.why != NONE or not tried else Outcome(why=tried[-1])
