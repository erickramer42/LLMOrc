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
    """The allow line of a route and model: local:<model>@<host> for local@<host>, else <route>:<model>."""
    if route.startswith(LOCAL + "@"):
        return f"{LOCAL}:{model}@{route[len(LOCAL) + 1:]}"
    return f"{route}:{model}"


def _valid(line: object) -> bool:
    return isinstance(line, str) and bool(LOCAL_ENTRY.fullmatch(line) if line.startswith(LOCAL + ":") else CLIENT_ENTRY.fullmatch(line))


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


def client_send(cfg, model: str) -> str:
    """allowed for a send by a dispatch config's headless client: the config's project, its client's route and its
    projects file."""
    return allowed(cfg.project, client_route(cfg.client), model, getattr(cfg, "projects_file", None))


def client_refused(cfg, model: str) -> str:
    """Why client_send refuses the send, or "" when it allows it."""
    try:
        client_send(cfg, model)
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
