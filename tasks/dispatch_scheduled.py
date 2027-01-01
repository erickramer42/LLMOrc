"""The passes a scheduled fill takes before it starts anything, each one line on an error and never stopping the fill."""

from typing import Callable, List

from tasks.dispatch_config import Config

Say = Callable[[str], None]


def _run_queue(cfg: Config, say: Say, queue_step: Callable[[str], List[str]]) -> None:
    """The run-queue pass, so a project with no pr-watch task still starts a queued local run that is due. It costs no usage, so
    no fill hold stops it; an error is one line and never stops the fill. pr-watch's pass shares its lock, so a run starts once."""
    try:
        lines = queue_step(cfg.project)
    except Exception as exc:  # noqa: BLE001 - nothing in the pass may stop the fill
        lines = [f"run-queue {cfg.project}: {exc}"]
    for line in lines:
        say(line)
