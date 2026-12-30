"""PreToolUse hook on a background shell command and on Monitor: a command that only loops on sleep, a waiter that wakes a paid turn each time it ends or prints, is refused with the callback to use instead."""

import re
import sys
from pathlib import Path
from typing import Optional

_HERE = Path(__file__).resolve().parent
sys.path[:] = [p for p in sys.path if p and Path(p).resolve() != _HERE]
sys.path.insert(0, str(_HERE.parents[1]))

from plugin.hooks import common  # noqa: E402

SHELLS = ("Bash", "PowerShell")
SLEEP = re.compile(r"(?<![\w/\\-])(?:sleep|start-sleep|timeout(?:\.exe)?\s+/t|ping\s+-n\s+\d+\s+(?:127\.0\.0\.1|localhost))(?![\w.-])"
                   r"|\btime\.sleep\b|\basyncio\.sleep\b", re.IGNORECASE)
LOOP = re.compile(r"(?<![\w./\\-])(?:while|until|for|foreach|loop)(?![\w.-])", re.IGNORECASE)
PLAIN = re.compile(r"^\s*(?:echo|printf|write-output|write-host|true|:|exit\s+\d+)\b", re.IGNORECASE)
SEPARATORS = re.compile(r"&&|\|\||[;&|\n]")
FIX = ("denied: a background command or Monitor poll that only loops on sleep wakes a paid turn each time it prints or ends. "
       "Wait with plain code instead: `python <llmorch>/scripts/run_tasks.py ci-wait --project <p> --branch <b> --sha <sha> --block` "
       "for CI, the dispatcher's report (it tells report_to when a job ends), or the run queue for a long local run "
       "(`python -m tasks run-queue pass --project <p>`, a run item with `roadmap add --run`), which starts the run detached and "
       "sends one line when it ends; then end the turn")


def only_sleeps(command: str) -> bool:
    """Whether the command waits and does nothing else: a loop with a sleep in it, or a sleep followed by nothing but an echo."""
    if not SLEEP.search(command):
        return False
    if LOOP.search(command):
        return True
    work = [s for s in SEPARATORS.split(command) if s.strip() and not SLEEP.search(s) and not PLAIN.match(s)]
    return not work


def refusal(tool: str, tool_input: dict) -> Optional[str]:
    """The refusal text for a Monitor call or a background shell call whose command only loops on sleep, else None."""
    command = common.text(tool_input.get("command"))
    background = tool == "Monitor" or (tool in SHELLS and tool_input.get("run_in_background") is True)
    return FIX if background and only_sleeps(command) else None


def main(argv=None) -> int:
    common.parse(argv)
    data = common.stdin_json()
    why = refusal(common.text(data.get("tool_name")), common.tool_input(data))
    if why is None:
        return 0
    print(why, file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())
