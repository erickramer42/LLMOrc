"""What a job's stream log says of its client's run: usage, the model, an outage, its end and its cap (moved from tasks/dispatch_job.py)."""

from pathlib import Path
from typing import Tuple

from tasks import client_adapter
from tasks.dispatch_config import Config


def usage(cfg: Config, log: Path) -> Tuple[int, int, float, bool]:
    """Tokens (input, output and cache creation), cache reads, cost, and whether the stream ended in a result, from the stream log."""
    (tokens, cache, cost, done), client = (0, 0, 0.0, False), client_adapter.of(cfg)
    for event in client.results(log):
        tokens, cache = client.usage(event)
        cost, done = client.cost(event), client.ended_clean(event)
    return tokens, cache, cost, done


def wrong_model(cfg: Config, log: Path, model: str) -> str:
    """Why the stream's last clean result is refused for not listing the requested model (the client's own modelUsage); empty when it lists it or there is none."""
    client = client_adapter.of(cfg)
    ends = client.results(log)
    return client.not_ran(ends[-1], model) if ends and client.ended_clean(ends[-1]) else ""


def outage(cfg: Config, log: Path):
    """Why the run could not go on, when the client ended on an authentication, usage, rate or server error (client_adapter.Outage), else None."""
    return client_adapter.of(cfg).outage(log)


def ended(cfg: Config, log: Path) -> bool:
    """Whether the stream closed in a result of the client's own, clean or not."""
    return bool(client_adapter.of(cfg).results(log))


def capped(cfg: Config, log: Path) -> bool:
    """Whether the stream's result says the client stopped at its own cost cap."""
    client = client_adapter.of(cfg)
    ends = client.results(log)
    return bool(ends) and client.capped(ends[-1])
