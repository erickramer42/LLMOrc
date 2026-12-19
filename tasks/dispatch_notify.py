"""Where the dispatcher's lines go: the named report_to session's inbox, else the project's inbox with the name said."""

from pathlib import Path
from typing import Callable, Optional

from tasks import pipe_inbox, pr_notify
from tasks.board import Board
from tasks.dispatch_config import Config

Notify = Callable[[str, str], str]


def session_file(cfg: Config, home: Optional[Path] = None) -> Optional[Path]:
    """The report_to session's saved inbox file when it exists."""
    if not cfg.report_to:
        return None
    where = pipe_inbox.session_inbox(cfg.project, cfg.report_to, home or Path.home())
    return where if where.is_file() else None


def notifier(cfg: Config, board: Optional[Board] = None, home: Optional[Path] = None) -> Notify:
    board = board or Board()

    def send(key: str, text: str) -> str:
        own = session_file(cfg, home)
        if own is not None:
            return pr_notify.note(board, cfg.project, key, text, to=lambda b, p: own)
        said = f"for {cfg.report_to} (its inbox is gone): {text}" if cfg.report_to else text
        return pr_notify.note(board, cfg.project, key, said)
    return send
