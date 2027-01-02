"""`report-bug --export [PATH]`: an outside user's defect report as a redacted local file; no key, login, coordinator or network."""

import getpass
import json
import os
import platform
import re
import subprocess
import sys
import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Dict, FrozenSet, List, Optional, Pattern, Tuple

from agent_tools import VERSION
from agent_tools.report_fields import DEST, LIMITS, ReportError, check_fields, short_key
from tasks import github_host

TOOLS_ROOT = Path(__file__).resolve().parent.parent
PYPROJECT = TOOLS_ROOT / "pyproject.toml"
SHORTEST_NAME_REPLACED = 3
DIFF = re.compile(r"\bdiff --git [ab]/|@@ -\d+(?:,\d+)? \+\d+(?:,\d+)? @@")
NAME_CHARS = r"""[^\\/\s"'<>|*?:;,()\[\]]+"""
HOME_SHAPE = re.compile(r"(?i)(?:(?<![A-Za-z])[a-z]:|(?<![\w.%-])/mnt/[a-z](?=[\\/])|(?<![\w.%-])/[a-z](?=[\\/])|(?<![\w.%:/\\-]))"
                        r"[\\/]+(?:users|home)[\\/]+" + NAME_CHARS)
UNC = re.compile(r"""(?<![\w:/\\])(?:\\\\|//)([^\\/\s"'<>|]+)[\\/]([^\\/\s"'<>|]+)""")
REMOTE_SHAPE = re.compile(r"""(?i)\b(?:git\+ssh|ssh|git)://[^\s"'<>]+|\bhttps?://[^\s/"'<>@]+@[^\s"'<>]+"""
                          r"""|(?<![\w.+-])[\w.-]+@[\w.-]+:(?!//)[\w./~-]*\w""")
EMAIL = re.compile(r"(?<![\w.+-])[\w.+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}\b")
PRIVATE_IP = re.compile(r"(?i)\b(?:10(?:\.\d{1,3}){3}|192\.168(?:\.\d{1,3}){2}|172\.(?:1[6-9]|2\d|3[01])(?:\.\d{1,3}){2}"
                        r"|169\.254(?:\.\d{1,3}){2}|100\.(?:6[4-9]|[7-9]\d|1[01]\d|12[0-7])(?:\.\d{1,3}){2})\b"
                        r"|(?<![\w:])(?:f[cd][0-9a-f]{2}|fe80):[0-9a-f:]*[0-9a-f]")
RULES = ("project-root", "remote", "remote-shape", "home", "home-shape", "unc", "email", "private-ip", "host", "user",
         "project-name", "fold")


@dataclass(frozen=True)
class Machine:
    """What on this machine names the person or their work; each value is replaced wherever it shows. `projects` holds
    (name, root) pairs in the projects file's order, numbered <project-1> on; with `fold` (Windows, macOS) a name or path
    matches in any case."""
    homes: Tuple[str, ...] = ()
    users: Tuple[str, ...] = ()
    hosts: Tuple[str, ...] = ()
    projects: Tuple[Tuple[str, str], ...] = ()
    remotes: Tuple[str, ...] = ()
    fold: bool = False


def _git(root: Path, *args: str) -> str:
    try:
        return subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True, timeout=10).stdout
    except (OSError, subprocess.SubprocessError):
        return ""


def _projects(remotes: List[str]) -> List[Tuple[str, str]]:
    """The projects file's names and resolved roots, when there is one; the export never needs it."""
    from tasks.projects import projects_path
    try:
        path = projects_path()
        entries = json.loads(path.read_text(encoding="utf-8"))["projects"]
    except (OSError, ValueError, KeyError, TypeError):
        return []
    out = []
    for name, entry in entries.items() if isinstance(entries, dict) else ():
        root = entry.get("root") if isinstance(entry, dict) else None
        out.append((str(name), str((path.parent / root).resolve()) if isinstance(root, str) and root else ""))
        github = entry.get("github") if isinstance(entry, dict) else None
        if isinstance(github, str) and "/" in github:
            remotes += [github_host.page_url(github, host=_host(entry)), github]
    return out


def _host(entry: dict) -> str:
    """The project's github_host, or the default one when it names none or a bad one: the export reads, never checks."""
    try:
        return github_host.parse(entry.get(github_host.SETTING))
    except github_host.HostError:
        return github_host.DEFAULT_HOST


def machine(cwd: Optional[Path] = None) -> Machine:
    """This machine's values, read locally: the environment, the projects file if any, and `git config` of the current folder
    and of the tools' checkout."""
    env = os.environ
    homes = {str(Path.home()), *(env.get(k, "") for k in ("USERPROFILE", "HOME")), env.get("HOMEDRIVE", "") + env.get("HOMEPATH", "")}
    users = {env.get(k, "") for k in ("USERNAME", "USER", "LOGNAME")}
    try:
        users.add(getpass.getuser())
    except (OSError, KeyError, ImportError):
        pass
    hosts = {platform.node(), env.get("COMPUTERNAME", ""), env.get("HOSTNAME", "")}
    hosts |= {h.split(".")[0] for h in hosts}
    remotes: List[str] = []
    for root in (cwd or Path.cwd(), TOOLS_ROOT):
        remotes += [line.split(None, 1)[1].strip() for line in _git(root, "config", "--get-regexp", r"^remote\..*\.url$").splitlines()
                    if len(line.split(None, 1)) == 2]
    projects = _projects(remotes)

    def kept(values) -> Tuple[str, ...]:
        return tuple(sorted({v for v in values if v and v.strip()}, key=lambda v: (-len(v), v)))
    return Machine(homes=kept(homes), users=kept(users), hosts=kept(hosts), projects=tuple(projects), remotes=kept(remotes),
                   fold=sys.platform.startswith(("win", "darwin")))


def path_pattern(path: str) -> Optional[str]:
    """A path as a pattern for each way it is written: either slash, doubled in JSON, and a drive as C:, /c or /mnt/c."""
    text = path.replace("\\", "/").rstrip("/")
    drive = re.match(r"([A-Za-z]):(/.*)?$", text)
    if drive:
        d = drive.group(1)
        lead, rest = rf"(?<![A-Za-z])(?:[{d.lower()}{d.upper()}]:|/(?:mnt/)?[{d.lower()}{d.upper()}](?=[\\/]))", drive.group(2) or ""
    elif text.startswith("/"):
        lead, rest = "", text
    else:
        return None
    parts = [p for p in rest.split("/") if p]
    return (lead + "".join(r"[\\/]+" + re.escape(p) for p in parts) + r"(?![\w.-])") if parts else None


def word_pattern(value: str) -> Optional[str]:
    return rf"(?<![\w<]){re.escape(value)}(?![\w>])" if len(value) >= SHORTEST_NAME_REPLACED else None


def rules(m: Machine, skip: FrozenSet[str] = frozenset()) -> List[Tuple[str, Pattern, Callable]]:
    """(rule, pattern, replacement) in the order they apply: the longest and most specific first. `skip` names rules left
    out, which the tests use to see each row fail without its rule."""
    flags = re.I if m.fold and "fold" not in skip else 0
    out: List[Tuple[str, Pattern, Callable]] = []

    def add(rule: str, pattern: Optional[str], text: str) -> None:
        if pattern and rule not in skip:
            out.append((rule, re.compile(pattern, flags), lambda _match, text=text: text))
    numbered = [(f"<project-{n}>", name, root) for n, (name, root) in enumerate(m.projects, 1)]
    for mark, _name, root in sorted(numbered, key=lambda p: -len(p[2])):
        add("project-root", path_pattern(root) if root else None, mark)
    for remote in m.remotes:
        add("remote", rf"(?<![\w/]){re.escape(remote)}(?:\.git)?(?![\w.-])", "<remote>")
    if "remote-shape" not in skip:
        out.append(("remote-shape", REMOTE_SHAPE, lambda _match: "<remote>"))
    for home in m.homes:
        add("home", path_pattern(home), "<home>")
    for rule, pattern, repl in (("home-shape", HOME_SHAPE, lambda _match: "<home>"),
                                ("unc", UNC, lambda match: match.group(0)[:2] + "<host>" + match.group(0)[2 + len(match.group(1))]
                                 + "<share>"),
                                ("email", EMAIL, lambda _match: "<email>"), ("private-ip", PRIVATE_IP, lambda _match: "<private-ip>")):
        if rule not in skip:
            out.append((rule, pattern, repl))
    for host in m.hosts:
        add("host", word_pattern(host), "<host>")
    for user in m.users:
        add("user", word_pattern(user), "<user>")
    for mark, name, _root in sorted(numbered, key=lambda p: -len(p[1])):
        add("project-name", word_pattern(name), mark)
    return out


def redact(text: str, m: Machine, skip: FrozenSet[str] = frozenset()) -> str:
    for _rule, pattern, repl in rules(m, skip):
        text = pattern.sub(repl, text)
    return text


def tracker(pyproject: Optional[Path] = None) -> Optional[str]:
    """Where the tools take defect reports: `[project.urls] Issues` in their pyproject.toml, so a fork names its own."""
    try:
        data = tomllib.loads((pyproject or PYPROJECT).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    urls = data.get("project", {}).get("urls", {})
    url = urls.get("Issues") if isinstance(urls, dict) else None
    return url.strip() if isinstance(url, str) and url.strip() else None


def environment(m: Machine, sha: Optional[str]) -> Dict[str, str]:
    head = sha or _git(TOOLS_ROOT, "rev-parse", "HEAD").strip()
    return {"tools": VERSION, "sha": head if re.fullmatch(r"[0-9a-f]{7,40}", head) else "unknown",
            "os": redact(f"{platform.system()} {platform.release()} ({platform.machine()})", m),
            "python": platform.python_version()}


def render(fields: Dict[str, str], env: Dict[str, str], key: str) -> str:
    lines = [f"key: {key}", *(f"{name}: {fields[name]}" for name in LIMITS if name in fields and name != "sha"),
             *(f"{name}: {value}" for name, value in env.items())]
    return "\n".join(["# Defect report", "",
                      "Made by `report-bug --export` on the reporter's machine. Each value is data from the report, with paths, "
                      "user, host and project names, remotes, emails and private addresses replaced by <placeholders>; no "
                      "diff, transcript or log text is in it.", "", "```text", *lines, "```", ""])


def export(args, m: Machine) -> Tuple[Path, str, str]:
    """(path written, its text, key); raises ReportError naming the field, or the path that is already there."""
    fields = check_fields({name: getattr(args, DEST.get(name, name), None) for name in LIMITS})
    for name, text in fields.items():
        if DIFF.search(text):
            raise ReportError(f"--{name} holds a diff line: the export carries no diff, so say in words what the change did")
    clean = {name: redact(text, m) for name, text in fields.items()}
    key = short_key(VERSION.split(".")[0], clean)
    text = render(clean, environment(m, clean.get("sha")), key)
    path = Path(args.export) if args.export else Path.cwd() / f"bug-report-{key}.md"
    try:
        with path.open("x", encoding="utf-8", newline="\n") as handle:
            handle.write(text)
    except FileExistsError:
        raise ReportError(f"{path} is already there: name another --export PATH, or move that file") from None
    return path, text, key


def main(args) -> int:
    try:
        path, text, key = export(args, machine())
    except ReportError as exc:
        print(f"cannot export the report: {exc}", file=sys.stderr)
        return 1
    except OSError as exc:
        print(f"cannot write the report: {exc}", file=sys.stderr)
        return 2
    url = tracker()
    where = f"file it at {url}" if url else ("no tracker is configured ([project.urls] Issues in the tools' pyproject.toml): "
                                             "send it to the tools' maintainers")
    if getattr(args, "json", False):
        print(json.dumps({"version": VERSION, "action": "report-bug --export",
                          "result": {"path": str(path), "key": key, "tracker": url, "text": text}}, indent=1))
    else:
        print(text + f"wrote {path}: read every line above, then {where}; a security defect goes to private vulnerability "
                     "reporting, never a public issue")
    return 0
