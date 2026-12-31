"""What a job's stream log says of its client's run: usage, the model, an outage, its end and its cap (moved from tasks/dispatch_job.py)."""

from pathlib import Path
from typing import Tuple

from tasks import client_adapter


def usage(log: Path) -> Tuple[int, int, float, bool]:
    """Tokens (input, output and cache creation), cache reads, cost, and whether the stream ended in a result, from the stream log."""
    tokens, cache, cost, done = 0, 0, 0.0, False
    client = client_adapter.of()
    for event in client.results(log):
        tokens, cache = client.usage(event)
        cost, done = client.cost(event), client.ended_clean(event)
    return tokens, cache, cost, done


def wrong_model(log: Path, model: str) -> str:
    """Why the stream's last result is refused when it ends clean without listing the requested model (the client's own
    modelUsage); empty when it lists it, or when the stream has no clean result to check."""
    client = client_adapter.of()
    ends = client.results(log)
    return client.not_ran(ends[-1], model) if ends and client.ended_clean(ends[-1]) else ""


def outage(log: Path):
    """Why the stream's run could not go on, when its client ended on an authentication, usage, rate or server error
    (client_adapter.Outage), else None."""
    return client_adapter.of().outage(log)


def ended(log: Path) -> bool:
    """Whether the stream closed in a result of the client's own, clean or not."""
    return bool(client_adapter.of().results(log))


def capped(log: Path) -> bool:
    """Whether the stream's result says the client stopped at its own cost cap."""
    ends = client_adapter.of().results(log)
    return bool(ends) and client_adapter.of().capped(ends[-1])
