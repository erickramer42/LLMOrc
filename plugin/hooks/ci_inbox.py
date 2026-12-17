"""SessionStart hook: saves this session's messaging pipe where the project's CI lines and pull request notices are sent (tasks.pr_notify, ADR-0013, ADR-0134)."""

import os
import sys
from datetime import datetime
from pathlib import Path
from typing import Dict, Optional

_HERE = Path(__file__).resolve().parent
sys.path[:] = [p for p in sys.path if p and Path(p).resolve() != _HERE]
sys.path.insert(0, str(_HERE.parents[1]))

from plugin.hooks import common  # noqa: E402
from tasks import pr_notify  # noqa: E402
from tasks.board import Board  # noqa: E402
from tasks.projects import ProjectError  # noqa: E402


def main(argv=None, environ: Optional[Dict[str, str]] = None) -> int:
    ns = common.parse(argv)
    try:
        where = pr_notify.inbox_file(Board(projects_file=common.projects_file(ns)), ns.project)
        if where is None:
            return 0
        pr_notify.write_inbox(where, dict(os.environ if environ is None else environ), datetime.now())
    except (ProjectError, OSError) as exc:
        print(f"ci_inbox: the session's pipe was not saved: {exc}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
