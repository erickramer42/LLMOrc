"""UserPromptSubmit hook: a lane's start that names a model or effort the lane's own session runs differently is blocked and reported to the coordinator (ADR-0159)."""

import os
import sys
from pathlib import Path
from typing import Dict, List, Optional

_HERE = Path(__file__).resolve().parent
sys.path[:] = [p for p in sys.path if p and Path(p).resolve() != _HERE]
sys.path.insert(0, str(_HERE.parents[1]))

from plugin.hooks import common, lane_session, message_shape, prompt_alert  # noqa: E402
from tasks import pipe_inbox  # noqa: E402
from tasks.projects import CoordinationRule, ProjectError  # noqa: E402


def mismatch(prompt: str, rule: CoordinationRule, have_model: Optional[str], have_effort: Optional[str]) -> List[str]:
    if not common.start_name(prompt, rule):
        return []
    model, effort = message_shape.MODEL.search(prompt), message_shape.EFFORT.search(prompt)
    return [f"{kind} {message_shape.named(want)}, not {have}" for kind, want, have in
            (("model", model, have_model), ("effort", effort, have_effort))
            if want and have and message_shape.named(want) != have]


def decide(data: dict, rule: CoordinationRule) -> str:
    """The block text, or "" to let the prompt through."""
    transcript = common.text(data.get("transcript_path"))
    if not transcript:
        return ""
    have_model, have_effort = lane_session.settings_in(Path(transcript))
    wrong = mismatch(common.text(data.get("prompt")), rule, have_model, have_effort)
    if not wrong:
        return ""
    return ("blocked: this start names a different " + " and ".join(wrong) + " than this lane runs. Run /model and "
            "/effort here, then send the start again; the coordinator has been told.")


def main(argv=None, environ: Optional[Dict[str, str]] = None) -> int:
    ns = common.parse(argv)
    data = common.stdin_json()
    try:
        rule = common.load(ns)
    except ProjectError:
        return 0
    why = decide(data, rule)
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
