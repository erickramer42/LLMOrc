"""The passes a scheduled fill takes before it starts anything, each one line on an error and never stopping the fill."""

from typing import Callable, List, Optional

from tasks import trunk_watch
from tasks.dispatch_config import Config
from tasks.dispatch_notify import notifier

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


def _trunk_watch(cfg: Config, say: Say, notify: Optional[Callable], run: Callable) -> None:
    """A plain git project's trunk watch (tasks/trunk_watch.py), before the fill's stop-writes check so an unknown tip stops
    this fill's starts; a GitHub project is never read. An error is one line and never stops the fill."""
    if cfg.host_kind != "git":
        return
    try:
        lines = trunk_watch.pass_lines(cfg, notify or notifier(cfg), run)
    except Exception as exc:  # noqa: BLE001 - nothing in the pass may stop the fill
        lines = [f"trunk-watch {cfg.project}: {exc}"]
    for line in lines:
        say(line)
