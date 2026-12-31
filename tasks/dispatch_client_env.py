"""`dispatch.client_env`: an env file outside the repository whose variables (a gateway's address and key, say) a job's client runs with, natively and under run_in; the values are read at each job's start and never reach an argv, a log or a record."""

import re
from pathlib import Path, PureWindowsPath
from typing import Dict, Iterable, Optional

from tasks import github_host

NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*\Z")
LINE = re.compile(r"(?:export\s+)?([^=\s]+)\s*=\s*(.*)\Z")
PROBLEM = ("dispatch.client_env takes the absolute path of an env file outside the project's repository: one NAME=value line per "
           "variable, blank lines and # comments allowed")


def parse(value, repo: Path) -> Optional[Path]:
    """The env file's path checked; None when absent. A ValueError names the shape."""
    if value is None:
        return None
    if not (isinstance(value, str) and value.strip() and (Path(value).is_absolute() or PureWindowsPath(value).is_absolute())):
        raise ValueError(PROBLEM)
    path = Path(value)
    root = Path(repo).resolve()
    here = path.resolve()
    if here == root or root in here.parents:
        raise ValueError(f"dispatch.client_env {value} is inside the repository {repo}: keep the file outside it, so no commit can hold its values")
    return path


def _value(text: str) -> str:
    text = text.strip()
    if len(text) >= 2 and text[0] == text[-1] and text[0] in "\"'":
        return text[1:-1]
    return text


def read(path: Path, reserved: Iterable[str] = ()) -> Dict[str, str]:
    """The file's variables; a ValueError names the file and the line number of a line that is no NAME=value (never the line),
    an unreadable file, or a name in `reserved` (compared in upper case)."""
    try:
        lines = Path(path).read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeDecodeError) as exc:
        raise ValueError(f"dispatch.client_env: the file {path} cannot be read ({type(exc).__name__})") from None
    keep = {x.upper() for x in reserved}
    out: Dict[str, str] = {}
    for number, line in enumerate(lines, 1):
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        found = LINE.match(line.strip())
        if not (found and NAME.match(found.group(1))):
            raise ValueError(f"dispatch.client_env: line {number} of {path} is not NAME=value")
        if github_host.is_review_token(found.group(1)):
            raise ValueError(f"dispatch.client_env: line {number} of {path} sets {found.group(1)}, a review account's token, which no job gets")
        if found.group(1).upper() in keep:
            raise ValueError(f"dispatch.client_env: line {number} of {path} sets {found.group(1)}, which the runner keeps for itself")
        out[found.group(1)] = _value(found.group(2))
    return out
