"""The dispatch block's pre_read key, as tasks/dispatch_config.py parses it."""

from typing import NamedTuple


class PreRead(NamedTuple):
    """The dispatch block's pre_read: a read of each job pull request by `model` while its CI runs (dispatch_preread)."""
    on: bool = True
    model: str = "fable"
    max_cost_usd: float = 2.0
    timeout_min: int = 15
    before_push: bool = False
