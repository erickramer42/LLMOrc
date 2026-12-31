"""A dispatcher job's hooks for one event in one process (`job_hook.py <args> pre|post`): the rules the client would start a process for each, run in turn on the same call, their refusals and notes merged; a rule that crashes refuses the call."""

import importlib
import io
import json
import sys
from pathlib import Path
from typing import Callable, List, NamedTuple, Optional, Tuple

_HERE = Path(__file__).resolve().parent
sys.path[:] = [p for p in sys.path if p and Path(p).resolve() != _HERE]
sys.path.insert(0, str(_HERE.parents[1]))

SHELLS = ("Bash", "PowerShell")
REFUSED = 2


class Part(NamedTuple):
    """One hook of an event: its module, the tools it reads (None for every tool), the arguments it takes besides the project's,
    and whether it only advises (a crash of it is an error line, as when it ran alone, and refuses nothing)."""
    module: str
    tools: Optional[Tuple[str, ...]]
    extra: Tuple[str, ...] = ()
    advises: bool = False


PRE = (Part("deny_commands", None), Part("root_clutter", ("Write",) + SHELLS), Part("where_hint", SHELLS, advises=True))
POST = (Part("context_warn", None, advises=True), Part("premise_loop", SHELLS, advises=True),
        Part("state_check", ("Edit", "Write"), ("--hook",), advises=True), Part("single_reads", None, advises=True))
EVENTS = {"pre": ("PreToolUse", PRE), "post": ("PostToolUse", POST)}


class Result(NamedTuple):
    code: int
    out: str
    err: str


def _call(part: Part, args: List[str], raw: str) -> Result:
    """The hook's exit code, stdout and stderr on the call; a crash is code -1 with its words in stderr."""
    held = sys.stdin, sys.stdout, sys.stderr, sys.argv
    out, err = io.StringIO(), io.StringIO()
    sys.stdin, sys.stdout, sys.stderr, sys.argv = io.StringIO(raw), out, err, [f"{part.module}.py", *args, *part.extra]
    try:
        module = importlib.import_module(f"plugin.hooks.{part.module}")
        code = module.run() if part.module == "deny_commands" else module.main([*args, *part.extra])
    except SystemExit as stop:
        code = stop.code if isinstance(stop.code, int) else (0 if stop.code is None else 1)
    except BaseException as exc:  # trap: a hook that crashes must refuse the call, never let it run unread
        return Result(-1, "", f"{type(exc).__name__}: {exc}")
    finally:
        sys.stdin, sys.stdout, sys.stderr, sys.argv = held
    return Result(code or 0, out.getvalue(), err.getvalue())


def _passes(raw: str, why: str) -> bool:
    """Whether a call may run though a rule crashed: a plain read or an edit of a module the hooks import, the two ways to fix it."""
    try:
        from plugin.hooks import deny_hook
        return deny_hook._passes_unimported(RuntimeError(why), raw)
    except Exception:  # trap: a hook module that does not import leaves the call refused
        return False


def _context(results: List[Result]) -> List[str]:
    """The additionalContext each hook's JSON note carries."""
    notes = []
    for result in results:
        for line in result.out.splitlines():
            try:
                found = json.loads(line)["hookSpecificOutput"]["additionalContext"]
            except (ValueError, KeyError, TypeError):
                continue
            notes.append(str(found))
    return notes


def merge(event: str, parts: List[Part], results: List[Result], raw: str, say: Callable[[str], None] = print) -> int:
    """The one answer for the hooks' results: refused (2) with every refusal's words when any refused (a refusal with no words
    says which hook gave it), 2 too when a rule crashed before a call (unless the call is a plain read), 1 with the error when
    only an advising hook or a hook after a call crashed, else 0 with the notes joined into one."""
    refused = [r.err.strip() or f"denied by the {p.module} hook" for p, r in zip(parts, results) if r.code == REFUSED]
    broke = [(p, f"the {p.module} hook failed ({r.err.strip() or 'exit ' + str(r.code)})") for p, r in zip(parts, results)
             if r.code == -1 or r.code not in (0, REFUSED)]
    hard = [f"denied: {why}, so nothing runs until it is fixed" for p, why in broke if event == "PreToolUse" and not p.advises]
    soft = [f"{p.module}: {why}" for p, why in broke if not (event == "PreToolUse" and not p.advises)]
    notes = _context(results)
    if hard and _passes(raw, "; ".join(hard)):
        soft, hard = soft + hard, []
    if refused or hard:
        print("\n".join(refused + hard + soft + notes), file=sys.stderr)
        return REFUSED
    if soft:
        print("\n".join(soft), file=sys.stderr)
        return 1
    if notes:
        say(json.dumps({"hookSpecificOutput": {"hookEventName": event, "additionalContext": "\n".join(notes)}}))
    return 0


def main(argv: Optional[List[str]] = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    kind = next((a for a in args if a in EVENTS), None)
    if kind is None:
        print("job_hook: name the event, pre or post", file=sys.stderr)
        return REFUSED
    args.remove(kind)
    event, parts = EVENTS[kind]
    try:
        raw = sys.stdin.read()
        tool = json.loads(raw).get("tool_name", "")
    except (OSError, ValueError, AttributeError):
        raw, tool = "", ""
    mine = [p for p in parts if p.tools is None or tool in p.tools or not tool]
    return merge(event, mine, [_call(p, args, raw) for p in mine], raw)


if __name__ == "__main__":
    sys.exit(main())
