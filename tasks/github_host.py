"""A project's github_host setting (a bare host name) and every address, gh environment and token name built from it."""

import os
import re
from typing import Mapping, Optional

DEFAULT_HOST = "github.com"
SETTING = "github_host"
TOKEN_VAR = "LLMORC_GH_TOKEN"
TOKEN_VARS = ("GH_TOKEN", "GITHUB_TOKEN", "GH_ENTERPRISE_TOKEN", "GITHUB_ENTERPRISE_TOKEN", TOKEN_VAR)
FORWARDER = "webhook-forwarder."
LABEL = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?")
MAX_HOST = 253


class HostError(ValueError):
    """A github_host that is not a bare host name; the message says what is wrong with it."""


def parse(value: object, where: str = "github_host") -> str:
    """The host a setting names, lower case; DEFAULT_HOST when it is absent. A bare name only: a scheme, a path, a
    user, a token, a port, a space or an address with no dot is refused, so no credential or route is ever held here."""
    if value is None:
        return DEFAULT_HOST
    if not isinstance(value, str) or not value.strip():
        raise HostError(f"{where}: a host name such as {DEFAULT_HOST}, not {value!r}")
    text = value.strip()
    for mark, what in (("://", "a scheme"), ("@", "a user or a token"), ("/", "a path"), ("\\", "a path"),
                       (":", "a scheme or a port"), ("?", "a query"), ("#", "a fragment")):
        if mark in text:
            raise HostError(f"{where}: {value!r} holds {what}; give the bare host name, such as {DEFAULT_HOST}")
    host = text.lower().rstrip(".")
    labels = host.split(".")
    if len(host) > MAX_HOST or len(labels) < 2 or not all(LABEL.fullmatch(label) for label in labels):
        raise HostError(f"{where}: {value!r} is not a host name such as {DEFAULT_HOST} "
                        "(dotted labels of letters, digits and hyphens)")
    return host


def clone_url(repo: str, host: str = DEFAULT_HOST) -> str:
    """The address git fetches the repository (OWNER/NAME) from."""
    return f"https://{host}/{repo}.git"


def page_url(repo: str, path: str = "", host: str = DEFAULT_HOST) -> str:
    """The address of a page of the repository, such as pull/7; the repository's own page for no path."""
    return f"https://{host}/{repo}" + (f"/{path.lstrip('/')}" if path else "")


def forwarder_host(host: str = DEFAULT_HOST) -> str:
    """The host a gh webhook forward hook's url names: the forwarder a server runs for its own events, which an
    enterprise server may not have."""
    return FORWARDER + host


def token_var(host: str = DEFAULT_HOST) -> str:
    """The variable holding the review account's token for the host."""
    return TOKEN_VAR if host == DEFAULT_HOST else f"{TOKEN_VAR}_{re.sub(r'[^A-Z0-9]', '_', host.upper())}"


def is_review_token(name: str) -> bool:
    """Whether the environment variable holds a review account's token, for any host: what a job or a pool call never gets."""
    upper = name.upper()
    return upper == TOKEN_VAR or upper.startswith(TOKEN_VAR + "_")


def token(host: str = DEFAULT_HOST, environ: Optional[Mapping[str, str]] = None) -> str:
    """The review account's token for the host, or "" when its variable holds none."""
    return (os.environ if environ is None else environ).get(token_var(host), "")


def gh_kwargs(host: str = DEFAULT_HOST) -> dict:
    """What a subprocess.run of gh takes for the host beyond its own arguments: nothing for github.com, so the default's
    call is unchanged, else its environment (gh_env). A call spreads it: run([...], capture_output=True, **gh_kwargs(host))."""
    return {} if host == DEFAULT_HOST else {"env": gh_env(host)}


def gh_env(host: str = DEFAULT_HOST, env: Optional[Mapping[str, str]] = None, secret: Optional[str] = None) -> Optional[dict]:
    """The environment of a gh call on the host. For github.com: env as it is (None for none, so gh inherits it), the
    default's call unchanged, with secret as GH_TOKEN when given. For another host: env or the process environment
    with GH_HOST set and every token name dropped, so none made for github.com reaches it, and secret as
    GH_ENTERPRISE_TOKEN when given."""
    if host == DEFAULT_HOST:
        if secret is None:
            return None if env is None else dict(env)
        return {**(os.environ if env is None else env), "GH_TOKEN": secret}
    out = {k: v for k, v in (os.environ if env is None else env).items() if k not in TOKEN_VARS}
    out["GH_HOST"] = host
    if secret is not None:
        out["GH_ENTERPRISE_TOKEN"] = secret
    return out
