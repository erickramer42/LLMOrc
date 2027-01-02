"""The registry of machines (ADR-0242): hosts.json beside projects.json, checked, and the hosts today's keys imply."""

import json
import re
import tempfile
from dataclasses import dataclass, replace
from datetime import date
from pathlib import Path

from tasks.projects import projects_path

FILE = "hosts.json"
NAME = re.compile(r"^[a-z][a-z0-9-]*$")
VARIABLE = re.compile(r"^[A-Z_][A-Z0-9_]*$")
DISTRO = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
TOOL = re.compile(r"^[a-z0-9][a-z0-9._+-]*$")
HOURS = re.compile(r"^(\d\d)-(\d\d)$")
UNSAFE = re.compile(r'["`\\\n\r]')
PLACE = re.compile(r"\{(\w*)\}")
TRANSPORTS = ("local", "wsl", "docker", "ssh")
OSES = ("windows", "linux", "macos")
ROLES = ("build", "test", "mutation", "tidy", "gpu", "review_read", "mirror", "backup", "agent")
KEYS = ("transport", "on", "distro", "image", "address_env", "os", "cores", "memory_gb", "gpu_gb", "tools", "roles", "src",
        "lock", "connect_timeout_s", "limits", "agent_ok", "model_url_env")
LIMITS = ("max_jobs", "hours", "min_free_gb")
ONLY = {"distro": "wsl", "image": "docker", "address_env": "ssh"}
CONNECT_S = 10


class HostsError(ValueError):
    """A hosts.json that cannot be used; the message names the key and the fix."""


@dataclass(frozen=True)
class Host:
    """One machine and the roles it may run. An implied host (`source` set, read from an old key) may hold a literal
    `address` (state_backup.host, the mirror remote) and a `src_env` variable for its copy; a hosts.json host never does."""
    name: str
    transport: str
    os: str = ""
    on: bool = True
    distro: str = ""
    image: str = ""
    address_env: str = ""
    address: str = ""
    cores: int | None = None
    memory_gb: float | None = None
    gpu_gb: float | None = None
    tools: tuple = ()
    roles: tuple = ()
    src: str = ""
    src_env: str = ""
    lock: str = ""
    connect_timeout_s: int = CONNECT_S
    max_jobs: int = 1
    hours: str = ""
    min_free_gb: float | None = None
    agent_ok: str = ""
    source: str = ""
    projects: tuple = ()
    model_url_env: str = ""

    @property
    def implied(self) -> bool:
        return bool(self.source)

    def identity(self) -> tuple:
        """What makes two hosts the same machine: the transport and where it reaches (a local place by its name)."""
        return (self.transport, self.address_env, self.address, self.distro, self.image,
                self.name if self.transport == "local" else "")


def hosts_path() -> Path:
    """hosts.json beside the projects.json this checkout reads."""
    return projects_path().parent / FILE


def places_dir() -> Path:
    """The machine-wide folder of the hosts' places (`host-<name>.lock`, `.2` and on), shared by every project, with
    each host's `drain-<name>` and `down-<name>` marks beside them (hosts_state)."""
    return Path(tempfile.gettempdir()) / "llmorch-hosts"


def _whole(value, low: int, high: int | None = None) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= low and (high is None or value <= high)


def _number(value, low: float, above: bool = False) -> bool:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    return value > low if above else value >= low


def _path(at: str, key: str, value) -> str:
    if not (isinstance(value, str) and value.strip()):
        raise HostsError(f"{at}.{key} is a non-empty path on the host, like $HOME/src/{{project}}")
    if "@" in value:
        raise HostsError(f"{at}.{key} holds an address: write the path on the host alone; the host is reached through "
                         f"address_env")
    if UNSAFE.search(value) or any(p != "project" for p in PLACE.findall(value)):
        raise HostsError(f"{at}.{key} is a plain path with no quote, backslash or placeholder but {{project}}: write "
                         f"C:/src/{{project}} with forward slashes")
    return value


def _strings(at: str, key: str, value, allowed=None, pattern=None) -> tuple:
    if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
        raise HostsError(f"{at}.{key} is a list of names")
    for item in value:
        if allowed is not None and item not in allowed:
            raise HostsError(f"{at}.{key} has {item!r}, which is no role: the roles are {', '.join(allowed)}")
        if pattern is not None and not pattern.match(item):
            raise HostsError(f"{at}.{key} has {item!r}: a tool is a lowercase name like cmake or qt6")
    return tuple(dict.fromkeys(value))


def _address_env(at: str, value) -> str:
    if isinstance(value, str) and re.search(r"[@.:/]", value):
        raise HostsError(f"{at}.address_env holds an address: write the name of the variable that holds user@host, "
                         f"like LINUX1_HOST, and set that variable; no address is written in hosts.json")
    if not (isinstance(value, str) and VARIABLE.match(value)):
        raise HostsError(f"{at}.address_env is the name of the variable that holds user@host, like LINUX1_HOST")
    return value


def _model_url_env(at: str, value, roles: tuple) -> str:
    if isinstance(value, str) and re.search(r"[@.:/]", value):
        raise HostsError(f"{at}.model_url_env holds a URL: write the name of the variable that holds the model server's "
                         f"chat URL, like GPU1_MODEL_URL, and set that variable; no URL is written in hosts.json")
    if not (isinstance(value, str) and VARIABLE.match(value)):
        raise HostsError(f"{at}.model_url_env is the name of the variable that holds the model server's chat URL, like "
                         f"GPU1_MODEL_URL")
    if "review_read" not in roles:
        raise HostsError(f"{at}.model_url_env is for a host with the review_read role: add the role or drop the key")
    return value


def _hours(at: str, value) -> str:
    found = HOURS.match(value) if isinstance(value, str) else None
    if not found or int(found.group(1)) > 23 or int(found.group(2)) > 24 or found.group(1) == found.group(2):
        raise HostsError(f"{at}.limits.hours is the host's local hours it takes work, like \"08-23\" (start 00 to 23, "
                         f"end 01 to 24, not equal); leave it out for always")
    return value


def _limits(at: str, value) -> dict:
    if not isinstance(value, dict):
        raise HostsError(f"{at}.limits is an object with {', '.join(LIMITS)}")
    unknown = sorted(set(value) - set(LIMITS))
    if unknown:
        raise HostsError(f"{at}.limits has {unknown[0]}; it takes {', '.join(LIMITS)}")
    if "max_jobs" in value and not _whole(value["max_jobs"], 1):
        raise HostsError(f"{at}.limits.max_jobs is a whole number, 1 or more: the host's places at once")
    if "min_free_gb" in value and not _number(value["min_free_gb"], 0):
        raise HostsError(f"{at}.limits.min_free_gb is a number of GB, 0 or more: the host's free-memory floor")
    return {"max_jobs": value.get("max_jobs", 1), "hours": _hours(at, value["hours"]) if "hours" in value else "",
            "min_free_gb": value.get("min_free_gb")}


def _agent_ok(at: str, value) -> str:
    try:
        date.fromisoformat(value)
        if re.fullmatch(r"\d{4}-\d\d-\d\d", value):
            return value
    except (TypeError, ValueError):
        pass
    raise HostsError(f"{at}.agent_ok is the date the owner said yes to coding jobs on this host, like 2027-01-31, "
                     f"written by hand")


def _transport(at: str, entry: dict) -> str:
    transport = entry.get("transport")
    if transport == "provider":
        raise HostsError(f"{at}.transport provider is a later step of ADR-0242: use local, wsl, docker or ssh")
    if transport not in TRANSPORTS:
        raise HostsError(f"{at}.transport is one of {', '.join(TRANSPORTS)}")
    for key, only in ONLY.items():
        if key in entry and transport != only:
            raise HostsError(f"{at}.{key} is for transport {only} only: drop it or set transport to {only}")
    need = {"ssh": ("address_env", "the name of the variable that holds user@host, like LINUX1_HOST"),
            "wsl": ("distro", "the WSL distro's name"), "docker": ("image", "the container image")}.get(transport)
    if need and need[0] not in entry:
        raise HostsError(f"{at} has transport {transport} and no {need[0]}: add {need[1]}")
    return transport


def parse_host(name: str, entry) -> Host:
    """One hosts.json entry checked; HostsError names the key and the fix."""
    if not (isinstance(name, str) and NAME.match(name)):
        raise HostsError(f"hosts.json: {name!r} is no host name: lowercase letters, digits and -, starting with a letter")
    at = f"hosts.json: hosts.{name}"
    if not isinstance(entry, dict):
        raise HostsError(f"{at} is an object with transport, os and roles")
    unknown = sorted(set(entry) - set(KEYS))
    if unknown:
        raise HostsError(f"{at} has {unknown[0]}; it takes {', '.join(KEYS)}")
    transport = _transport(at, entry)
    if not isinstance(entry.get("on", True), bool):
        raise HostsError(f"{at}.on is true or false: false lists the host and places nothing on it")
    if entry.get("os") not in OSES:
        raise HostsError(f"{at}.os is one of {', '.join(OSES)}")
    if "distro" in entry and not (isinstance(entry["distro"], str) and DISTRO.match(entry["distro"])):
        raise HostsError(f"{at}.distro is the WSL distro's name, like Ubuntu-24.04")
    if "image" in entry and not (isinstance(entry["image"], str) and entry["image"].strip() and not re.search(r"\s", entry["image"])):
        raise HostsError(f"{at}.image is the container image's name with no spaces")
    if "cores" in entry and not _whole(entry["cores"], 1):
        raise HostsError(f"{at}.cores is a whole number, 1 or more")
    for key in ("memory_gb", "gpu_gb"):
        if key in entry and not _number(entry[key], 0, above=True):
            raise HostsError(f"{at}.{key} is a number of GB above 0" + (" (leave it out for no GPU)" if key == "gpu_gb" else ""))
    if "connect_timeout_s" in entry and not _whole(entry["connect_timeout_s"], 1, 60):
        raise HostsError(f"{at}.connect_timeout_s is a whole number of seconds from 1 to 60")
    roles = _strings(at, "roles", entry.get("roles", []), allowed=ROLES)
    if "gpu" in roles and "gpu_gb" not in entry:
        raise HostsError(f"{at} has the gpu role and no gpu_gb: add the GPU's memory in GB")
    limits = _limits(at, entry.get("limits", {}))
    return Host(name, transport, entry["os"], entry.get("on", True), entry.get("distro", ""), entry.get("image", ""),
                _address_env(at, entry["address_env"]) if transport == "ssh" else "", "", entry.get("cores"),
                entry.get("memory_gb"), entry.get("gpu_gb"), _strings(at, "tools", entry.get("tools", []), pattern=TOOL),
                roles, _path(at, "src", entry["src"]) if "src" in entry else "", "",
                _path(at, "lock", entry["lock"]) if "lock" in entry else "", entry.get("connect_timeout_s", CONNECT_S),
                limits["max_jobs"], limits["hours"], limits["min_free_gb"],
                _agent_ok(at, entry["agent_ok"]) if "agent_ok" in entry else "",
                model_url_env=_model_url_env(at, entry["model_url_env"], roles) if "model_url_env" in entry else "")


def parse(data) -> list[Host]:
    """hosts.json's text as parsed JSON, checked, as its hosts in file order."""
    if not isinstance(data, dict) or set(data) != {"hosts"} or not isinstance(data["hosts"], dict):
        raise HostsError('hosts.json is {"hosts": {<name>: {...}}}: one object named hosts and nothing beside it')
    return [parse_host(name, entry) for name, entry in data["hosts"].items()]


def load(path: Path | None = None) -> list[Host]:
    """The hosts of hosts.json, none when the file is not there."""
    path = path or hosts_path()
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return []
    except OSError as exc:
        raise HostsError(f"hosts.json cannot be read: {exc}") from None
    try:
        data = json.loads(text)
    except ValueError as exc:
        raise HostsError(f"hosts.json is not JSON: {exc}") from None
    return parse(data)


def merge(found: list[Host], host: Host, project: str) -> None:
    """Adds an implied host: into the one already found for the same machine, else under its name, or `<name>-<project>`
    when another machine took the name."""
    for i, have in enumerate(found):
        if have.identity() == host.identity():
            found[i] = replace(have, roles=tuple(dict.fromkeys(have.roles + host.roles)),
                               source=f"{have.source}; {host.source}", projects=tuple(dict.fromkeys(have.projects + host.projects)),
                               src=have.src or host.src, src_env=have.src_env or host.src_env, lock=have.lock or host.lock,
                               os=have.os or host.os)
            return
    if any(have.name == host.name for have in found):
        host = replace(host, name=f"{host.name}-{re.sub(r'[^a-z0-9-]', '-', project.lower())}")
    found.append(host)


def registry(filed: list[Host], implied: list[Host]) -> list[Host]:
    """The file's hosts in file order, then each implied host the file does not name, by name or by the variable that
    reaches it."""
    names = {h.name for h in filed}
    reach = {h.address_env for h in filed if h.address_env}
    return filed + [h for h in implied if h.name not in names and not (h.address_env and h.address_env in reach)]
