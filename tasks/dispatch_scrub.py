"""The secrets taken out of a job's stream line before the stream log is written, and a leftover raised (ADR-0222)."""

import json
import re
from typing import Callable, Dict, Iterable, List, Optional

from agent_tools import state_scan

PLACEHOLDER = b"[scrubbed]"
MIN_LEN = 8
SECRET_NAME = re.compile(r"TOKEN|SECRET|PASSWORD|PASSWD|CREDENTIAL|API_?KEY|PRIVATE_?KEY|(?:^|_)(?:PAT|KEY)$", re.IGNORECASE)
MODEL_NAME = re.compile(r"(?:^|_)MODEL(?:_|$)", re.IGNORECASE)
# trap: a stream line holds a key's line breaks as the two characters \n, so the body runs to the end of the JSON string
KEY_BLOCK = re.compile(rb"-----BEGIN (?:[A-Z0-9]+ )*PRIVATE KEY-----[^\"]*")
LOOSE_GITHUB = re.compile(rb"\b(?:gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,})")
SHAPES = tuple(pattern for label, pattern in state_scan.TOKENS if "private key" not in label) + (KEY_BLOCK, LOOSE_GITHUB)


class SecretLeft(RuntimeError):
    """A line still held a secret after it was scrubbed; it was not written; dispatch_run.UNRUN ends the round blocked."""


def known_values(env: Dict[str, str], extra: Iterable[str] = ()) -> List[bytes]:
    """The values of the variables in `env` whose names say a secret (and the `extra` values), each as the client writes it
    and as JSON writes it into a stream line, longest first; a value under MIN_LEN characters is left out."""
    values = {v.strip() for k, v in env.items() if SECRET_NAME.search(k)} | {v.strip() for v in extra}
    out = set()
    for value in values:
        if len(value) >= MIN_LEN:
            out.add(value.encode("utf-8"))
            out.add(json.dumps(value, ensure_ascii=True)[1:-1].encode("utf-8"))
            out.add(json.dumps(value, ensure_ascii=False)[1:-1].encode("utf-8"))
    return sorted(out, key=lambda v: (-len(v), v))


def client_secrets(env: Dict[str, str]) -> List[str]:
    """The values of a job's dispatch.client_env variables that are secrets: every one, an address or an oddly named key
    included, but a variable whose name says it holds a model (a MODEL word: ANTHROPIC_MODEL, ANTHROPIC_DEFAULT_SONNET_MODEL)
    and SECRET_NAME does not also match. The stream names the model the job ran, and dispatch_job.wrong_model reads it there."""
    return [value for name, value in env.items() if SECRET_NAME.search(name) or not MODEL_NAME.search(name)]


class Scrubber:
    """Scrubs one stream line at a time, as bytes."""

    def __init__(self, known: Iterable[bytes] = (), later: Optional[Callable[[], List[str]]] = None):
        """`later` gives more secret values (a run_in job's), read once at the first line, when the client has started."""
        self.known, self.later = tuple(known), later

    def _scrub(self, line: bytes) -> bytes:
        for value in self.known:
            line = line.replace(value, PLACEHOLDER)
        for pattern in SHAPES:
            line = pattern.sub(PLACEHOLDER, line)
        return line

    def left(self, line: bytes) -> Optional[str]:
        """What a line still holds that it must not (a known value or a token shape), or None; never the secret itself."""
        if any(value in line for value in self.known):
            return "a value the job was given as a secret"
        reason = state_scan.content_reason(line)
        return reason[len("holds "):] if reason else None

    def clean(self, line: bytes, on_left: Callable[[], object] = lambda: None) -> bytes:
        """The line with its secrets replaced; when the scrubbed line still holds one, `on_left` runs (it ends the client) and SecretLeft is raised."""
        if self.later:
            self.known = tuple(sorted({*self.known, *known_values({}, self.later())}, key=lambda v: (-len(v), v)))
            self.later = None
        out = self._scrub(line)
        why = self.left(out)
        if why:
            on_left()
            raise SecretLeft(f"a secret was left in the client's stream after it was scrubbed ({why}): the line was not written "
                             "and the client was ended; the stream log so far is clean")
        return out


PLAIN = Scrubber()


def for_job(env: Dict[str, str], extra: Iterable[str] = (), later: Optional[Callable[[], List[str]]] = None) -> Scrubber:
    """The scrubber of a job whose client runs with `env`."""
    return Scrubber(known_values(env, extra), later)
