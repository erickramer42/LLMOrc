"""The headless client's adapter: its command lines, stream events, result fields and capabilities (ADR-0197); no model."""

import json
import subprocess
from pathlib import Path
from typing import Dict, FrozenSet, List, Optional, Sequence, Tuple, Union

BUDGET_CAP, TOOL_LIST, HOOKS, SETTINGS_FILE = "budget cap", "tool list", "hooks", "settings file"
NEEDS = (SETTINGS_FILE, HOOKS, TOOL_LIST, BUDGET_CAP)
USAGE = ("input_tokens", "output_tokens", "cache_creation_input_tokens")
CACHE_READ = "cache_read_input_tokens"
PRICED = {"input": "input_tokens", "output": "output_tokens", "cache_read": CACHE_READ,
          "cache_creation": "cache_creation_input_tokens"}
COST = "total_cost_usd"
CAPPED = "error_max_budget_usd"


class AdapterError(ValueError):
    """The client cannot do what the caller needs, so the call is not made."""


class PrintMode:
    """The one adapter today; another client or a company gateway is a class with these methods, named in ADAPTERS.
    The headless client in print mode: the prompt on stdin, a stream-json event log for a job and one JSON
    object for a read, a settings file that carries the hooks, an allowed and a disallowed tool list, and a spend cap."""

    name = "print-mode"
    capabilities: FrozenSet[str] = frozenset((BUDGET_CAP, TOOL_LIST, HOOKS, SETTINGS_FILE))

    def require(self, needs: Sequence[str], what: str) -> None:
        """AdapterError naming what the client lacks of `needs`, so `what` never runs without its settings or its hooks."""
        lacks = [n for n in needs if n not in self.capabilities]
        if lacks:
            raise AdapterError(f"the {self.name} client has no {', '.join(lacks)}, which {what} needs")

    def job_argv(self, client: str, model: str, effort: str, settings: Tuple[str, Path], mcp: Optional[Tuple[str, Path]],
                 allowed: Sequence[str], disallowed: Sequence[str], cost: float, tools: Sequence[str]) -> List[str]:
        """A job's command line: the stream-json events, the settings file and the MCP config each by its flag, only the
        `tools` loaded and only that MCP config's servers, the skill list off unless `tools` names Skill (ADR-0198), the tool
        lists, dontAsk when there is an allowed list (acceptEdits otherwise), and the spend cap when there is one."""
        self.require(NEEDS, "a dispatcher job")
        out = [client, "-p", "--model", model, "--effort", effort, "--output-format", "stream-json",
               "--verbose", "--permission-mode", "dontAsk" if allowed else "acceptEdits"]
        out += [settings[0], str(settings[1])]
        if mcp:
            out += [mcp[0], str(mcp[1])]
        out += ["--strict-mcp-config", "--tools", ",".join(tools)]
        if "Skill" not in tools:
            out.append("--disable-slash-commands")
        if allowed:
            out += ["--allowed-tools", *allowed]
        out += ["--disallowed-tools", *disallowed]
        return out + (["--max-budget-usd", f"{cost:g}"] if cost else [])

    @staticmethod
    def job_env() -> Dict[str, str]:
        """What a job's environment adds: auto-memory off, so the coordinator's memory index, which a worktree of the
        same repository would load, stays out of the job's first turn (ADR-0198)."""
        return {"CLAUDE_CODE_DISABLE_AUTO_MEMORY": "1"}

    def read_argv(self, client: str, model: str, allowed: Sequence[str], disallowed: Sequence[str], cost: float,
                  settings: Tuple[str, Path], effort: str = "") -> List[str]:
        """A read's command line: one JSON object out, only the allowed tools and the rest denied, the spend cap and the
        settings file whose hook confines the read; with `effort`, that reasoning effort after the permission mode."""
        self.require(NEEDS, "a pull request read")
        return [client, "-p", "--model", model, "--output-format", "json", "--permission-mode", "dontAsk",
                *(["--effort", effort] if effort else []),
                "--allowed-tools", *allowed, "--disallowed-tools", *disallowed, "--max-budget-usd", f"{cost:g}",
                settings[0], str(settings[1])]

    @staticmethod
    def run_read(cmd: List[str], prompt: str, cwd: Path, timeout_s: float) -> dict:
        """The client's JSON object for one read run in `cwd`, the prompt on stdin; raises on a timeout or output that is
        not JSON."""
        done = subprocess.run(cmd, input=prompt.encode("utf-8"), capture_output=True, cwd=str(cwd), timeout=timeout_s,
                              check=False)
        return json.loads(done.stdout.decode("utf-8", "replace"))

    @staticmethod
    def event(line: Union[str, bytes]) -> object:
        """One stream line's event, or None when the line is not JSON."""
        try:
            return json.loads(line)
        except ValueError:
            return None

    def events(self, log: Path) -> List[dict]:
        """The stream log's events in order, lines that are not a JSON object left out; none when the log cannot be read."""
        try:
            lines = log.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            return []
        return [e for e in (self.event(line) for line in lines) if isinstance(e, dict)]

    @staticmethod
    def blocks(event: object) -> List[dict]:
        """The content blocks of a stream event; none for an event whose message is a text or missing, as a system event's is."""
        message = event.get("message") if isinstance(event, dict) else None
        content = message.get("content") if isinstance(message, dict) else None
        return [b for b in content if isinstance(b, dict)] if isinstance(content, list) else []

    @staticmethod
    def is_result(event: object) -> bool:
        """Whether the event is the stream's result, the one that closes a run."""
        return isinstance(event, dict) and event.get("type") == "result"

    def results(self, log: Path) -> List[dict]:
        return [e for e in self.events(log) if self.is_result(e)]

    @staticmethod
    def cost(result: dict) -> float:
        """The run's spend in US dollars from its result, 0 when it gives none."""
        return float(result.get(COST) or 0.0)

    @staticmethod
    def usage(result: dict) -> Tuple[int, int]:
        """Tokens (input, output and cache creation) and cache reads, from the result's usage."""
        u = result.get("usage") or {}
        return sum(int(u.get(k) or 0) for k in USAGE), int(u.get(CACHE_READ) or 0)

    @staticmethod
    def ended_clean(result: dict) -> bool:
        """Whether the result is not an error."""
        return not result.get("is_error")

    @staticmethod
    def succeeded(result: dict) -> bool:
        """Whether a read's JSON object is a success, not an error or a stop."""
        return not result.get("is_error") and result.get("subtype") == "success"

    @staticmethod
    def capped(result: dict) -> bool:
        """Whether the result says the client stopped at its own spend cap."""
        return result.get("subtype") == CAPPED

    @staticmethod
    def text(result: dict) -> str:
        """The final message of the result."""
        return str(result.get("result") or "")


DEFAULT = PrintMode.name
ADAPTERS: Dict[str, PrintMode] = {DEFAULT: PrintMode()}


def of(cfg: object = None) -> PrintMode:
    """The adapter a project's dispatch config runs: the print-mode one for every project today, as no config key names
    another yet. A second adapter adds that key and is picked here; the command lines and the read results already
    pass their config, but the stream readers call this with none, so a config is threaded to them first."""
    return ADAPTERS[DEFAULT]
