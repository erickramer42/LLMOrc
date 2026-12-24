"""Runs a folder's unittest tests and writes the runner's own result as JSON (ADR-0111). It is copied into a throwaway worktree and run there, so it imports nothing of this repository: python verify_unittest.py RESULT_FILE START_DIR PATTERN."""

import json
import os
import sys
import unittest


def counts(result: unittest.TestResult) -> dict:
    return {"ran": result.testsRun, "skipped": len(result.skipped),
            "expected_failures": len(result.expectedFailures), "failures": len(result.failures),
            "errors": len(result.errors), "unexpected_successes": len(result.unexpectedSuccesses),
            "successful": result.wasSuccessful()}


def main(argv: list) -> int:
    """Removes any old result file, runs the tests, then writes the file in one move. A process that
    never gets here (an exit, a kill, a crash while loading) leaves no file."""
    path, start, pattern = argv
    if os.path.lexists(path):
        os.remove(path)
    suite = unittest.TestLoader().discover(start, pattern=pattern)
    result = unittest.TextTestRunner(verbosity=1).run(suite)
    with open(path + ".tmp", "w", encoding="utf-8") as f:
        json.dump(counts(result), f)
    os.replace(path + ".tmp", path)
    return 0 if result.wasSuccessful() else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
