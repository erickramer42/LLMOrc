"""What dispatch needs of a project's host block (tasks/code_host.py) before a plain git project's job may start."""

import re
from typing import NamedTuple, Optional, Tuple

from tasks import code_host, dispatch_iso
from tasks.projects import Project, ProjectError


class Origin(NamedTuple):
    fetch: str
    push: Tuple[str, ...]


def origin(proj: Project) -> Origin:
    """The fetch url of the project root's origin remote and each url it pushes to; ValueError when git cannot say, so an
    unread origin never matches."""
    try:
        fetch = proj.git("remote", "get-url", "origin", timeout=30).strip()
        push = proj.git("remote", "get-url", "--push", "--all", "origin", timeout=30).split()
    except ProjectError as exc:
        raise ValueError(f"the project root's origin remote cannot be read: {exc}") from None
    return Origin(fetch, tuple(push))


def shown(url: str) -> str:
    """A remote's address without its user and password part, so an error naming it holds no token."""
    scheme = re.match(r"[A-Za-z][A-Za-z0-9+.-]*://", url)
    head, rest = (url[:scheme.end()], url[scheme.end():]) if scheme else ("", url)
    authority = re.split(r"[/\\]", rest, maxsplit=1)[0]
    if "@" not in authority:
        return url
    return head + rest[authority.rindex("@") + 1:]


class HostRead(NamedTuple):
    kind: str
    land: str
    merge_method: str


def check(entry: dict, host: code_host.Host, run_in: Optional[dispatch_iso.RunIn], arm: str, method: str,
          origin, probe) -> HostRead:
    """The host's kind, land and merge method for the dispatch block; ValueError naming the fix for one dispatch refuses.
    origin() is the project root's origin remote, its fetch url and each push url, a ValueError when git cannot say;
    probe() raises a ValueError naming git-hook-probe unless a passing probe record of host.remote is kept (hook_probe)."""
    if host.kind == "github":
        return HostRead("github", "", method)
    if host.kind == "gitlab":
        raise ValueError("dispatch has no gitlab client yet, so a gitlab project is not dispatched")
    if host.server_guard not in code_host.GUARDS or host.land not in code_host.LANDS:
        raise ValueError("a git host needs server_guard hook or none and a land")
    found = origin()
    if found.fetch != host.remote or not found.push or any(url != host.remote for url in found.push):
        pushes = ", ".join(repr(shown(url)) for url in found.push) or "nothing"
        raise ValueError(f"host.remote is {host.remote!r} and the project root's origin fetches from {shown(found.fetch)!r} "
                         f"and pushes to {pushes}; name the origin")
    if run_in is None and (host.server_guard == "none" or code_host.is_path_remote(host.remote)):
        why = "server_guard none" if host.server_guard == "none" else "a path or file:// remote"
        raise ValueError(f"a git host with {why} needs dispatch.run_in, so the job holds no push credential and no path to "
                         "the repository")
    if host.server_guard == "none" and run_in is not None and run_in.secrets:
        raise ValueError("a git host with server_guard none gives the job no secret under dispatch.run_in, since any one may "
                         "be a push credential")
    if host.server_guard == "hook":
        probe()
    if arm != "hold":
        raise ValueError(f"a git host takes dispatch.arm hold, and it is {arm}")
    want = code_host.LAND_METHOD[host.land]
    if "merge_method" in entry and entry["merge_method"] != want:
        took = f"merge_method {want}" if want else "no merge_method"
        raise ValueError(f"host.land {host.land} takes {took}, and dispatch.merge_method is {entry['merge_method']}")
    return HostRead("git", host.land, want or method)
