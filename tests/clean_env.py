"""Removes the LLMORCH_ and LLMORC_ variables from the environment so config reads its defaults."""

import os

for _name in [n for n in os.environ if n.startswith(("LLMORCH_", "LLMORC_"))]:
    del os.environ[_name]
