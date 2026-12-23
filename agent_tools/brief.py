"""A lane's start footer from the project's lanes.json template and a task file or a pull request; no model."""

import re
from pathlib import Path

from agent_tools import brief_pr, lane_config
from agent_tools.lane_config import PLACEHOLDER

REPO_ROOT = Path(__file__).resolve().parent.parent


def render(template: list[str], values: dict) -> str:
    """The template's lines with each placeholder replaced once, so text inside a value stays text."""
    return "\n".join(PLACEHOLDER.sub(lambda m: values[m.group(1)], line) for line in template)


def task_text(path: str) -> str:
    try:
        text = Path(path).read_text(encoding="utf-8").strip()
    except OSError:
        raise lane_config.LaneConfigError(f"no such task file: {path}: write the task there") from None
    if not text:
        raise lane_config.LaneConfigError(f"the task file {path} is empty: write the task there")
    return text


def build(proj, lane: str, task_file: str | None = None, pr: int | None = None, run=None,
          only: list[str] | None = None, note: str = "", deep=None) -> str:
    if not lane or re.search(r"\s", lane):
        raise lane_config.LaneConfigError("the lane name is one word with no spaces: pass --lane <name>")
    if (task_file is None) == (pr is None):
        raise lane_config.LaneConfigError("give the task once: --task-file <file> or --pr <number>")
    config = lane_config.load(proj)
    task = task_text(task_file) if pr is None else brief_pr.task(proj, pr, run, only, note, deep)
    values = {"lane": lane, "task": task, "tools_dir": REPO_ROOT.as_posix()}
    return render(config["template"], values)
