"""The headless client's adapter: its command lines, stream events, result fields and capabilities (ADR-0197); no model."""

import json
import re
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, FrozenSet, List, NamedTuple, Optional, Sequence, Tuple, Union

BUDGET_CAP, TOOL_LIST, HOOKS, SETTINGS_FILE = "budget cap", "tool list", "hooks", "settings file"
RATE_EVENTS = "rate limit events"
NEEDS = (SETTINGS_FILE, HOOKS, TOOL_LIST, BUDGET_CAP)
AUTH, USAGE_LIMIT, RATE, SERVER = "authentication", "usage", "rate", "server"
OUTAGES = (AUTH, USAGE_LIMIT, RATE, SERVER)
REJECTED = "rejected"
ERROR_FIELD = {"authentication_failed": AUTH, "billing_error": USAGE_LIMIT, "rate_limit": RATE, "server_error": SERVER}
STATUS_KIND = {401: AUTH, 403: AUTH, 402: USAGE_LIMIT, 429: RATE}
SHAPES = ((USAGE_LIMIT, re.compile(r"(?:\w+ ){0,2}usage limit reached|(?:[\w-]+ )?limit reached\s*[∙·•|]|"
                                   r"you(?:['’]ve| have) hit your (?:usage )?limit|credit balance is too low|"
                                   r"(?:you(?:['’]re| are) )?out of extra usage|api error:?\s*402\b|api error\b[^\n]*\bbilling_error\b",
                                   re.I)),
          (AUTH, re.compile(r"invalid api key|not logged in|oauth token (?:has expired|is invalid|revoked)|failed to authenticate|"
                            r"[^\n]{0,200}please run /login|api error:?\s*40[13]\b|"
                            r"api error\b[^\n]*\b(?:authentication_error|invalid x-api-key)", re.I)),
          (RATE, re.compile(r"api error:?\s*429\b|api error\b[^\n]*\b(?:rate_limit_error|rate limit|too many requests)", re.I)),
          (SERVER, re.compile(r"api error\b[^\n]*?(?:\b5\d\d\b|overloaded|api_error|internal server error|service unavailable|"
                              r"bad gateway|gateway time-?out|timed out|econnreset|econnrefused|connection (?:error|refused|reset)|"
                              r"fetch failed|socket hang up)", re.I)))
PERCENT_FROM = 1.5
WINDOW_KINDS = ("five_hour", "seven_day")
EPOCH_TAIL = re.compile(r"\|\s*(\d{9,13})\b")
TOOLS_OFF = ("Bash", "PowerShell", "Edit", "Write", "NotebookEdit", "WebFetch", "WebSearch", "Agent", "Task", "Read", "Glob", "Grep")
WORDS_SAID = 200
CLIENT_FOLDER = ".claude"
MANAGED_DIRS = {"win32": (Path("C:/Program Files/ClaudeCode"), Path("C:/ProgramData/ClaudeCode")),
                "darwin": (Path("/Library/Application Support/ClaudeCode"),), "linux": (Path("/etc") / f"{CLIENT_FOLDER[1:]}-code",)}


class Window(NamedTuple):
    """One usage window the client reported: its name, how much of it is used (0 to 1; None when not said), when it resets
    (None when not said), the client's status word, whether the client is already spending overage, and when the event was
    written (None when it does not say)."""
    kind: str
    used: Optional[float]
    resets_at: Optional[datetime]
    status: str
    overage: bool
    at: Optional[datetime] = None


class Outage(NamedTuple):
    """Why a run could not go on: authentication, usage, rate or server; the client's words; when it says it can again."""
    kind: str
    text: str
    resets_at: Optional[datetime]


class ToolCall(NamedTuple):
    """One tool call of a stream: the tool, its input, its result's text (None when the stream holds no result for it),
    whether the result is an error and whether the client interrupted it."""
    name: str
    input: dict
    text: Optional[str]
    error: bool
    interrupted: bool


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
    object for a read, a settings file that carries the hooks, an allowed and a disallowed tool list, and a spend cap.
    `address_env` are the variables that send its calls to another host (a gateway's address) and `provider_env` the
    switches that send them to a cloud provider's host, each by the address variable naming that host; the routes check
    reads both, from the environment and from the env block of each file settings_files gives (tasks/routes.py, ADR-0226)."""

    name = "print-mode"
    capabilities: FrozenSet[str] = frozenset((BUDGET_CAP, TOOL_LIST, HOOKS, SETTINGS_FILE, RATE_EVENTS))
    address_env: Tuple[str, ...] = ("ANTHROPIC_BASE_URL", "ANTHROPIC_BEDROCK_BASE_URL", "ANTHROPIC_VERTEX_BASE_URL",
                                    "ANTHROPIC_FOUNDRY_BASE_URL", "ANTHROPIC_BEDROCK_MANTLE_BASE_URL",
                                    "ANTHROPIC_AWS_BASE_URL", "ANTHROPIC_GOOGLE_CLOUD_BASE_URL")
    provider_env: Dict[str, str] = {"CLAUDE_CODE_USE_BEDROCK": "ANTHROPIC_BEDROCK_BASE_URL",
                                    "CLAUDE_CODE_USE_VERTEX": "ANTHROPIC_VERTEX_BASE_URL",
                                    "CLAUDE_CODE_USE_FOUNDRY": "ANTHROPIC_FOUNDRY_BASE_URL",
                                    "CLAUDE_CODE_USE_MANTLE": "ANTHROPIC_BEDROCK_MANTLE_BASE_URL",
                                    "CLAUDE_CODE_USE_ANTHROPIC_AWS": "ANTHROPIC_AWS_BASE_URL",
                                    "CLAUDE_CODE_USE_ANTHROPIC_GOOGLE_CLOUD": "ANTHROPIC_GOOGLE_CLOUD_BASE_URL"}

    config_dir_env = "CLAUDE_CONFIG_DIR"
    managed_dirs: Tuple[Path, ...] = MANAGED_DIRS.get(sys.platform, MANAGED_DIRS["linux"])

    @staticmethod
    def home() -> Path:
        return Path.home()

    def settings_files(self, config_dir: str, tree: Optional[Path], host: bool = True) -> List[Tuple[str, Path]]:
        """The settings files whose env block the client lays over the environment it starts with, as (which, path), lowest
        precedence first: the user's (`config_dir`, its config_dir_env, else CLIENT_FOLDER in the home folder), the project's and the local one of
        `tree`, the folder it runs in (none when no tree is known yet), then each managed folder's managed-settings.json and
        its managed-settings.d/*.json in name order. `host` False (the client runs in a clone under run_in) gives the
        tree's alone: the user's and the managed ones there are the image's or the distro's. A drop-in folder that cannot
        be listed is given as the folder itself, so reading it fails."""
        out: List[Tuple[str, Path]] = []
        if host:
            out.append(("the user settings file", (Path(config_dir) if config_dir.strip() else self.home() / CLIENT_FOLDER) / "settings.json"))
        if tree is not None:
            out += [("the project settings file", Path(tree) / CLIENT_FOLDER / "settings.json"),
                    ("the local settings file", Path(tree) / CLIENT_FOLDER / "settings.local.json")]
        for folder in (self.managed_dirs if host else ()):
            out.append(("the managed settings file", Path(folder) / "managed-settings.json"))
            drops = Path(folder) / "managed-settings.d"
            try:
                out += [("a managed settings file", p) for p in sorted(drops.iterdir()) if p.suffix.lower() == ".json"]
            except (FileNotFoundError, NotADirectoryError):
                pass
            except OSError:
                out.append(("the managed settings folder", drops))
        return out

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
        not JSON, except output whose words name an outage (a login or usage message the client prints as plain text), which
        is the error result it stands for."""
        done = subprocess.run(cmd, input=prompt.encode("utf-8"), capture_output=True, cwd=str(cwd), timeout=timeout_s,
                              check=False)
        text = done.stdout.decode("utf-8", "replace")
        try:
            return json.loads(text)
        except ValueError:
            if PrintMode.kind_of(text):
                return {"is_error": True, "subtype": "error", "result": " ".join(text.split())[:500]}
            raise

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
    def is_start(event: object) -> bool:
        """Whether the event is the client's init, the one a stream read from its start holds."""
        return isinstance(event, dict) and event.get("type") == "system" and event.get("subtype") == "init"

    def tool_calls(self, events: List[dict]) -> List[ToolCall]:
        """Each tool call of the events in the order the client made it, with its result's text, error flag and
        interrupt; a call whose result is not in the events has text None."""
        calls: Dict[str, int] = {}
        out: List[ToolCall] = []
        for event in events:
            extra = event.get("tool_use_result")
            for block in self.blocks(event):
                if block.get("type") == "tool_use":
                    calls[str(block.get("id"))] = len(out)
                    args = block.get("input")
                    out.append(ToolCall(str(block.get("name")), args if isinstance(args, dict) else {}, None, False, False))
                elif block.get("type") == "tool_result" and str(block.get("tool_use_id")) in calls:
                    at = calls[str(block.get("tool_use_id"))]
                    content = block.get("content")
                    text = content if isinstance(content, str) else "\n".join(
                        str(c.get("text") or "") for c in content or [] if isinstance(c, dict))
                    out[at] = out[at]._replace(text=text, error=bool(block.get("is_error")),
                                               interrupted=isinstance(extra, dict) and bool(extra.get("interrupted")))
        return out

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
    def models(result: dict) -> List[str]:
        """The models the result says ran (its modelUsage names); none when it lists none."""
        used = result.get("modelUsage")
        return sorted(str(name) for name in used) if isinstance(used, dict) else []

    @classmethod
    def ran(cls, result: dict, model: str) -> bool:
        """Whether the result lists the requested model: a name that is the request, alone or with a date suffix after it
        (a full model name), or, for a one-word request, that holds it between hyphens (an alias such as opus in m-opus-5-6);
        a `[...]` context suffix is left off the request and the names. A result that lists no model, or only others, did not
        run it (m-1 is not m-10-5, nor m-opus-5 m-opus-5-5); with no request there is nothing to check."""
        want = str(model or "").split("[")[0].strip().lower()
        if not want:
            return True
        for name in (n.split("[")[0].lower() for n in cls.models(result)):
            if name == want or (name.startswith(want) and re.fullmatch(r"-\d{8}", name[len(want):])):
                return True
            if "-" not in want and f"-{want}-" in f"-{name}-":
                return True
        return False

    @classmethod
    def not_ran(cls, result: dict, model: str) -> str:
        """Why the result is refused when it does not list the requested model, else an empty text."""
        if cls.ran(result, model):
            return ""
        return f"the client did not answer with {model}: " + (", ".join(cls.models(result)) or "its result lists no model")

    @staticmethod
    def capped(result: dict) -> bool:
        """Whether the result says the client stopped at its own spend cap."""
        return result.get("subtype") == CAPPED

    @staticmethod
    def text(result: dict) -> str:
        """The final message of the result."""
        return str(result.get("result") or "")

    @staticmethod
    def _when(value: object) -> Optional[datetime]:
        """A reset time from epoch seconds or milliseconds, or an ISO text; None when it is neither."""
        if isinstance(value, bool):
            return None
        if isinstance(value, (int, float)) and value > 0:
            return datetime.fromtimestamp(value / 1000 if value > 1e11 else value, tz=timezone.utc).astimezone()
        if isinstance(value, str):
            try:
                at = datetime.fromisoformat(value)
            except ValueError:
                return None
            return at if at.tzinfo else at.astimezone()
        return None

    @staticmethod
    def _share(value: object) -> Optional[float]:
        """A used share from a `utilization` value: a value over PERCENT_FROM is a clear percent, divided by 100; one over 1 up
        to it is a share past the window's end, read as the whole window; None when it is no number or is negative."""
        if not isinstance(value, (int, float)) or isinstance(value, bool) or value < 0:
            return None
        used = float(value)
        return (min(used / 100, 1.0) if used > PERCENT_FROM else 1.0) if used > 1 else used

    def rate_limit(self, event: object) -> List[Window]:
        """The usage windows a stream's rate limit event reports, none for any other event. The event's `unifiedWindows` gives
        one window for each of WINDOW_KINDS it holds, each with its own share, reset and status; its other entries and every
        other figure of the event (`usageScopes`, `fastWeeklyPace`) are no window. A top-level `rejected` status still counts for
        the window `rateLimitType` names, and the top level's share, reset and overage flag are that window's when its own entry
        leaves them out. An event with no `unifiedWindows` is read from the top level alone, as the one window `rateLimitType`
        names. Each window's `at` is the event's `written_at`."""
        info = event.get("rate_limit_info") if isinstance(event, dict) and event.get("type") == "rate_limit_event" else None
        if not isinstance(info, dict):
            return []
        named = str(info.get("rateLimitType") or "window")
        at = self._when(str(event.get("written_at") or "").replace("Z", "+00:00") or None)
        top = {"used": self._share(info.get("utilization")), "resets_at": self._when(info.get("resetsAt")),
               "status": str(info.get("status") or ""), "overage": info.get("isUsingOverage") is True}
        unified = info.get("unifiedWindows")
        if not isinstance(unified, dict):
            return [Window(named, top["used"], top["resets_at"], top["status"], top["overage"], at)]
        found: Dict[str, Window] = {}
        for kind in WINDOW_KINDS:
            entry = unified.get(kind)
            if not isinstance(entry, dict):
                continue
            mine = top if kind == named else {"used": None, "resets_at": None, "status": "", "overage": False}
            status = str(entry.get("status") or "") or mine["status"]
            if kind == named and top["status"] == REJECTED:
                status = REJECTED
            used = self._share(entry.get("utilization"))
            found[kind] = Window(kind, mine["used"] if used is None else used, self._when(entry.get("resetsAt")) or mine["resets_at"],
                                 status, mine["overage"], at)
        if top["status"] == REJECTED and named not in found:
            found[named] = Window(named, top["used"], top["resets_at"], REJECTED, top["overage"], at)
        return list(found.values())

    def windows(self, log: Path) -> List[Window]:
        """The stream log's rate limit events' windows in order."""
        return [w for e in self.events(log) for w in self.rate_limit(e)]

    @staticmethod
    def transcripts() -> Path:
        """The folder of the client's session transcripts, one JSON line per event, the sessions' and the jobs' alike."""
        return Path.home() / ".claude" / "projects"

    @staticmethod
    def kind_of(text: str) -> Optional[str]:
        """The outage a client's error message names (usage before authentication before rate before server), or None: the
        text must open in one of the client's own shapes (an `API Error:` line, its login or its limit message), so a job's
        own words naming a 500, a quota or a timeout are none."""
        start = (text or "").lstrip()
        return next((kind for kind, shape in SHAPES if shape.match(start)), None)

    def _error_kind(self, event: dict) -> Optional[str]:
        """The outage one stream event reports: an assistant message's error field or a retry notice's error or status."""
        if event.get("type") == "assistant":
            return ERROR_FIELD.get(str(event.get("error")))
        if event.get("type") == "system" and event.get("subtype") == "api_retry":
            status = event.get("error_status")
            return (ERROR_FIELD.get(str(event.get("error"))) or STATUS_KIND.get(status)
                    or (SERVER if isinstance(status, int) and status >= 500 else None))
        return None

    def _reset_in(self, text: str) -> Optional[datetime]:
        found = EPOCH_TAIL.search(text or "")
        return self._when(int(found.group(1))) if found else None

    def result_outage(self, result: dict) -> Optional[Outage]:
        """The outage an error result (a stream's or a read's JSON object) says, from its words; None for a result that is no
        error or whose words name none."""
        if not result.get("is_error"):
            return None
        text = self.text(result)
        kind = self.kind_of(text)
        return Outage(kind, " ".join(text.split())[:WORDS_SAID], self._reset_in(text)) if kind else None

    def outage(self, log: Path) -> Optional[Outage]:
        """Why the stream's run could not go on, or None when it ended in a result that is no error, or in an error that is
        none of the four. An error result is read by its words, then by the last error the stream reported before it; a
        stream with no result is read by that last error alone. An assistant message with no error after that error ends
        it (the client recovered), so a later end is read on its own. A rejected window gives the reset time, and the same
        recovery drops it, so a later server or authentication error does not wait for a window that let the client go on."""
        last: Optional[Outage] = None
        reset: Optional[datetime] = None
        ended: Optional[dict] = None
        for event in self.events(log):
            if isinstance(event, dict) and event.get("type") == "rate_limit_event":
                for window in self.rate_limit(event):
                    reset = window.resets_at if window.status == REJECTED and window.resets_at else reset
                continue
            kind = self._error_kind(event)
            if kind:
                said = " ".join(str(event.get("error") or event.get("message") or kind).split())[:WORDS_SAID]
                last = Outage(kind, said, None)
            elif event.get("type") == "assistant" and not event.get("error"):
                last, reset = None, None
            if self.is_result(event):
                ended = event
        if ended is not None:
            if not ended.get("is_error"):
                return None
            found = self.result_outage(ended)
            found = found or (Outage(last.kind, self.text(ended)[:WORDS_SAID] or last.text, None) if last else None)
        else:
            found = last
        if found is None:
            return None
        return found._replace(kind=USAGE_LIMIT if reset and found.kind in (RATE, USAGE_LIMIT) else found.kind,
                              resets_at=found.resets_at or reset)

    def check_argv(self, client: str, model: str, cost: float) -> List[str]:
        """A cheap check's command line: one JSON object out, every tool denied, a small spend cap, no settings file."""
        self.require((BUDGET_CAP, TOOL_LIST), "a client check")
        return [client, "-p", "--model", model, "--output-format", "json", "--permission-mode", "dontAsk",
                "--disallowed-tools", *TOOLS_OFF, "--max-budget-usd", f"{cost:g}"]


DEFAULT = PrintMode.name
ADAPTERS: Dict[str, PrintMode] = {DEFAULT: PrintMode()}


def of(cfg: object = None) -> PrintMode:
    """The adapter a project's dispatch config runs: the one `dispatch.adapter` names (checked when the config is parsed),
    the print-mode one when the config names none. Every caller passes its config, so a second adapter is picked here."""
    name = getattr(cfg, "adapter", DEFAULT)
    if name not in ADAPTERS:
        raise ValueError(f"no client adapter named {name!r}: one of {', '.join(ADAPTERS)}")
    return ADAPTERS[name]
