"""UserPromptSubmit and PreToolUse hook: a lane's start that names a model or effort the lane's own session runs differently is blocked and reported to the coordinator (ADR-0159)."""

import os
import re
import sys
import tempfile
from pathlib import Path
from typing import Dict, List, Optional, Tuple

_HERE = Path(__file__).resolve().parent
sys.path[:] = [p for p in sys.path if p and Path(p).resolve() != _HERE]
sys.path.insert(0, str(_HERE.parents[1]))

from plugin.hooks import common, lane_session, message_shape, prompt_alert  # noqa: E402
from tasks import pipe_inbox  # noqa: E402
from tasks.projects import CoordinationRule, ProjectError  # noqa: E402

OPENING = 600
OK = "ok"


def is_start(text: str, rule: CoordinationRule) -> bool:
    found = re.search(rf"\bYou are ({re.escape(rule.lane_prefix)}-?\d+)\b", text[:OPENING])
    return bool(found) and found.group(1).replace("-", "") != rule.coordinator


def mismatch(prompt: str, rule: CoordinationRule, have_model: Optional[str], have_effort: Optional[str]) -> List[str]:
    if not is_start(prompt, rule):
        return []
    model, effort = message_shape.MODEL.search(prompt), message_shape.EFFORT.search(prompt)
    return [f"{kind} {message_shape.named(want)}, not {have}" for kind, want, have in
            (("model", model, have_model), ("effort", effort, have_effort))
            if want and have and message_shape.named(want) != have]


def blocked(wrong: List[str]) -> str:
    return ("blocked: this start names a different " + " and ".join(wrong) + " than this lane runs. Run /model and "
            "/effort here, then send the start again; the coordinator has been told.")


def row_text(row: dict) -> str:
    content = (row.get("message") or {}).get("content")
    if isinstance(content, list):
        content = " ".join(str(b.get("text") or "") for b in content if isinstance(b, dict) and b.get("type") == "text")
    return content if isinstance(content, str) else ""


def first_turn(path: Path) -> Tuple[str, Optional[str]]:
    """(the first prompt's text, the model family of the first assistant row naming one); reading stops at that row."""
    prompt = ""
    for _, row in lane_session.rows(path):
        if row.get("type") == "user" and not prompt:
            text = row_text(row)
            if text.strip() and not text.lstrip().startswith("<") and not row.get("isMeta"):
                prompt = text
        elif row.get("type") == "assistant" and isinstance(row.get("message"), dict):
            found = lane_session.family(str(row["message"].get("model") or ""))
            if found:
                return prompt, found
    return prompt, None


def marker(data: dict) -> Path:
    raw = common.text(data.get("session_id")) or Path(common.text(data.get("transcript_path"))).stem
    return Path(tempfile.gettempdir()) / f"model_gate-{re.sub(r'[^A-Za-z0-9_-]', '', raw)}"


def decide(data: dict, rule: CoordinationRule) -> Tuple[str, bool]:
    """(the block text or "", whether the session's model was known to judge by); a tool call is judged on the first prompt and the first assistant row."""
    transcript = common.text(data.get("transcript_path"))
    if not transcript:
        return "", False
    if "tool_name" in data:
        prompt, have_model = first_turn(Path(transcript))
        have_effort = None
    else:
        have_model, have_effort = lane_session.settings_in(Path(transcript))
        prompt = common.text(data.get("prompt"))
    wrong = mismatch(prompt, rule, have_model, have_effort)
    return (blocked(wrong) if wrong else ""), have_model is not None


def rejudge(data: dict, ns) -> bool:
    """Whether the first prompt's model still differs from the session's latest model (a /model after the block clears it)."""
    try:
        rule = common.load(ns)
    except ProjectError:
        return False
    path = Path(common.text(data.get("transcript_path")))
    prompt, _ = first_turn(path)
    return bool(mismatch(prompt, rule, lane_session.settings_in(path)[0], None))


def main(argv=None, environ: Optional[Dict[str, str]] = None) -> int:
    ns = common.parse(argv)
    data = common.stdin_json()
    tool_call = "tool_name" in data
    done = marker(data) if tool_call and common.text(data.get("transcript_path")) else None
    if done and done.exists():
        try:
            said = done.read_text(encoding="utf-8")
        except OSError:
            return 0
        if said == OK:
            return 0
        if not rejudge(data, ns):
            try:
                done.write_text(OK, encoding="utf-8")
            except OSError:
                pass
            return 0
        print(said, file=sys.stderr)
        return 2
    try:
        rule = common.load(ns)
    except ProjectError:
        return 0
    why, judged = decide(data, rule)
    if done and judged:
        try:
            done.write_text(why or OK, encoding="utf-8")
        except OSError:
            return 0
    if not why:
        return 0
    env = dict(os.environ if environ is None else environ)
    cwd = common.text(data.get("cwd")) or os.getcwd()
    who = prompt_alert.lane_of(rule, env, cwd, common.text(data.get("transcript_path")))
    try:
        where = pipe_inbox.inbox_path(common.projects_file(ns), ns.project)
    except (ProjectError, OSError):
        where = None
    if where is not None:
        failed = pipe_inbox.send_texts(where, [f"{who}: {why}"])
        if failed:
            print(f"model_gate: not sent: {failed}", file=sys.stderr)
    print(why, file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())
