"""`python -m tasks` from any working directory, for a scheduled task that cannot set one."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from tasks.__main__ import main  # noqa: E402

if __name__ == "__main__":
    sys.exit(main())
