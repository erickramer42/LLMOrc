"""agent_tools legibility on scratch git repositories: each metric passing and failing, the config layers, the command."""

import clean_env  # noqa: F401  # isort: skip
import contextlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from agent_tools import __main__ as cli  # noqa: E402
from agent_tools import legibility  # noqa: E402
from agent_tools.legibility_files import glob_re  # noqa: E402

IDENTITY = {"GIT_AUTHOR_NAME": "Ann", "GIT_AUTHOR_EMAIL": "ann@example.com",
            "GIT_COMMITTER_NAME": "Ann", "GIT_COMMITTER_EMAIL": "ann@example.com"}
MAIN = 'if __name__ == "__main__":\n    pass\n'
BASE = {
    "AGENTS.md": "# Agents\n\nTests: `python -m unittest discover -s tests`.\nThe map: docs/file-map.md\n",
    "README.md": "# App\n\n## Setup\n\n```sh\n$ pip install -r requirements.txt  # deps\n```\n",
    "docs/usage.md": "# Usage\n\n```sh\npython tool.py\npython -m pkg\n```\n",
    "tool.py": MAIN,
    "pkg/__init__.py": "",
    "pkg/__main__.py": "print(1)\n",
    "tests/test_x.py": MAIN,
    "pyproject.toml": "[project]\nname = 'app'\n\n[tool.ruff]\nline-length = 100\n",
    ".github/workflows/ci.yml": "jobs:\n  lint:\n    steps:\n      - run: ruff check .\n",
    "docs/file-map.md": "| `pkg/` | code |\n| `tests/` | tests |\n| `docs/` | docs |\n| `.github/` | CI |\n",
    "docs/adr/README.md": "# Decisions\n\n## [Area](area.md)\n\n- One (0001)\n",
    "docs/adr/area.md": "# Area\n\n## ADR-0001: One\n\nStatus: Accepted\n",
}
SCRATCH = []


def tearDownModule():
    for path in SCRATCH:
        shutil.rmtree(path, ignore_errors=True)


def make_repo(changes: dict | None = None, untracked: dict | None = None) -> str:
    root = Path(tempfile.mkdtemp(prefix="legibility-"))
    SCRATCH.append(root)
    for name, text in (BASE | (changes or {})).items():
        if text is not None:
            (root / name).parent.mkdir(parents=True, exist_ok=True)
            (root / name).write_text(text, encoding="utf-8", newline="\n")
    env = os.environ | IDENTITY
    for args in (["init", "-q"], ["add", "-A"], ["commit", "-q", "-m", "init"]):
        subprocess.run(["git", "-C", str(root), *args], check=True, env=env, capture_output=True)
    for name, text in (untracked or {}).items():
        (root / name).write_text(text, encoding="utf-8", newline="\n")
    return str(root)


def metrics(changes=None, untracked=None) -> dict:
    report = legibility.score(make_repo(changes, untracked))
    return {m.name: m for m in report.metrics}


class MetricTests(unittest.TestCase):
    def test_the_base_repository_passes_every_metric(self):
        report = legibility.score(make_repo())
        self.assertEqual([m.name for m in report.metrics if not m.passed], [])
        self.assertEqual(report.passed, 7)
        got = {m.name: m for m in report.metrics}
        self.assertEqual((got["bootstrap"].file, got["bootstrap"].line), ("README.md", 6))
        self.assertIn("`pip install -r requirements.txt`", got["bootstrap"].detail)
        self.assertEqual(got["validation harness"].line, 3)
        self.assertIn("all 2 entry points", got["task entry points"].detail)

    def test_each_metric_fails_on_its_own_gap(self):
        long_doc = "Tests: pytest. See docs/file-map.md\n" + "line\n" * 149
        cases = [
            ("bootstrap", {"README.md": "# App\n\n## Overview\n\n```sh\npip install x\n```\n"}, "no heading"),
            ("bootstrap", {"README.md": "# App\n\n## Setup\n\nRun the installer.\n\n## Use\n\n```sh\nx\n```\n"},
             "no heading"),
            ("bootstrap", {"README.md": None, "docs/usage.md": None}, "is tracked", ("task entry points",)),
            ("task entry points", {"docs/usage.md": "# Usage\n\npython tool.py\n"}, "1 of 2 entry points unlisted: pkg/"),
            ("task entry points", {"docs/usage.md": "# Usage\n\npython tools.py and pkg2\n"}, "tool.py"),
            ("validation harness", {"AGENTS.md": "# Agents\n\nThe map: docs/file-map.md\n"}, "test_commands"),
            ("validation harness", {"AGENTS.md": None}, "is tracked", ("doc structure",)),
            ("lint and format", {".github/workflows/ci.yml": "jobs:\n  t:\n    steps:\n      - run: pytest\n"},
             "ruff (pyproject.toml) runs in no hook or CI file"),
            ("lint and format", {"pyproject.toml": "[project]\nname = 'app'\n"}, "no lint or format config"),
            ("lint and format", {".github/workflows/ci.yml": None}, "no CI workflow or hook file"),
            ("lint and format", {".github/workflows/ci.yml": "jobs:\n      - run: scripts/lint.sh\n",
                                 "scripts/lint.sh": "# ruff is the linter\npytest\n"}, "runs in no hook",
             ("task entry points", "codebase map")),
            ("codebase map", {"docs/file-map.md": "| `tests/` | |\n| `docs/` | |\n| `.github/` | |\n"},
             "1 of 4 top folders unmapped: pkg/"),
            ("codebase map", {"docs/file-map.md": "pkgs/ tests/ docs/ .github/ the pkg folder\n"}, "pkg/"),
            ("codebase map", {"docs/file-map.md": None}, "is tracked", ("doc structure",)),
            ("doc structure", {"AGENTS.md": long_doc}, "150 lines, the limit is under 150"),
            ("doc structure", {"AGENTS.md": "Tests: pytest. See docs/gone.md.\n"}, "missing paths: docs/gone.md"),
            ("doc structure", {"AGENTS.md": "Tests: pytest. See mydocs/file-map.md\n"}, "no link into docs/"),
            ("doc structure", {"AGENTS.md": None}, "is tracked", ("validation harness",)),
            ("decision records", {"docs/adr/README.md": "# Decisions\n"}, "1 entries not in the index: ADR-0001"),
            ("decision records", {"docs/adr/README.md": "- One (0001)\n- Two (0002)\n"},
             "1 indexed without an entry: ADR-0002"),
            ("decision records", {"docs/adr/area.md": "# Area\n\nNo headings.\n"}, "no entry heading"),
            ("decision records", {"docs/adr/README.md": None}, "is tracked"),
        ]
        for name, changes, detail, *also in cases:
            with self.subTest(name=name, changes=changes):
                got = metrics(changes)
                self.assertFalse(got[name].passed, got[name])
                self.assertIn(detail, got[name].detail)
                self.assertTrue(got[name].fix)
                self.assertEqual({n for n, m in got.items() if not m.passed}, {name, *(also[0] if also else ())})

    def test_passing_variants(self):
        cases = [
            ("lint and format", {".github/workflows/ci.yml": "jobs:\n      - run: scripts/lint.sh\n",
                                 "scripts/lint.sh": "set -e\nruff check .\n", "docs/usage.md":
                                 "python tool.py\npython -m pkg\nscripts/lint.sh\n"}, "ci.yml through scripts/lint.sh"),
            ("lint and format", {".github/workflows/ci.yml": "jobs:\n      - run: python scripts/lint.py\n",
                                 "scripts/lint.py": "subprocess.run(['ruff', 'check'])\n"}, "through scripts/lint.py"),
            ("bootstrap", {"README.md": "# App\n", "CONTRIBUTING.md": "## Building\n\n```\ncmake -B b\n```\n"},
             "`cmake -B b`"),
            ("decision records", {"docs/adr/README.md": "- One [ADR-1]\n"}, "all 1 entries"),
            ("task entry points", {"CMakeLists.txt": "add_executable(app main.cpp)\nadd_executable(test_app t.cpp)\n",
                                   "docs/usage.md": "python tool.py\npython -m pkg\n./app --help\n"}, "all 3"),
            ("doc structure", {"AGENTS.md": "Tests: pytest. Docs live in docs/.\n"}, "links docs/"),
        ]
        for name, changes, detail in cases:
            with self.subTest(name=name, changes=changes):
                got = metrics(changes)
                self.assertTrue(got[name].passed, got[name])
                self.assertIn(detail, got[name].detail)

    def test_an_untracked_agent_doc_is_read_and_marked(self):
        got = metrics({"AGENTS.md": None}, untracked={"AGENTS.md": BASE["AGENTS.md"]})
        for name in ("validation harness", "doc structure"):
            self.assertTrue(got[name].passed, got[name])
            self.assertIn("untracked", got[name].detail)

    def test_globs_keep_one_star_inside_a_folder(self):
        for pattern, path, hit in (("*.py", "a.py", True), ("*.py", "d/a.py", False), ("**/m.py", "m.py", True),
                                   ("**/m.py", "a/b/m.py", True), ("scripts/*", "scripts/x/y", False),
                                   ("a/**", "a/b/c", True)):
            self.assertEqual(bool(glob_re(pattern).match(path)), hit, (pattern, path))


class ConfigTests(unittest.TestCase):
    def test_the_repository_config_replaces_keys_and_a_given_config_comes_last(self):
        repo = make_repo({"AGENTS.md": None, "GUIDE.md": "make check\nSee docs/usage.md\n",
                          ".legibility.json": json.dumps({"agent_docs": ["GUIDE.md"]})})
        got = {m.name: m for m in legibility.score(repo).metrics}
        self.assertTrue(got["validation harness"].passed)
        self.assertEqual(got["doc structure"].file, "GUIDE.md")
        given = Path(repo) / "given.json"
        given.write_text(json.dumps({"agent_docs": ["NONE.md"]}), encoding="utf-8")
        report = legibility.score(repo, str(given))
        self.assertFalse(report.metrics[2].passed)
        self.assertEqual(report.config[1:], [str(Path(repo) / ".legibility.json"), str(given)])

    def test_bad_configs_and_checkouts_are_errors_naming_the_fix(self):
        repo = make_repo({".legibility.json": json.dumps({"agent_doc": ["X.md"]})})
        with self.assertRaisesRegex(legibility.LegibilityError, "unknown key agent_doc; the keys are"):
            legibility.score(repo)
        repo = make_repo({".legibility.json": json.dumps({"test_commands": ["("]})})
        with self.assertRaisesRegex(legibility.LegibilityError, "does not fit the layout keys"):
            legibility.score(repo)
        with self.assertRaisesRegex(legibility.LegibilityError, "cannot read the config"):
            legibility.score(make_repo(), str(Path(tempfile.gettempdir()) / "no-such-legibility.json"))
        plain = tempfile.mkdtemp(prefix="legibility-plain-")
        SCRATCH.append(plain)
        with self.assertRaisesRegex(legibility.LegibilityError, "git rev-parse failed"):
            legibility.score(plain)


class CommandTests(unittest.TestCase):
    def run_cli(self, *argv) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            status = cli.main(["legibility", *argv])
        return status, out.getvalue(), err.getvalue()

    def test_statuses_digest_and_json(self):
        status, out, _ = self.run_cli("--repo", make_repo())
        self.assertEqual(status, 0)
        self.assertTrue(out.startswith("legibility: 7/7 pass at "))
        self.assertIn("PASS bootstrap: README.md:6: `pip install -r requirements.txt`", out)
        status, out, _ = self.run_cli("--repo", make_repo({"AGENTS.md": None}), "--json")
        self.assertEqual(status, 1)
        payload = json.loads(out)
        self.assertEqual((payload["passed"], payload["total"]), (5, 7))
        failed = [m for m in payload["metrics"] if not m["passed"]]
        self.assertEqual([m["name"] for m in failed], ["validation harness", "doc structure"])
        self.assertEqual(failed[0]["fix"], "add AGENTS.md with the test command")
        self.assertIn("FAIL validation harness: -: none of AGENTS.md", "\n".join(payload["digest"]))
        plain = tempfile.mkdtemp(prefix="legibility-plain-")
        SCRATCH.append(plain)
        status, out, err = self.run_cli("--repo", plain)
        self.assertEqual((status, out), (2, ""))
        self.assertIn("cannot score legibility: git rev-parse failed", err)


if __name__ == "__main__":
    unittest.main()
