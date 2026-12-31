"""The token shapes and credential file names a state backup refuses to take."""

import fnmatch
import re
from typing import Optional

TOKENS = (
    ("a GitHub token", re.compile(rb"\b(?:gh[pousr]_[A-Za-z0-9]{30,}|github_pat_[A-Za-z0-9_]{40,})")),
    ("an API key (sk-)", re.compile(rb"\bsk-(?:ant-|proj-)?[A-Za-z0-9_-]{32,}")),
    ("an AWS access key id", re.compile(rb"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b")),
    ("a Slack token", re.compile(rb"\bxox[abprs]-[A-Za-z0-9-]{10,}")),
    ("a Google API key", re.compile(rb"\bAIza[0-9A-Za-z_-]{35}\b")),
    ("a private key block", re.compile(rb"-----BEGIN (?:[A-Z0-9]+ )*PRIVATE KEY-----")),
    ("a password in a URL", re.compile(rb"\bhttps?://[^/\s:@\"]+:[^/\s:@\"]+@")),
)
CREDENTIAL_NAMES = (
    ".env", ".env.*", "*.pem", "*.key", "*.p12", "*.pfx", "*.jks", "*.keystore", "*.kdbx", "id_rsa*", "id_dsa*",
    "id_ecdsa*", "id_ed25519*", ".netrc", "_netrc", ".npmrc", ".pypirc", ".git-credentials", "*credential*",
    "*secret*", "*password*", "*token*.json", "*token*.txt",
)


def name_reason(path: str) -> Optional[str]:
    """Why a file's name says it holds a credential, or None."""
    name = path.rsplit("/", 1)[-1].lower()
    hit = next((g for g in CREDENTIAL_NAMES if fnmatch.fnmatchcase(name, g)), None)
    return f"a credential file name ({hit})" if hit else None


def content_reason(data: bytes) -> Optional[str]:
    """Which token shape a file's bytes hold, or None."""
    for label, pattern in TOKENS:
        if pattern.search(data):
            return f"holds {label}"
    return None
