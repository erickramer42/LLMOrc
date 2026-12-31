"""Generated files in precheck: which specs a range touches, the check command's outcomes, and the lanes.json section."""

import clean_env  # noqa: F401  # isort: skip
import contextlib
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from agent_tools import __main__ as cli  # noqa: E402
from agent_tools import (  # noqa: E402
    cli_precheck,  # noqa: E402
    generated_files,
    lane_config,
    precheck,
)
from tests.test_agent_precheck import FakeRun, Repo  # noqa: E402

CTYPES = {"name": "ecuio", "inputs": ["core/include/ecuio/*.h", "scripts/ctypes_gen.py"],
          "outputs": ["python/havne/_ecuio.py"], "check": ["python3", "scripts/ctypes_gen.py", "--check"],
          "fix": "python3 scripts/ctypes_gen.py"}
DOCS = {"name": "docs-ref", "inputs": ["cli/usage.cpp", "schema/plugin-*.schema.json"],
        "check": ["python3", "scripts/docs_ref.py", "check"], "requires": ["build/havne-cli"]}


class Touched(unittest.TestCase):
    def test_table(self):
        for name, files, want in (
                ("an input", ["core/include/ecuio/frame.h"], ["ecuio"]),
                ("an output edited by hand", ["python/havne/_ecuio.py"], ["ecuio"]),
                ("both specs, in config order", ["schema/plugin-x.schema.json", "scripts/ctypes_gen.py"],
                 ["ecuio", "docs-ref"]),
                ("neither", ["core/src/a.cpp", "docs/x.md"], []),
                ("no files", [], [])):
            with self.subTest(name):
                self.assertEqual([s["name"] for s in generated_files.touched(files, [CTYPES, DOCS])], want)


class Check(unittest.TestCase):
    def setUp(self):
        self.repo = Repo()
        self.addCleanup(self.repo.close)

    def run_check(self, fake, generated):
        results = precheck.check(str(self.repo.path), "base..head", fake, {}, tidy=False, generated=generated)
        return [r for r in results if r.name.startswith("generated-")], results

    def test_a_stale_file_warns_with_the_fix_and_fails_only_when_the_project_opts_in(self):
        fake = FakeRun(changed=["core/include/ecuio/frame.h"], scripts={"ctypes_gen.py --check": (1, "stale: _ecuio.py")})
        for strict, status in ((False, "warn"), (True, "fail")):
            with self.subTest(strict=strict):
                got, results = self.run_check(fake, {"files": [CTYPES], "fail": strict})
                self.assertEqual([(r.name, r.status) for r in got], [("generated-ecuio", status)])
                self.assertEqual(got[0].detail[:3], ["ecuio is stale against its generator",
                                                     "regenerate with: python3 scripts/ctypes_gen.py", "stale: _ecuio.py"])
                self.assertEqual(precheck.failed(results), strict)

    def test_a_fresh_file_passes_and_an_untouched_one_is_not_run(self):
        fake = FakeRun(changed=["core/include/ecuio/frame.h"])
        got, _ = self.run_check(fake, {"files": [CTYPES, DOCS]})
        self.assertEqual([(r.name, r.status) for r in got], [("generated-ecuio", "pass")])
        self.assertFalse(any("docs_ref.py" in " ".join(c) for c in fake.calls))

    def test_a_check_that_cannot_run_is_a_warning_even_when_strict(self):
        for code, out in ((127, "python3: not found"), (124, "no answer in 900 s"), (127, "")):
            with self.subTest(code=code):
                fake = FakeRun(changed=["scripts/ctypes_gen.py"], scripts={"ctypes_gen.py": (code, out)})
                got, results = self.run_check(fake, {"files": [CTYPES], "fail": True})
                self.assertEqual(got[0].status, "warn")
                self.assertIn("cannot run python3", got[0].detail[0])
                self.assertFalse(precheck.failed(results))

    def test_a_missing_requirement_skips_the_check_without_running_it(self):
        fake = FakeRun(changed=["cli/usage.cpp"])
        got, _ = self.run_check(fake, {"files": [DOCS], "fail": True})
        self.assertEqual((got[0].status, got[0].detail), ("skipped", ["needs build/havne-cli: build it, then rerun"]))
        self.assertFalse(any("docs_ref.py" in " ".join(c) for c in fake.calls))
        self.repo.write("build/havne-cli", "")
        got, _ = self.run_check(fake, {"files": [DOCS]})
        self.assertEqual(got[0].status, "pass")

    def test_no_section_adds_no_result_and_no_diff_call(self):
        fake = FakeRun(changed=["core/include/ecuio/frame.h"])
        for generated in (None, {}, {"files": []}):
            self.assertEqual(self.run_check(fake, generated)[0], [])


class Config(unittest.TestCase):
    class Proj:
        def __init__(self, profile):
            self.profile, self.name = profile, "p"

    def section(self, body):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "lanes.json").write_text(json.dumps({"precheck": {"generated": body}}), encoding="utf-8")
            return lane_config.precheck(self.Proj(Path(tmp)))

    def test_a_valid_section_is_returned_whole(self):
        body = {"fail": True, "files": [CTYPES, DOCS]}
        self.assertEqual(self.section(body), {"generated": body})

    def test_each_bad_section_is_refused_and_names_the_key(self):
        bare = {"name": "x", "inputs": ["a"], "check": ["c"]}
        for bad, says in (([], "generated is an object"), ({"files": {}}, "files is a list"),
                          ({"fail": "yes", "files": []}, "fail is true or false"),
                          ({"files": [{**bare, "extra": 1}]}, "files.0. has extra"),
                          ({"files": [{k: v for k, v in bare.items() if k != "check"}]}, "files.0. lacks check"),
                          ({"files": [{k: v for k, v in bare.items() if k != "name"}]}, "files.0. lacks name"),
                          ({"files": [{**bare, "inputs": []}]}, "inputs is a list of non-empty strings"),
                          ({"files": [{**bare, "check": "c"}]}, "check is a list of non-empty strings"),
                          ({"files": ["x"]}, "files.0. is an object")):
            with self.subTest(says), self.assertRaisesRegex(lane_config.LaneConfigError, says):
                self.section(bad)

    def test_the_precheck_command_hands_the_section_to_the_check(self):
        body = {"files": [CTYPES]}
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "lanes.json").write_text(json.dumps({"precheck": {"generated": body}}), encoding="utf-8")
            proj = SimpleNamespace(root=Path(tmp), github="o/r", github_host="github.com", name="p", profile=Path(tmp))
            with mock.patch.object(cli.review, "project", return_value=proj),                     mock.patch.object(cli_precheck.precheck, "check", return_value=[]) as check,                     mock.patch.object(cli.open_claims, "precheck_results", return_value=[]),                     mock.patch.object(cli_precheck.trunk, "range_spec", return_value=("origin/main..HEAD", [])),                     contextlib.redirect_stdout(io.StringIO()):
                status = cli.main(["precheck", "--project", "p", "--repo", tmp])
        self.assertEqual((status, check.call_args.kwargs["generated"]), (0, body))


if __name__ == "__main__":
    unittest.main()
