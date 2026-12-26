"""PreToolUse hook on SendMessage and Agent: a start and a brief open with the silent-terminal rule and name a model the lane runs, and a report to the coordinator stays short (ADR-0159)."""

import json
import re
import sys
from pathlib import Path
from typing import List, Optional

_HERE = Path(__file__).resolve().parent
sys.path[:] = [p for p in sys.path if p and Path(p).resolve() != _HERE]
sys.path.insert(0, str(_HERE.parents[1]))

from plugin.hooks import common, lane_session, self_serve  # noqa: E402
from tasks import profile_pin  # noqa: E402
from tasks.projects import CoordinationRule, ProjectError  # noqa: E402

SILENT = re.compile(r"silent[- ]terminal", re.I)
OPENING = 800
FAMILY = "|".join(lane_session.FAMILIES)
LEVEL = "|".join(lane_session.EFFORTS)
LEVEL_PHRASE = rf"(?:(?:{LEVEL})\s+effort|effort\W{{0,3}}(?:{LEVEL}))"
MODEL = re.compile(rf"\bmodel\b\W{{0,3}}({FAMILY})\b|\b({FAMILY})\b\W{{1,3}}{LEVEL_PHRASE}\b|\b{LEVEL_PHRASE}\W{{1,3}}({FAMILY})\b", re.I)
EFFORT = re.compile(rf"\beffort\b\W{{0,3}}({LEVEL})\b|\b({LEVEL})\s+effort\b", re.I)
NAMED = "`Model: <fable|opus|sonnet|haiku>, effort: <low|medium|high|xhigh|max>` (or `Sonnet, high effort`)"
LINE_CHARS = 300
REPORT_FIELDS = "branch@sha, done or blocked, verify counts, at most one question, the next step. Cut it and send it again."


def report_lines(message: str) -> int:
    return sum(1 for line in message.splitlines() if line.strip())


def report_chars(message: str) -> int:
    return sum(len(line.strip()) for line in message.splitlines())


def named(found: "re.Match[str]") -> str:
    return next(g for g in found.groups() if g).lower()


def opens_silent(text: str) -> bool:
    return bool(SILENT.search(text[:OPENING]))


def lane_check(name: str, message: str, rule: CoordinationRule, folders: List[str]) -> Optional[str]:
    if rule.start_silent and not opens_silent(message):
        return (f"denied: the start for {name} does not open with the silent-terminal rule. Put the rule first "
                "(\"Silent terminal: write to the terminal only what the owner must act on ...\"), then the task.")
    model, effort = MODEL.search(message), EFFORT.search(message)
    if rule.start_model and not (model and effort):
        return f"denied: the start for {name} does not name the model and effort its task calls for: add {NAMED}."
    if not folders or not (model or effort):
        return None
    have_model, have_effort = lane_session.current(folders, name)
    wrong = [f"{kind} {named(want)}, not {have}" for kind, want, have in
             (("model", model, have_model), ("effort", effort, have_effort)) if want and have and named(want) != have]
    if wrong:
        return (f"denied: {name} runs a different {' and '.join(wrong)}. Ask the owner to run /model and /effort in "
                f"{name} right after its clear (a switch mid-task costs the cache), then send the start again.")
    return None


def decide(data: dict, rule: CoordinationRule, folders: List[str], project: str = "") -> Optional[str]:
    """None to let the call go, else the refusal."""
    given = common.tool_input(data)
    if data.get("tool_name") in ("Agent", "Task"):
        if rule.start_silent and given.get("subagent_type") != "fork" and not opens_silent(common.text(given.get("prompt"))):
            return ("denied: a helper's brief opens with the silent-terminal rule: put \"Silent terminal: write to the "
                    "terminal only what the owner must act on ...\" first, then the task.")
        return None
    message = common.text(given.get("message"))
    name = common.start_name(message, rule)
    if name and name != rule.coordinator:
        return lane_check(name, message, rule, folders)
    to_coordinator = common.text(given.get("to")).replace("-", "") == rule.coordinator
    if to_coordinator and report_lines(message) > rule.report_lines:
        return (f"denied: a message to {rule.coordinator} has at most {rule.report_lines} lines ({report_lines(message)} here; "
                f"a blank line does not count): {REPORT_FIELDS}")
    if to_coordinator and report_chars(message) > rule.report_lines * LINE_CHARS:
        return (f"denied: a message to {rule.coordinator} has at most {rule.report_lines * LINE_CHARS} characters "
                f"({report_chars(message)} here; {LINE_CHARS} for each of its {rule.report_lines} lines): {REPORT_FIELDS}")
    if rule.ask_first_to and common.text(given.get("to")).replace("-", "") == rule.ask_first_to.replace("-", ""):
        return self_serve.refusal(message, rule.ask_first_to, project)
    return None


def transcript_folders(ns) -> List[str]:
    try:
        entry = json.loads(profile_pin.read_path(common.projects_file(ns)).read_text(encoding="utf-8"))["projects"][ns.project]
        found = entry["task_tokens"]["transcripts"]
    except (OSError, ValueError, KeyError, TypeError):
        return []
    return [f for f in found if isinstance(f, str)] if isinstance(found, list) else []


def main(argv=None) -> int:
    ns = common.parse(argv)
    data = common.stdin_json()
    try:
        rule = common.load(ns)
    except common.NoCoordinationBlock:
        return 0
    except ProjectError as exc:
        print(f"denied: the start and report checks cannot run, the project config does not load: {exc}", file=sys.stderr)
        return 2
    why = decide(data, rule, transcript_folders(ns), ns.project)
    if why:
        print(why, file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
