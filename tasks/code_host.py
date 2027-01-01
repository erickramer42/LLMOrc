"""A project's host block (github, gitlab or plain git), its shape checked; what dispatch needs of it is dispatch_config_host's."""

import re
from typing import Dict, NamedTuple, Optional

KINDS = ("github", "gitlab", "git")
GUARDS = ("hook", "none")
LANDS = ("ff", "squash", "merge", "handoff")
GIT_KEYS = ("kind", "remote", "server_guard", "land", "review_host")
HANDOFF = "handoff"
SCHEMES = ("https", "http", "ssh", "git", "file")
LAND_METHOD: Dict[str, Optional[str]] = {"ff": "rebase", "squash": "squash", "merge": "merge", "handoff": None}


class HostBlockError(ValueError):
    """A host block of the wrong shape; the message says what it takes."""


class Host(NamedTuple):
    kind: str = "github"
    remote: str = ""
    server_guard: str = ""
    land: str = ""
    review_host: str = ""


GITHUB = Host()


def is_path_remote(url: str) -> bool:
    """Whether a remote is a path on this machine (a file:// address, a drive or a plain path) and not a server's address:
    git reads `host:path` with no slash before the colon as ssh, and a one-letter host as a Windows drive."""
    text = url.strip()
    if text.lower().startswith("file://"):
        return True
    if "://" in text:
        return False
    scp = re.match(r"([^/\\:]+):", text)
    return not (scp and len(scp.group(1)) > 1)


def _remote(value, where: str) -> str:
    why = (f"{where}: host.remote takes the origin remote, an ssh, https or path address with no transport helper and no "
           "user or token in an https address")
    if not isinstance(value, str) or not value.strip() or value != value.strip() or any(c.isspace() for c in value):
        raise HostBlockError(why)
    if "::" in value:
        raise HostBlockError(why)
    scheme = re.match(r"([A-Za-z][A-Za-z0-9+.-]*)://", value)
    if scheme:
        name = scheme.group(1).lower()
        if name not in SCHEMES:
            raise HostBlockError(why)
        if name in ("https", "http") and "@" in value[scheme.end():].split("/", 1)[0]:
            raise HostBlockError(why)
    return value


def parse(value: object, where: str) -> Host:
    """The host block, checked; GITHUB when it is absent. An unknown kind, key or value is refused, and so is a plain git
    block that names no server_guard, since a missing guard must never read as one."""
    if value is None:
        return GITHUB
    if not isinstance(value, dict) or value.get("kind") not in KINDS:
        raise HostBlockError(f"{where}: host takes {{\"kind\": {', '.join(KINDS)}, ...}}")
    kind = value["kind"]
    if kind != "git":
        if set(value) != {"kind"}:
            raise HostBlockError(f"{where}: a {kind} host block takes kind alone; the github and github_host keys name the "
                                 "repository and its server")
        return Host(kind)
    extra = set(value) - set(GIT_KEYS)
    if extra:
        raise HostBlockError(f"{where}: a git host block takes {', '.join(GIT_KEYS)}, not {', '.join(sorted(extra))}")
    if "server_guard" not in value or value["server_guard"] not in GUARDS:
        raise HostBlockError(f"{where}: a git host block takes server_guard hook (a server hook refuses a push the job may "
                             "not make) or none (the job holds no push credential, which needs dispatch.run_in)")
    if value.get("land") not in LANDS:
        raise HostBlockError(f"{where}: a git host block takes land {', '.join(LANDS)}")
    review = value.get("review_host", "")
    if "review_host" in value and value["land"] != HANDOFF:
        raise HostBlockError(f"{where}: host.review_host is taken only with land {HANDOFF}, and land is {value['land']}")
    if not isinstance(review, str) or ("review_host" in value and not review.strip()):
        raise HostBlockError(f"{where}: host.review_host takes text naming where a person sends a handed-off change")
    return Host(kind, _remote(value.get("remote"), where), value["server_guard"], value["land"], review.strip())
