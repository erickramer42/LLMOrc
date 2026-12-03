"""Pre-shared bearer tokens for the HTTP transport (ADR-0004).

The token file holds each token's id, scopes and SHA-256, never the token:
a token is 32 random bytes, so its unsalted hash cannot be reversed by
guessing. The file is reread when it changes, so a revoked token stops
working without a restart. Stdio has no tokens.
"""

import hashlib
import hmac
import json
import os
import secrets
from datetime import datetime, timezone
from pathlib import Path
from typing import List, Optional

from mcp.server.auth.provider import AccessToken

READ, REVIEW, ADMIN = "read", "review", "admin"
SCOPES = (READ, REVIEW, ADMIN)
IMPLIED = {ADMIN: {READ, REVIEW, ADMIN}, REVIEW: {READ, REVIEW}, READ: {READ}}
LOCAL_TENANT, DEFAULT_TENANT = "local", "default"
ID_CHARS = set("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789._-")


def token_hash(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def _check_name(kind: str, name: str) -> None:
    if not name or len(name) > 64 or set(name) - ID_CHARS:
        raise ValueError(f"a {kind} is 1-64 of letters, digits, '.', '_' and '-'")


def tenant_of(entry: dict) -> str:
    """A token's tenant; a token minted before tenancy belongs to the default one."""
    return str(entry.get("tenant") or DEFAULT_TENANT)


def effective_scopes(scopes) -> List[str]:
    out = set()
    for s in scopes:
        out |= IMPLIED.get(s, set())
    return sorted(out)


class TokenStore:
    """The token file: {"tokens": [{"id", "sha256", "scopes", "tenant", "created_utc"}],
    "tenants": {name: {"max_active": n, "reviews_per_hour": n}}}."""

    def __init__(self, path: Path):
        self.path = Path(path)
        self._stamp = None
        self._entries: list = []
        self._tenants: dict = {}

    def entries(self) -> list:
        try:
            st = self.path.stat()
        except FileNotFoundError:
            self._stamp, self._entries, self._tenants = None, [], {}
            return []
        stamp = (st.st_mtime_ns, st.st_size)
        if stamp != self._stamp:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            self._entries = [e for e in data.get("tokens", [])
                             if isinstance(e, dict) and e.get("id") and e.get("sha256")]
            tenants = data.get("tenants")
            self._tenants = tenants if isinstance(tenants, dict) else {}
            self._stamp = stamp
        return list(self._entries)

    def quota(self, tenant: str) -> dict:
        """The tenant's limits from the file's "tenants" table; {} for none."""
        self.entries()
        limits = self._tenants.get(tenant)
        return dict(limits) if isinstance(limits, dict) else {}

    def verify(self, token: str) -> Optional[dict]:
        """The entry whose hash matches token, compared in constant time."""
        if not token:
            return None
        digest = token_hash(token)
        found = None
        for entry in self.entries():
            if hmac.compare_digest(digest, str(entry["sha256"])):
                found = entry
        return found

    def _write(self, entries: list) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        data = {"tokens": entries, **({"tenants": self._tenants} if self._tenants else {})}
        tmp.write_text(json.dumps(data, indent=2), encoding="utf-8")
        if os.name == "posix":
            os.chmod(tmp, 0o600)
        os.replace(tmp, self.path)

    def add(self, token_id: str, scopes: List[str], tenant: str = DEFAULT_TENANT) -> str:
        """Mint a token for token_id in tenant and store its hash; returns the
        token, which is never stored."""
        _check_name("token id", token_id)
        _check_name("tenant", tenant)
        bad = [s for s in scopes if s not in SCOPES]
        if bad or not scopes:
            raise ValueError(f"scopes must be among {', '.join(SCOPES)}")
        entries = self.entries()
        if any(e["id"] == token_id for e in entries):
            raise ValueError(f"a token named {token_id!r} exists; revoke it first")
        token = secrets.token_urlsafe(32)
        entries.append({"id": token_id, "sha256": token_hash(token),
                        "scopes": sorted(set(scopes)), "tenant": tenant,
                        "created_utc": datetime.now(timezone.utc).isoformat()})
        self._write(entries)
        return token

    def revoke(self, token_id: str) -> bool:
        entries = self.entries()
        kept = [e for e in entries if e["id"] != token_id]
        if len(kept) == len(entries):
            return False
        self._write(kept)
        return True


class StaticTokenVerifier:
    """The SDK's TokenVerifier over a TokenStore. The access token carries
    the hash, not the token, so the token itself stays out of server state,
    and the tenant as a claim, as an identity provider's token would."""

    def __init__(self, store: TokenStore):
        self.store = store

    async def verify_token(self, token: str) -> Optional[AccessToken]:
        entry = self.store.verify(token)
        if entry is None:
            return None
        return AccessToken(token="sha256:" + entry["sha256"][:12], client_id=entry["id"],
                           scopes=effective_scopes(entry.get("scopes", [])),
                           claims={"tenant": tenant_of(entry)})
