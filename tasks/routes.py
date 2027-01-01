"""The model routes a project's text may go to, from its projects.json routes block read live at each send; no network, no model."""
import contextvars
import ipaddress
import json
import os
import re
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator, List, Mapping, Optional, Sequence, Tuple
from urllib.parse import urlsplit

LOCAL = "local"
WORKER = "worker"
KEY = "routes"
CLIENT_ENTRY = re.compile(r"[a-z0-9][a-z0-9_.-]*:[^\s:@]+")
CLIENT_HOST_ENTRY = re.compile(r"[a-z0-9][a-z0-9_.-]*:[^\s:@]+@[A-Za-z0-9_.:\[\]-]+")
HOST = re.compile(r"[a-z0-9_.:-]+")
SWITCH_OFF = ("", "0", "false", "no", "off")
LOCAL_ENTRY = re.compile(r"local:[^\s@]+@[A-Za-z0-9_.:\[\]-]+")
PROGRAM_TAILS = (".exe", ".cmd", ".bat", ".ps1", ".py")
INTERPRETERS = ("python", "python3", "py", "pythonw")
ENV_BASE = {"openai_chat_cli": "OPENAI_BASE_URL"}
_PROJECT: contextvars.ContextVar = contextvars.ContextVar("llmorch_route_project", default=None)


class RouteRefused(ValueError):
    """A send to a route the project's routes block does not list: the message names the project, the route, the model and
    the line to add."""


def is_loopback(host: str) -> bool:
    """Whether the host is this machine by its address or the name localhost; a name that may resolve here is not."""
    name = (host or "").strip().strip("[]").lower()
    if name == "localhost":
        return True
    try:
        return ipaddress.ip_address(name).is_loopback
    except ValueError:
        return False


def local_route(url: str) -> str:
    """The route of a model server: local@<host>, the host the URL names (a bare host taken as one)."""
    text = (url or "").strip()
    host = (urlsplit(text).hostname if "://" in text else text.split("/", 1)[0].rsplit(":", 1)[0]) or ""
    return f"{LOCAL}@{host.lower()}"


def client_route(program: str) -> str:
    """The route of a client program: its file name, lower-case, with no folder and no .exe, .cmd, .bat, .ps1 or .py."""
    name = re.split(r"[\\/]", (program or "").strip())[-1].lower()
    for tail in PROGRAM_TAILS:
        if name.endswith(tail) and len(name) > len(tail):
            return name[:-len(tail)]
    return name


def worker_family(worker: str) -> str:
    """The family a board worker's name opens with: its leading letters, lower-case (stdio for stdio-ab12, pool for pool-3)."""
    found = re.match(r"[A-Za-z]+", (worker or "").strip())
    return found.group(0).lower() if found else ""


def program_route(argv: Sequence[str]) -> str:
    """The route of a command's program: past a Python interpreter and its flags, the script or the -m module it runs."""
    args = list(argv)
    if args and client_route(args[0]) in INTERPRETERS:
        rest = args[1:]
        while rest and rest[0].startswith("-") and rest[0] != "-m":
            rest = rest[1:]
        if rest[:1] == ["-m"] and len(rest) > 1:
            return rest[1].rsplit(".", 1)[-1].lower()
        if rest:
            return client_route(rest[0])
    return client_route(args[0] if args else "")


def command_route(argv: Sequence[str], env: Optional[Mapping[str, str]] = None) -> Tuple[str, str]:
    """(route, model) of a model command: local@<host> of its --base-url when it gives one, or of the URL a program in
    ENV_BASE reads from the environment (env, os.environ by default) when it gives none, else its program's route; the
    model its --model gives, "" when none does."""
    args = list(argv)
    model, base = "", ""
    for i, arg in enumerate(args):
        for flag in ("--model", "--base-url"):
            value = args[i + 1] if arg == flag and i + 1 < len(args) else (arg[len(flag) + 1:] if arg.startswith(flag + "=") else None)
            if value is not None and flag == "--model":
                model = value
            elif value is not None:
                base = value
    program = program_route(args)
    base = base or ((os.environ if env is None else env).get(ENV_BASE[program], "") if program in ENV_BASE else "")
    return (local_route(base) if base else program), model


def entry(route: str, model: str) -> str:
    """The allow line of a route and model: local:<model>@<host> for local@<host>, <client>:<model>@<host> for a client sent
    to another host (<client>@<host>), else <route>:<model>."""
    name, at, host = route.partition("@")
    return f"{name}:{model}@{host}" if at else f"{route}:{model}"


def _valid(line: object) -> bool:
    return isinstance(line, str) and bool(LOCAL_ENTRY.fullmatch(line) if line.startswith(LOCAL + ":")
                                          else CLIENT_ENTRY.fullmatch(line) or CLIENT_HOST_ENTRY.fullmatch(line))


def address_host(value: str) -> str:
    """The host a client's base address names, lower-case (a bare host taken as one); "" when it names none that can be read."""
    text = (value or "").strip()
    if not text or re.search(r"\s", text):
        return ""
    try:
        host = urlsplit(text if "://" in text else "//" + text).hostname or ""
    except ValueError:
        return ""
    return host if HOST.fullmatch(host) else ""


def parse_block(value: object, project: str) -> Tuple[str, ...]:
    """The allow lines of a routes block; RouteRefused naming the shape when it is not {"allow": [<line>, ...]}."""
    lines = value.get("allow") if isinstance(value, dict) else None
    if not isinstance(value, dict) or set(value) != {"allow"} or not isinstance(lines, list) or not all(_valid(x) for x in lines):
        raise RouteRefused(f"project {project!r}: routes takes {{\"allow\": [\"<client>:<model>\", \"local:<model>@<host>\", "
                           f"\"worker:<family>\", ...]}}, not {json.dumps(value)[:200]}: every route but loopback is refused "
                           "until it does")
    return tuple(lines)


def _file(path: Optional[Path]) -> Path:
    if path is not None:
        return Path(path)
    from tasks.projects import projects_path
    return projects_path()


def block(project: str, path: Optional[Path] = None) -> Optional[Tuple[str, ...]]:
    """The project's allow lines, read from the live projects file; None when its entry has no routes key. RouteRefused when
    the file cannot be read, names no such project or holds a block of another shape."""
    where = _file(path)
    try:
        data = json.loads(where.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise RouteRefused(f"project {project!r}: the projects file {where} cannot be read, so no route but loopback is "
                           f"allowed: {' '.join(str(exc).split())[:200]}") from None
    projects = data.get("projects") if isinstance(data, dict) else None
    found = projects.get(project) if isinstance(projects, dict) else None
    if not isinstance(found, dict):
        raise RouteRefused(f"project {project!r} is not in {where}, so no route but loopback is allowed")
    return parse_block(found[KEY], project) if KEY in found else None


def allowed(project: Optional[str], route: str, model: str, path: Optional[Path] = None) -> str:
    """The allow line of the send when the project's routes block lists it, or when the route is loopback; RouteRefused
    otherwise, with the line to add. A send that names no model, or no project, is refused unless it is loopback."""
    want = entry(route, model)
    if route.startswith(LOCAL + "@") and is_loopback(route[len(LOCAL) + 1:]):
        return want
    if not (model or "").strip():
        raise RouteRefused(f"project {project!r}: the send on route {route} names no model, so it is refused: name the "
                           f"model (a --model in its command), then add \"{entry(route, '<model>')}\" to the project's "
                           "routes.allow")
    if not project:
        raise RouteRefused(f"no project is named for the send of {model} on route {route}, so only loopback is allowed: run it "
                           f"for a project whose routes.allow lists \"{want}\"")
    try:
        listed = block(project, path)
    except RouteRefused as exc:
        raise RouteRefused(f"{exc}; {model} on route {route} is refused: its projects.json entry needs \"routes\": "
                           f"{{\"allow\": [\"{want}\"]}}") from None
    if listed is None:
        raise RouteRefused(f"project {project!r} has no routes block, so {model} on route {route} is refused (only loopback "
                           f"is allowed): add \"routes\": {{\"allow\": [\"{want}\"]}} to its projects.json entry")
    if want not in listed:
        raise RouteRefused(f"project {project!r}: {model} on route {route} is not in routes.allow, so it is refused: add "
                           f"\"{want}\" to its routes.allow in projects.json")
    return want


def settings_env(path: Path, which: str) -> dict:
    """The env block of a client settings file, {} when the file is not there or sets none; RouteRefused when it is there
    and cannot be read, is not a JSON object, or holds an env that is not an object."""
    try:
        text = Path(path).read_text(encoding="utf-8-sig")
    except (FileNotFoundError, NotADirectoryError):
        return {}
    except (OSError, UnicodeDecodeError) as exc:
        raise RouteRefused(f"{which} {path} cannot be read ({type(exc).__name__}), so the host its env block may send the "
                           "client to cannot be read") from None
    try:
        data = json.loads(text)
    except ValueError:
        data = None
    env = data.get("env", {}) if isinstance(data, dict) else None
    if not isinstance(env, dict):
        raise RouteRefused(f"{which} {path} is not a JSON object with an env object, so the host its env block may send "
                           "the client to cannot be read")
    return {str(k): "" if v is None else str(v).lower() if isinstance(v, bool) else str(v) for k, v in env.items()}


def _client_view(cfg, read: bool, environ: Optional[Mapping[str, str]], names: Sequence[str],
                 tree: Optional[Path] = None) -> Tuple[dict, dict]:
    """The variables of `names` a send by the config's client runs with, and where each was set. A read runs with the
    inherited environment alone; a job natively with the inherited environment under its dispatch.client_env file, and
    under run_in with that file and run_in's secrets alone (tasks/dispatch_iso.py), which is all that crosses into the clone.
    Over that the client lays the env block of each settings file the adapter gives (settings_files), in its order: the
    user's and the managed ones on the host (none under run_in, whose client reads the image's), and the project's and
    the local one of `tree`, the folder the client runs in, when it is known."""
    from tasks import client_adapter

    inherited = os.environ if environ is None else environ
    names = (*names, client_adapter.of(cfg).config_dir_env)
    upper = {n.upper(): n for n in names}
    values: dict = {}
    where: dict = {}

    def put(source: Mapping[str, str], said: str) -> None:
        for key, value in source.items():
            name = upper.get(key.upper()) if os.name == "nt" else (key if key in names else None)
            if name:
                values[name], where[name] = value, said

    if read or not getattr(cfg, "run_in", None):
        put(inherited, "the inherited environment")
    if not read:
        _job_view(cfg, put, upper)
    adapter = client_adapter.of(cfg)
    host = read or not getattr(cfg, "run_in", None)
    for which, path in adapter.settings_files(str(values.get(adapter.config_dir_env, "")), tree, host):
        put(settings_env(path, which), f"the env block of {which} {path}")
    return values, where


def _job_view(cfg, put, upper: dict) -> None:
    from tasks import dispatch_client_env

    if getattr(cfg, "client_env", None):
        try:
            put(dispatch_client_env.read(cfg.client_env), f"dispatch.client_env {cfg.client_env}")
        except ValueError as exc:
            raise RouteRefused(f"{exc}, so the host the job's client is sent to cannot be read") from None
    for name, path in (cfg.run_in.secrets if getattr(cfg, "run_in", None) else ()):
        if name.upper() in upper:
            try:
                put({name: Path(path).read_text(encoding="utf-8").strip()}, f"run_in's secret file {path}")
            except (OSError, UnicodeDecodeError) as exc:
                raise RouteRefused(f"run_in's {name} file {path} cannot be read ({type(exc).__name__}), so the host the job's "
                                   "client is sent to cannot be read") from None


def client_routes(cfg, read: bool = False, environ: Optional[Mapping[str, str]] = None, tree: Optional[Path] = None) -> List[str]:
    """The routes a send by the config's headless client goes on: its client's route when no variable the client adapter
    names (address_env) sets an address, else <client>@<host> of each address set (_client_view says whose variables;
    `tree` is the folder the client runs in, when known, for its project and local settings files). RouteRefused when the
    env file or a settings file that is there cannot be read, an address names no host that can be read, or a provider
    switch (provider_env) is on with no address naming the provider's host: a redirect the check cannot read is refused."""
    from tasks import client_adapter

    adapter = client_adapter.of(cfg)
    values, where = _client_view(cfg, read, environ, (*adapter.address_env, *adapter.provider_env), tree)
    client = client_route(cfg.client)
    for switch, base in adapter.provider_env.items():
        if str(values.get(switch, "")).strip().lower() not in SWITCH_OFF and not str(values.get(base, "")).strip():
            raise RouteRefused(f"{switch}, set by {where[switch]}, sends the {client} client to a cloud provider's host the "
                               f"routes check cannot read: set {base} to that host's URL, so its line can be listed")
    hosts: List[str] = []
    for name in adapter.address_env:
        if not str(values.get(name, "")).strip():
            continue
        host = address_host(values[name])
        if not host:
            raise RouteRefused(f"{name}, set by {where[name]}, names no host the routes check can read, so the {client} "
                               "client's host is unknown: set it to the gateway's URL (https://<host>/...)")
        hosts.append(host)
    return [f"{client}@{h}" for h in dict.fromkeys(hosts)] or [client]


def client_lines(cfg, model: str, read: bool = False, environ: Optional[Mapping[str, str]] = None) -> List[str]:
    """The allow lines a send of the model by the config's headless client needs (client_routes)."""
    return [entry(r, model) for r in client_routes(cfg, read, environ)]


def client_send(cfg, model: str, read: bool = False, environ: Optional[Mapping[str, str]] = None, tree: Optional[Path] = None) -> str:
    """allowed for a send by a dispatch config's headless client, a job's or (`read`) a read's: the config's project, each
    route client_routes gives (`tree` the folder the client runs in, when known) and its projects file; the allow lines,
    comma-separated."""
    try:
        found = client_routes(cfg, read, environ, tree)
    except RouteRefused as exc:
        raise RouteRefused(f"project {cfg.project!r}: {model} on the {client_route(cfg.client)} client is refused: {exc}") from None
    return ", ".join(allowed(cfg.project, r, model, getattr(cfg, "projects_file", None)) for r in found)


def client_refused(cfg, model: str, read: bool = False, environ: Optional[Mapping[str, str]] = None, tree: Optional[Path] = None) -> str:
    """Why client_send refuses the send, or "" when it allows it."""
    try:
        client_send(cfg, model, read, environ, tree)
    except RouteRefused as exc:
        return str(exc)
    return ""


def refused(project: Optional[str], route: str, model: str, path: Optional[Path] = None) -> str:
    """Why allowed refuses the send, or "" when it allows it: for a plan that names a refusal and sends nothing."""
    try:
        allowed(project, route, model, path)
    except RouteRefused as exc:
        return str(exc)
    return ""


@contextmanager
def sending_for(project: Optional[str]) -> Iterator[None]:
    """Names the project whose text the sends inside go out for (current), for a send that is not handed its project: the
    reader provider's post, the hosted check and the local shadow check. A thread started with a copy of the context
    (contextvars.copy_context) sees it too; one that is not sees no project, so only loopback."""
    token = _PROJECT.set(project)
    try:
        yield
    finally:
        _PROJECT.reset(token)


def current() -> Optional[str]:
    """The project sending_for names here, or None."""
    return _PROJECT.get()


def worker_line(worker: str) -> List[str]:
    """The allow line a board worker's claim needs, none when its name opens with no letter."""
    family = worker_family(worker)
    return [entry(WORKER, family)] if family else []
