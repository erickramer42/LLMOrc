"""The first module discovery loads: scrubs the environment before any test imports config."""

import ast
import os
import subprocess
import sys
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT / "tests"))

import clean_env  # noqa: E402, F401

PROBE = "\n".join([
    "import os, sys, unittest",
    "unittest.defaultTestLoader.discover(sys.argv[1])",
    "from llmorch import config",
    "print(sorted(n for n in os.environ if n.startswith(('LLMORCH_', 'LLMORC_')) and n != 'LLMORCH_GPU_GUARD'))",
    "print(config.HOSTED_CHECK, config.SHADOW_CHECKERS, config.OLLAMA_BASE_URL)"])


LEAK = {"LLMORCH_HOSTED_CHECK_COMMAND": '["check", "{system_file}"]',
        "LLMORCH_SHADOW_CHECKERS": "local", "LLMORCH_OLLAMA_URL": "http://leak.invalid/api",
        "LLMORC_MAIN_PULL": "1"}
LOCAL_ROOTS = {"llmorch", "tasks", "eval_harness", "mcp_server", "support", "board_model", "coord_support", "dispatch_fakes"}
FIX = "a test module imports config before the test package scrubs; the earliest import must be clean_env"


class CleanEnvironmentTests(unittest.TestCase):

    def run_python(self, *args, cwd=REPO_ROOT):
        return subprocess.run([sys.executable, *args], cwd=cwd, capture_output=True,
                              text=True, env={**os.environ, **LEAK})

    def test_discovery_loads_config_from_a_clean_environment(self):
        for start in ("tests", "tests_mcp"):
            with self.subTest(start=start):
                done = self.run_python("-c", PROBE, start)
                self.assertEqual(done.stdout.splitlines(), [
                    "[]", "False () http://localhost:11434/api/chat"], FIX + done.stderr)

    def test_a_pattern_run_of_one_module_ignores_a_leaked_hosted_check_and_allows_every_route(self):
        probe = ("import unittest; "
                 "unittest.defaultTestLoader.discover('tests', pattern='test_pr_review.py'); "
                 "from llmorch import config; from tasks import routes; "
                 "print(config.HOSTED_CHECK, config.SHADOW_CHECKERS, routes.allowed.__module__)")
        done = self.run_python("-c", probe)
        self.assertEqual(done.stdout.strip(), "False () route_default",
                         FIX + ", and clean_env imports route_default so a run of one module allows every route " + done.stderr)

    def test_every_test_module_imports_clean_env_first(self):
        bad = []
        for path in sorted((REPO_ROOT / "tests").glob("test_*.py")):
            tree = ast.parse(path.read_text(encoding="utf-8"))
            imports = [n for n in tree.body if isinstance(n, (ast.Import, ast.ImportFrom))]
            names = [n.names[0].name if isinstance(n, ast.Import) else n.module for n in imports]
            local = [i for i, name in enumerate(names) if name.split(".")[0] in LOCAL_ROOTS]
            if "clean_env" not in names or (local and names.index("clean_env") > local[0]):
                bad.append(path.name)
        self.assertEqual(bad, [], "add `import clean_env  # noqa: F401  # isort: skip` before any project import in: "
                         + ", ".join(bad))

    def test_a_targeted_run_starts_from_a_clean_environment(self):
        from_tests = "import clean_env, unittest; unittest.main('probe_clean_env')"
        for folder, args in ((REPO_ROOT, ("-m", "unittest", "tests.probe_clean_env")),
                             (REPO_ROOT, ("-m", "unittest", "tests/probe_clean_env.py")),
                             (REPO_ROOT / "tests", ("-c", from_tests))):
            with self.subTest(folder=folder.name, args=args):
                done = self.run_python(*args, cwd=folder)
                self.assertEqual(done.returncode, 0, FIX + done.stderr)


if __name__ == "__main__":
    unittest.main()
