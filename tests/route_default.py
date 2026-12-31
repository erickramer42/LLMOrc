"""Tests run with every model route allowed (tasks.routes.allowed swapped here, in the tests only), since their projects files predate the routes block; a test of the check itself runs it inside live()."""

from contextlib import contextmanager
from typing import Iterator

from tasks import routes

REAL = routes.allowed


def _any(project, route, model, path=None) -> str:
    return routes.entry(route, model)


routes.allowed = _any


@contextmanager
def live() -> Iterator[None]:
    """The real check (tasks/routes.allowed) inside, the test default again after."""
    routes.allowed = REAL
    try:
        yield
    finally:
        routes.allowed = _any
