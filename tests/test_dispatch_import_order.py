"""Each tasks/dispatch*.py and tasks/pr_ready*.py module loads first in a fresh interpreter: no import cycle depends on the order a test file happens to import in."""

import clean_env  # noqa: F401  # isort: skip
import subprocess
import sys
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
MODULES = sorted(p.stem for glob in ("dispatch*.py", "pr_ready*.py") for p in (REPO_ROOT / "tasks").glob(glob))


def load(name: str) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, "-c", f"import tasks.{name}"], cwd=REPO_ROOT, capture_output=True, text=True,
                          encoding="utf-8", errors="replace", check=False)


class ImportOrder(unittest.TestCase):
    def test_modules_found(self):
        self.assertIn("dispatch_m68", MODULES)
        self.assertIn("dispatch_nightly", MODULES)
        self.assertIn("pr_ready_merge", MODULES)

    def test_each_module_loads_first(self):
        with ThreadPoolExecutor(max_workers=8) as pool:
            results = list(pool.map(load, MODULES))
        for name, done in zip(MODULES, results):
            with self.subTest(module=name):
                self.assertEqual(done.returncode, 0, (done.stderr or "").strip().splitlines()[-1:] or done.stderr)


if __name__ == "__main__":
    unittest.main()
