"""PreToolUse hook on shell and edit tools: refuses what the project's deny file lists, each refusal naming the fix."""

import json
import os
import re
import shlex
import subprocess
import sys
from pathlib import Path
from typing import List, NamedTuple, Optional, Tuple

_HERE = Path(__file__).resolve().parent
sys.path[:] = [p for p in sys.path if p and Path(p).resolve() != _HERE]
sys.path.insert(0, str(_HERE.parents[1]))

from plugin.hooks import common, prompt_alert  # noqa: E402
from tasks.projects import ProjectError  # noqa: E402

SHELL_TOOLS = ("Bash", "PowerShell")
EDIT_TOOLS = ("Edit", "Write", "NotebookEdit", "MultiEdit")
GROUPS = {"shell": SHELL_TOOLS, "edit": EDIT_TOOLS}
JOB_ENV = "LLMORCH_JOB_DENY_FILE"
FIELDS = {"id", "tools", "match", "unless", "cwd", "message", "ask", "unless_clean"}


class DenyFileError(ValueError):
    """A deny file that cannot be used; the message names the fix."""


class Rule(NamedTuple):
    id: str
    tools: Tuple[str, ...]
    match: "re.Pattern[str]"
    message: str
    unless: Optional["re.Pattern[str]"] = None
    cwd: Optional["re.Pattern[str]"] = None
    ask: bool = False
    unless_clean: bool = False


def _regex(value, where: str, key: str) -> "re.Pattern[str]":
    if not isinstance(value, str) or not value:
        raise DenyFileError(f"{where}: {key} takes a regular expression")
    try:
        return re.compile(value, re.M)
    except re.error as exc:
        raise DenyFileError(f"{where}: {key} is not a regular expression ({exc}); fix it") from None


def _rule(raw, index: int, seen: set) -> Rule:
    where = f"rule {index + 1}"
    if not isinstance(raw, dict) or set(raw) - FIELDS or not {"id", "tools", "match", "message"} <= set(raw):
        raise DenyFileError(f"{where}: takes id, tools, match and message, and optional unless, cwd and ask")
    name = raw["id"]
    if not isinstance(name, str) or not name.strip() or name in seen:
        raise DenyFileError(f"{where}: id takes a name no other rule has")
    seen.add(name)
    where = f"rule {name!r}"
    tools = raw["tools"]
    if not isinstance(tools, list) or not tools or any(t not in GROUPS for t in tools):
        raise DenyFileError(f"{where}: tools takes a list of \"shell\" (Bash, PowerShell) and \"edit\" "
                            "(Edit, Write, NotebookEdit, MultiEdit)")
    if not isinstance(raw["message"], str) or not raw["message"].strip():
        raise DenyFileError(f"{where}: message takes the fix, in one sentence, shown with the refusal")
    if any(not isinstance(raw.get(k, False), bool) for k in ("ask", "unless_clean")):
        raise DenyFileError(f"{where}: ask and unless_clean take true or false")
    if raw.get("unless_clean") and not raw.get("ask"):
        raise DenyFileError(f"{where}: unless_clean applies to an ask rule; set ask to true")
    optional = {k: _regex(raw[k], where, k) for k in ("unless", "cwd") if k in raw}
    return Rule(name, tuple(dict.fromkeys(t for g in tools for t in GROUPS[g])), _regex(raw["match"], where, "match"),
                raw["message"].strip(), ask=raw.get("ask", False), unless_clean=raw.get("unless_clean", False), **optional)


def load_rules(path: Path) -> List[Rule]:
    """The rules of a deny file; raises DenyFileError naming the fix."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise DenyFileError(f"{path} does not exist: copy plugin/hooks/deny.example.json there and edit it") from None
    except (OSError, ValueError) as exc:
        raise DenyFileError(f"cannot read {path}: {exc}; fix the JSON") from None
    raw = data.get("rules") if isinstance(data, dict) else None
    if not isinstance(raw, list):
        raise DenyFileError(f"{path} takes {{\"rules\": [...]}}; see plugin/hooks/deny.example.json")
    seen: set = set()
    try:
        return [_rule(r, i, seen) for i, r in enumerate(raw)]
    except DenyFileError as exc:
        raise DenyFileError(f"{path}: {exc}") from None


def job_rules() -> List[Rule]:
    """The extra rules of a dispatcher job: the deny file its runner names in LLMORCH_JOB_DENY_FILE, else none."""
    named = os.environ.get(JOB_ENV, "").strip()
    return load_rules(Path(named)) if named else []


def subject(tool: str, tool_input: dict) -> str:
    if tool in SHELL_TOOLS:
        return common.text(tool_input.get("command"))
    return common.text(tool_input.get("file_path") or tool_input.get("notebook_path")).replace("\\", "/")


SEGMENT = re.compile(r"[;&|\n]+")
VALUE_OPTIONS = {"-s", "--source", "--pathspec-from-file"}


def _restored_paths(segment: str) -> Optional[List[str]]:
    try:
        words = shlex.split(segment)
    except ValueError:
        return None
    if "git" not in words:
        return []
    words = words[words.index("git") + 1:]
    if not words or words[0] not in ("checkout", "restore"):
        return []
    rest = words[1:]
    if "--" in rest:
        return rest[rest.index("--") + 1:] or None
    if words[0] == "checkout":
        return None
    paths, skip = [], False
    for w in rest:
        if skip:
            skip = False
        elif w in VALUE_OPTIONS:
            skip = True
        elif not w.startswith("-"):
            paths.append(w)
    return paths or None


def paths_clean(command: str, cwd: str) -> bool:
    """Whether every path a git checkout or restore in the command names has no uncommitted change."""
    named: List[str] = []
    for segment in SEGMENT.split(command):
        if "git" not in segment:
            continue
        paths = _restored_paths(segment)
        if paths is None:
            return False
        named += paths
    if not named or not cwd:
        return False
    try:
        done = subprocess.run(["git", "-C", cwd, "status", "--porcelain", "--", *named], capture_output=True, text=True,
                              timeout=10)
    except (OSError, subprocess.SubprocessError):
        return False
    return done.returncode == 0 and not done.stdout.strip()


def hits(rules: List[Rule], data: dict) -> List[Rule]:
    tool = data.get("tool_name", "")
    text = subject(tool, common.tool_input(data))
    here = common.text(data.get("cwd")).replace("\\", "/")
    found = [r for r in rules if tool in r.tools and r.match.search(text) and not (r.unless and r.unless.search(text))
             and (r.cwd is None or r.cwd.search(here))]
    return [r for r in found if not (r.unless_clean and paths_clean(text, common.text(data.get("cwd"))))]


def answer(found: List[Rule], data: Optional[dict] = None, ns=None, environ=None) -> int:
    denied = [r.message for r in found if not r.ask]
    if denied:
        print("denied: " + "; ".join(denied), file=sys.stderr)
        return 2
    if found:
        if ns is not None:
            what = subject(data.get("tool_name", ""), common.tool_input(data))
            prompt_alert.notify(ns, data, "; ".join(r.message for r in found) + f" [{what}]", environ)
        print(json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "ask",
                                                 "permissionDecisionReason": "; ".join(r.message for r in found)}}))
    return 0


def _fixing(data: dict, files: List[Path]) -> bool:
    """Whether the call edits one of the config files, which a broken config must still let through."""
    path = subject(data.get("tool_name", ""), common.tool_input(data))
    return data.get("tool_name") in EDIT_TOOLS and any(path and Path(path).resolve() == f.resolve() for f in files)


def main(argv=None, environ=None) -> int:
    ns = common.parse(argv)
    data = common.stdin_json()
    if data.get("tool_name") not in SHELL_TOOLS + EDIT_TOOLS:
        return 0
    files = [common.projects_file(ns)]
    try:
        rule = common.load(ns)
        rules = []
        if rule.deny_file is not None:
            files.append(rule.deny_file)
            rules = load_rules(rule.deny_file)
        return answer(hits(rules + job_rules(), data), data, ns, environ)
    except (ProjectError, DenyFileError) as exc:
        if _fixing(data, files):
            return 0
        print(f"denied: the deny hook cannot read its rules, so nothing runs until they are fixed: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
