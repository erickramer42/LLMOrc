"""The refusal of a model request under a dispatcher job's marker, unless its endpoint is a test fake; standard library only."""

import os
import subprocess
from typing import Callable, Iterable
from urllib.parse import urlsplit

JOB_VAR = "LLMORCH_JOB_DENY_FILE"
TEST_HOSTS = (".invalid", ".test", ".example")
REAL_RUN = (subprocess.run,)


class LiveModelRefused(RuntimeError):
    """A dispatcher job asked a model server for a reply; the message names the endpoint."""


def in_job() -> bool:
    """Whether this process runs under a dispatcher job's marker."""
    return bool(os.environ.get(JOB_VAR, "").strip())


def test_fake(url: str, sender: Callable, real: Iterable[Callable]) -> bool:
    """Whether the request goes to a test fake: its sender is none of the real network calls (a test patched it or passed
    its own), or its host ends in a name RFC 2606 keeps for tests."""
    if not any(sender is r for r in real):
        return True
    host = (urlsplit(str(url)).hostname or "").lower()
    return host.endswith(TEST_HOSTS) or host in (t.lstrip(".") for t in TEST_HOSTS)


def check(url: str, sender: Callable, real: Iterable[Callable]) -> None:
    """Raises LiveModelRefused when a dispatcher job sends a live request to the model server at url."""
    if in_job() and not test_fake(url, sender, tuple(real)):
        raise LiveModelRefused(f"a dispatcher job never sends a request to a model server ({url}): it holds no GPU slot; "
                               "run the unit tests, which fake the server, and leave model runs to an interactive lane")


def check_command(argv: Iterable[str], sender: Callable) -> None:
    """Raises LiveModelRefused when a dispatcher job runs a hosted model command (a headless client) through the real
    subprocess.run; a test's stand-in for it passes."""
    words = list(argv)
    check(words[0] if words else "", sender, REAL_RUN)
