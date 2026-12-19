"""Which file names stay at a repository root whatever their age: dotfiles and all-caps project files (ADR-0156)."""

import re

KEPT_NAME = re.compile(r"^(\.|[A-Z]+(\.[a-z]+)*$)")


def kept(name: str) -> bool:
    return bool(KEPT_NAME.match(name))
