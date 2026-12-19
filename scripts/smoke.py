"""The session-start smoke set: compile every package, then run the tagged test classes, under a minute."""

import compileall
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PACKAGES = ("agent_tools", "eval_harness", "llmorch", "mcp_server", "plugin", "scripts", "tasks", "tests", "tests_mcp")
SMOKE = (
    "test_judge.SchemaValidationTests",
    "test_judge.VerdictTests",
    "test_blocker_gates.ThreadGateTests",
    "test_stop_writes.SwitchFiles",
    "test_scoring",
    "test_agent_prs.LinesTest",
    "test_agent_health.VerdictTests",
    "test_agent_board_check.ShapeTests",
    "test_agent_start",
)


def main() -> int:
    for path in (ROOT, ROOT / "tests"):
        sys.path.insert(0, str(path))
    root_files = sorted(p for p in ROOT.glob("*.py"))
    ok = all(compileall.compile_file(str(p), quiet=1) for p in root_files)
    ok = all([compileall.compile_dir(str(ROOT / d), quiet=1) for d in PACKAGES if (ROOT / d).is_dir()]) and ok
    if not ok:
        print("smoke: a file does not compile", file=sys.stderr)
        return 1
    suite = unittest.defaultTestLoader.loadTestsFromNames(SMOKE)
    result = unittest.TextTestRunner(verbosity=0).run(suite)
    return 0 if result.wasSuccessful() else 1


if __name__ == "__main__":
    sys.exit(main())
