"""Plans each client's MCP config file: a JSON mcpServers merge or one TOML table; never overwrites an entry."""

import json
import re
import tomllib
from pathlib import Path
from typing import Optional, Tuple

TABLE = "mcp_servers"
KEY = "llmorch"
BARE_KEY = re.compile(r"[A-Za-z0-9_-]+")


class ConfigError(ValueError):
    """A client's config file the install cannot extend; the message says why."""


def entry_for(client: dict, entry: dict) -> dict:
    out = dict(entry)
    if not client.get("type", True):
        out.pop("type", None)
    return out


def _load(path: Path, client: dict) -> dict:
    try:
        text = path.read_bytes().decode("utf-8")
        data = tomllib.loads(text) if client["format"] == "toml" else json.loads(text)
    except (OSError, ValueError) as exc:
        raise ConfigError(f"cannot read {path}: {exc}; fix or move it, then install again") from None
    if not isinstance(data, dict):
        raise ConfigError(f"{path} is not an object")
    return data


def _servers(path: Path, data: dict, client: dict) -> dict:
    key = TABLE if client["format"] == "toml" else "mcpServers"
    servers = data.get(key)
    if servers is None:
        return {}
    if not isinstance(servers, dict):
        raise ConfigError(f"{path} has a {key} that is not an object")
    return servers


def read_entry(client: dict, path: Path) -> Optional[dict]:
    """The file's llmorch entry, or None when the file or the entry is absent."""
    if not path.exists():
        return None
    entry = _servers(path, _load(path, client), client).get(KEY)
    return entry if isinstance(entry, dict) else None


def plan(client: dict, path: Path, entry: dict) -> Tuple[Optional[str], str]:
    """The file's new text (None: leave it) and what happens to the entry: created, updated or unchanged."""
    if client["format"] == "toml":
        return _toml_plan(client, path, entry)
    if not path.exists():
        return _json_text({"mcpServers": {KEY: entry}}), "created"
    data = _load(path, client)
    servers = _servers(path, data, client)
    if KEY in servers:
        return None, "unchanged" if servers[KEY] == entry else "kept"
    data["mcpServers"] = {**servers, KEY: entry}
    return _json_text(data), "updated"


def _json_text(data: dict) -> str:
    return json.dumps(data, indent=2, ensure_ascii=False) + "\n"


def _quote(text: str) -> str:
    return json.dumps(text, ensure_ascii=False)


def _value(value) -> str:
    if isinstance(value, list):
        return "[" + ", ".join(_value(v) for v in value) + "]"
    return _quote(value)


def toml_block(entry: dict) -> str:
    """Our own table in TOML: strings, string lists and one level of string maps."""
    head = f"[{TABLE}.{KEY}]"
    lines = [head] + [f"{k} = {_value(v)}" for k, v in entry.items() if not isinstance(v, dict)]
    for name, sub in ((k, v) for k, v in entry.items() if isinstance(v, dict)):
        lines += ["", f"[{TABLE}.{KEY}.{name}]"]
        lines += [f"{k if BARE_KEY.fullmatch(k) else _quote(k)} = {_quote(v)}" for k, v in sub.items()]
    return "\n".join(lines) + "\n"


def _toml_plan(client: dict, path: Path, entry: dict) -> Tuple[Optional[str], str]:
    block = toml_block(entry)
    if not path.exists():
        return block, "created"
    text = path.read_bytes().decode("utf-8", errors="replace")
    servers = _servers(path, _load(path, client), client)
    if KEY in servers:
        if servers[KEY] == entry:
            return None, "unchanged"
        raise ConfigError(f"{path} has a [{TABLE}.{KEY}] table that differs from the install's; "
                          "edit or remove it, then install again")
    new = text.rstrip("\r\n") + "\n\n" + block if text.strip() else block
    try:
        added = tomllib.loads(new).get(TABLE, {}).get(KEY)
    except ValueError:
        added = None
    if added != entry:
        raise ConfigError(f"cannot add [{TABLE}.{KEY}] to {path}; add it by hand or remove what conflicts")
    return new, "updated"
