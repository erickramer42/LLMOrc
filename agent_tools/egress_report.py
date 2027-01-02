"""config-check --egress: each way a project's text can leave the machine, on, off or unknown, from its projects.json entry and the environment alone, printing hosts and never a credential."""

import ipaddress
import json
import os
import re
import sys
from pathlib import Path
from typing import Callable, List, Mapping, NamedTuple, Optional, Tuple
from urllib.parse import urlsplit

from tasks import dispatch_config, github_host
from tasks.projects import load_project

READ_MODELS = {"pre_read": dispatch_config.PreRead._field_defaults["model"],
               "safety_read": dispatch_config.SafetyRead._field_defaults["model"],
               "hand_read": dispatch_config.HandRead._field_defaults["model"]}
ON, OFF, UNKNOWN = "on", "off", "unknown"
WEB_TOOLS = ("WebSearch", "WebFetch")
ROLES = ("code_reviewer", "auto_engineer")
SHADOW_ROUTES = ("lumo", "local")
OLLAMA_URL = ("LLMORCH_OLLAMA_URL", "http://localhost:11434/api/chat")
OPENAI_URL = ("LLMORCH_OPENAI_URL", "http://localhost:8000/v1/chat/completions")
OTLP_URL = "http://localhost:4318"
TELEMETRY_OFF = ("DISABLE_TELEMETRY", "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC")
FALSE_WORDS = ("", "0", "false", "no", "off")


class Row(NamedTuple):
    route: str
    state: str
    detail: str
    setting: str


Entry = dict
Env = Mapping[str, str]


def host_of(url: str) -> Optional[str]:
    """The host of a URL, lower case, with no user, password, port, path or query (a credential in a URL never reaches a row);
    None when it names none."""
    try:
        return urlsplit(url.strip() if "//" in url else "//" + url.strip()).hostname
    except ValueError:
        return None


def loopback(host: str) -> bool:
    if host.rstrip(".") == "localhost" or host.endswith(".localhost"):
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def _block(entry: Entry, key: str) -> dict:
    value = entry.get(key)
    return value if isinstance(value, dict) else {}


def _program(command: str) -> str:
    """A program's file name, with no folder (a path names the user)."""
    return re.split(r"[\\/]", command.strip())[-1]


def _command(env: Env, name: str) -> Tuple[Optional[str], bool]:
    """(the program of the JSON command list the variable holds, whether it is set): None for a value llmorch.config._env_command
    rejects, which is any but a list of strings one of which holds {system_file}."""
    raw = env.get(name, "")
    if not raw.strip():
        return None, False
    try:
        value = json.loads(raw)
    except ValueError:
        return None, True
    ok = (isinstance(value, list) and all(isinstance(a, str) for a in value) and any("{system_file}" in a for a in value)
          and value[0].strip())
    return (_program(value[0]) if ok else None), True


def client(entry: Entry, env: Env) -> Row:
    named = _block(entry, "dispatch").get("client")
    if isinstance(named, str) and named.strip():
        return Row("client", ON, f"{_program(named)}, which sends a job's text to its own model host", "dispatch.client")
    return Row("client", UNKNOWN, "no dispatch.client: the client a lane runs is chosen outside this file", "dispatch.client")


def models(entry: Entry, env: Env) -> Row:
    dispatch = _block(entry, "dispatch")
    found = []
    for key in ("pre_read", "safety_read", "hand_read"):
        block = dispatch.get(key)
        if isinstance(block, dict) and block.get("on", key == "pre_read") is True:
            found.append((f"dispatch.{key}.on", f"{key} {block.get('model') or READ_MODELS[key]}"))
    if isinstance(dispatch.get("headless_check"), dict):
        found.append(("dispatch.headless_check", f"headless_check {dispatch['headless_check'].get('model') or 'opus'}"))
    if isinstance(dispatch.get("fix_models"), list) and dispatch["fix_models"]:
        found.append(("dispatch.fix_models", "fix_models " + "/".join(str(m) for m in dispatch["fix_models"])))
    if isinstance(entry.get("pool"), dict) and entry["pool"].get("command"):
        found.append(("pool.command", "pool"))
    if not found:
        return Row("models", OFF, "no read, check or pool names a model", "dispatch.pre_read.on, dispatch.safety_read.on, "
                   "dispatch.hand_read.on, dispatch.headless_check, dispatch.fix_models, pool.command")
    return Row("models", ON, ", ".join(d for _, d in found), ", ".join(s for s, _ in found))


def code_host(entry: Entry, env: Env) -> Row:
    if isinstance(entry.get("github"), str) and entry["github"].strip():
        return Row("code_host", ON, host_of(env.get("GH_HOST", "")) or github_host.DEFAULT_HOST, "github, GH_HOST")
    return Row("code_host", UNKNOWN, "no github key: the host is the one origin names", "github")


def reader_urls(entry: Entry, env: Env) -> Row:
    """The URL each local reader role posts to, by its provider: any host that is not loopback is on."""
    urls = {"ollama": OLLAMA_URL, "openai": OPENAI_URL}
    hosts, unknown, names = [], False, []
    for role in ROLES:
        variable = f"LLMORCH_{role.upper()}_PROVIDER"
        provider = (env.get(variable) or "ollama").strip()
        if provider not in urls:
            unknown = True
            names.append(variable)
            continue
        name, default = urls[provider]
        host = host_of(env.get(name) or default)
        if host is None:
            unknown = True
            names.append(name)
        elif not loopback(host):
            hosts.append(host)
            names.append(name)
    if hosts:
        return Row("reader_urls", ON, ", ".join(sorted(set(hosts))), ", ".join(sorted(set(names))))
    if unknown:
        return Row("reader_urls", UNKNOWN, "a provider or URL this check cannot read", ", ".join(sorted(set(names))))
    return Row("reader_urls", OFF, "loopback only", "LLMORCH_OLLAMA_URL, LLMORCH_OPENAI_URL")


def _command_row(route: str, name: str, env: Env, hosts: str = "") -> Row:
    program, given = _command(env, name)
    if not given:
        return Row(route, OFF, "no command", name)
    if program is None:
        return Row(route, UNKNOWN, f"rejected by llmorch.config: {name} takes a JSON list of strings, one holding {{system_file}}", name)
    reach = sorted({h.rsplit("@", 1)[-1].strip() for h in hosts.split(",") if h.strip()})
    return Row(route, ON, f"{program}" + (f", reaching {', '.join(reach)}" if reach else ""), name)


def hosted(entry: Entry, env: Env) -> Row:
    return _command_row("hosted_command", "LLMORCH_HOSTED_CHECK_COMMAND", env)


REVIEW_SETTING = "lanes.json hosts.steps.review, hosts.json model_url_env"


def review_host(entry: Entry, env: Env, projects: Optional[Path] = None) -> Row:
    """The model servers of the hosts.json hosts the profile's lanes.json hosts.steps.review may send the local check
    to (ADR-0242 step 6), by the variable each model_url_env names: any host that is not loopback is on."""
    profile = entry.get("profile")
    if not isinstance(profile, str) or not profile.strip():
        return Row("review_host", OFF, "no profile, so no lanes.json names the review step", REVIEW_SETTING)
    if projects is None:
        return Row("review_host", UNKNOWN, "no projects file to find the profile from", REVIEW_SETTING)
    from agent_tools import host_place, hosts

    try:
        data = json.loads((projects.parent / profile / "lanes.json").read_text(encoding="utf-8"))
        spec = host_place.steps(data.get("hosts") if isinstance(data, dict) else None).get("review")
        filed = hosts.load(projects.parent / hosts.FILE) if spec is not None else []
    except FileNotFoundError:
        return Row("review_host", OFF, "the profile has no lanes.json", REVIEW_SETTING)
    except (OSError, ValueError):
        return Row("review_host", UNKNOWN, "a lanes.json or hosts.json this check cannot read", REVIEW_SETTING)
    if spec is None:
        return Row("review_host", OFF, "lanes.json names no review step", REVIEW_SETTING)
    found, unknown = [], []
    for host in filed:
        value = (env.get(host.model_url_env) or "").strip() if host.model_url_env and host_place.holds(host, spec) else ""
        name = host_of(value) if value else ""
        if name is None:
            unknown.append(host.model_url_env)
        elif name and not loopback(name):
            found.append(f"{host.name} at {name}")
    if found:
        return Row("review_host", ON, ", ".join(found), REVIEW_SETTING)
    if unknown:
        return Row("review_host", UNKNOWN, f"{', '.join(unknown)} holds a URL this check cannot read", REVIEW_SETTING)
    return Row("review_host", OFF, "no review host's model server off loopback", REVIEW_SETTING)


def verify(entry: Entry, env: Env) -> Row:
    return _command_row("verify_command", "LLMORCH_VERIFY_COMMAND", env, env.get("LLMORCH_VERIFY_PASS_HOSTS", ""))


def shadow(entry: Entry, env: Env) -> Row:
    named = [r.strip() for r in env.get("LLMORCH_SHADOW_CHECKERS", "").split(",") if r.strip()]
    if any(r not in SHADOW_ROUTES for r in named):
        return Row("shadow_command", UNKNOWN, "a route this check does not know", "LLMORCH_SHADOW_CHECKERS")
    if "lumo" in named:
        return Row("shadow_command", ON, "lumo, a hosted worker", "LLMORCH_SHADOW_CHECKERS")
    if entry.get("shadow_readers") or entry.get("tribunal_shadow") is True:
        return Row("shadow_command", UNKNOWN, "shadow readers name workers whose model host this file does not say",
                   "shadow_readers, tribunal_shadow")
    return Row("shadow_command", OFF, "local model only" if named else "no checker", "LLMORCH_SHADOW_CHECKERS")


def tracing(entry: Entry, env: Env) -> Row:
    kind = env.get("LLMORCH_OTEL", "").strip().lower()
    if kind in ("", "console"):
        return Row("tracing", OFF, kind or "no exporter", "LLMORCH_OTEL")
    if kind != "otlp":
        return Row("tracing", UNKNOWN, "LLMORCH_OTEL names neither otlp nor console", "LLMORCH_OTEL")
    setting = "OTEL_EXPORTER_OTLP_TRACES_ENDPOINT" if env.get("OTEL_EXPORTER_OTLP_TRACES_ENDPOINT") else "OTEL_EXPORTER_OTLP_ENDPOINT"
    host = host_of(env.get(setting) or OTLP_URL)
    if host is None:
        return Row("tracing", UNKNOWN, "an endpoint this check cannot read", setting)
    return Row("tracing", OFF if loopback(host) else ON, host, setting)


def state_backup(entry: Entry, env: Env) -> Row:
    block = entry.get("state_backup")
    if block is None:
        return Row("state_backup", OFF, "no state_backup block", "state_backup.host")
    host = block.get("host") if isinstance(block, dict) else None
    if not isinstance(host, str) or not host.strip():
        return Row("state_backup", UNKNOWN, "state_backup names no host", "state_backup.host")
    return Row("state_backup", ON, host.rsplit("@", 1)[-1], "state_backup.host")


def webhook(entry: Entry, env: Env) -> Row:
    if env.get("GH_WEBHOOK_SECRET"):
        return Row("webhook", ON, "gh webhook forward, from the code host to 127.0.0.1", "GH_WEBHOOK_SECRET")
    if isinstance(entry.get("github"), str) and entry["github"].strip():
        return Row("webhook", UNKNOWN, "a gh-webhook task may be registered: this check reads no scheduled task", "github")
    return Row("webhook", OFF, "no github key", "github")


def web_tools(entry: Entry, env: Env) -> Row:
    allowed = _block(entry, "dispatch").get("allowed_tools")
    named = sorted({p.split("(", 1)[0].strip() for p in allowed if isinstance(p, str)} & set(WEB_TOOLS)) if isinstance(allowed, list) else []
    if named:
        return Row("web_tools", ON, ", ".join(named), "dispatch.allowed_tools")
    return Row("web_tools", OFF, "no web tool allowed", "dispatch.allowed_tools")


def arm(entry: Entry, env: Env) -> Row:
    dispatch = entry.get("dispatch")
    if not isinstance(dispatch, dict):
        return Row("arm", OFF, "no dispatch block", "dispatch.arm")
    value = dispatch.get("arm", "auto")
    if value == "auto":
        return Row("arm", ON, "a clear job pull request is armed to merge on the code host", "dispatch.arm")
    if value == "hold":
        return Row("arm", OFF, "arm is hold", "dispatch.arm")
    return Row("arm", UNKNOWN, "dispatch.arm is neither auto nor hold", "dispatch.arm")


def telemetry(entry: Entry, env: Env) -> Row:
    """Whether a job's environment, the process's own, leaves the client's telemetry on: a job runs only under a dispatch block."""
    if not isinstance(entry.get("dispatch"), dict):
        return Row("client_telemetry", OFF, "no dispatch block, so no job", ", ".join(TELEMETRY_OFF))
    held = [n for n in TELEMETRY_OFF if env.get(n, "").strip().lower() not in FALSE_WORDS]
    if held:
        return Row("client_telemetry", OFF, f"{held[0]} is set", ", ".join(TELEMETRY_OFF))
    return Row("client_telemetry", ON, "neither switch is set in the environment a job inherits", ", ".join(TELEMETRY_OFF))


ROUTES: Tuple[Callable[[Entry, Env], Row], ...] = (client, models, code_host, reader_urls, hosted, shadow, verify, tracing, state_backup,
                                                   webhook, web_tools, arm, telemetry)


def report(entry: Entry, env: Env, projects: Optional[Path] = None) -> List[Row]:
    """Each route's row, and the review host's after the shadow check's, its profile found beside `projects`."""
    rows = [route(entry, env) for route in ROUTES]
    at = ROUTES.index(shadow) + 1
    return rows[:at] + [review_host(entry, env, projects)] + rows[at:]


def local_only(entry: Entry) -> bool:
    return entry.get("local_only") is True


def breaches(entry: Entry, rows: List[Row]) -> List[Row]:
    """The routes that are on in a project whose local_only is true."""
    return [r for r in rows if r.state == ON] if local_only(entry) else []


def lines(name: str, entry: Entry, rows: List[Row]) -> List[str]:
    width = max(len(r.route) for r in rows)
    out = [f"{name}: local_only {'true' if local_only(entry) else 'false'}"]
    out += [f"  {r.route:<{width}}  {r.state:<7}  {r.detail}  [{r.setting}]" for r in rows]
    bad = breaches(entry, rows)
    if bad:
        out.append(f"{name}: local_only is true and {len(bad)} route{'s are' if len(bad) != 1 else ' is'} on: "
                   f"{', '.join(r.route for r in bad)}: turn each off at the setting in brackets, or set local_only false")
    return out


def load_error(name: str, entry: Entry, path: Path) -> str:
    """The error this checkout's loaders give for the project (tasks.projects, then the dispatch block when it has one), or an
    empty string: a project that does not load is a load error, not a row."""
    try:
        load_project(name, path)
        if "dispatch" in entry:
            dispatch_config.load(name, path)
    except Exception as exc:
        return str(exc) if isinstance(exc, ValueError) else f"{type(exc).__name__}: {exc}"
    return ""


def main(args, env: Optional[Env] = None, projects: Optional[Path] = None) -> int:
    """Exit 0 when no project with local_only true has a route on, 1 when one has, 2 when projects.json could not be read."""
    from tasks.projects import projects_path

    env = os.environ if env is None else env
    path = projects or (Path(args.projects_file) if args.projects_file else projects_path())
    try:
        top = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        print(f"cannot read the egress routes: {path}: {exc}", file=sys.stderr)
        return 2
    entries = top.get("projects") if isinstance(top, dict) else None
    if not isinstance(entries, dict):
        print(f"cannot read the egress routes: {path.name} has no projects object", file=sys.stderr)
        return 2
    names = list(args.project or entries)
    missing = [n for n in names if not isinstance(entries.get(n), dict)]
    if missing:
        print(f"cannot read the egress routes: no project {', '.join(map(repr, missing))} in {path.name}", file=sys.stderr)
        return 2
    for n in names:
        problem = load_error(n, entries[n], path)
        if problem:
            print(f"cannot read the egress routes: {n} does not load: {problem}", file=sys.stderr)
            return 2
    found = {n: report(entries[n], env, path) for n in names}
    failed = [n for n in names if breaches(entries[n], found[n])]
    if getattr(args, "json", False):
        print(json.dumps({"projects": [{"project": n, "local_only": local_only(entries[n]),
                                        "routes": [r._asdict() for r in found[n]]} for n in names]}, indent=1))
    else:
        print("\n".join(line for n in names for line in lines(n, entries[n], found[n])))
    return 1 if failed else 0
