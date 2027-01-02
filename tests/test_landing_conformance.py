"""Tests of the landing spec's conformance set (docs/landing-spec.md): the adapter passes it, a broken stub fails it, a gone cited test fails the check."""

import clean_env  # noqa: F401  # isort: skip
import importlib.util
import json
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent


def _load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


check = _load("landing_check", ROOT / "scripts" / "landing_check.py")
adapter = _load("landing_adapter", ROOT / "scripts" / "landing_adapter.py")
stub = _load("landing_stub", ROOT / "tests" / "landing_stub.py")
CASES = check.load_cases()
RULES = sorted({c["rule"] for c in CASES} - {"control"})


def failures(decide, cases=CASES) -> dict:
    """Each case's failure under `decide` (state -> answer), judged as the runner judges a command's output."""
    return {c["id"]: check.judge(c, 0, json.dumps(decide(c))) for c in cases}


class Adapter(unittest.TestCase):
    def test_every_case_passes_on_this_repositorys_code(self):
        got = failures(lambda c: adapter.DECISIONS[c["decision"]](c["state"]))
        self.assertEqual({k: v for k, v in got.items() if v}, {})
        self.assertEqual(RULES, [f"L{n}" for n in range(1, 8)])

    def test_the_runner_reads_one_answer_through_the_command_and_fails_a_silent_or_wrong_one(self):
        lands = [c for c in CASES if c["id"] == "control-checked-green-head-lands"]
        script = str(ROOT / "scripts" / "landing_adapter.py")
        self.assertEqual(check.run([sys.executable, script], lands), {lands[0]["id"]: None})
        self.assertIn("exit 2", check.run([sys.executable, script], [{**lands[0], "decision": "nope"}])[lands[0]["id"]])
        silent = [sys.executable, "-c", "import sys; sys.stdin.read()"]
        self.assertIn("printed no JSON object", check.run(silent, lands)[lands[0]["id"]])
        self.assertIn("did not run", check.run([str(ROOT / "no-such-command")], lands)[lands[0]["id"]])


class Stub(unittest.TestCase):
    def test_each_rule_broken_in_the_stub_fails_each_of_its_cases_and_no_control(self):
        self.assertEqual({k: v for k, v in failures(stub.decide).items() if v}, {})
        for rule in RULES:
            with self.subTest(rule=rule):
                got = failures(lambda c, broken=rule: stub.decide(c, broken))
                self.assertEqual([c["id"] for c in CASES if c["rule"] == rule and not got[c["id"]]], [])
                self.assertEqual({c["id"]: got[c["id"]] for c in CASES if c["rule"] == "control" and got[c["id"]]}, {})

    def test_the_break_switch_reaches_the_stub_through_its_command(self):
        l3 = [c for c in CASES if c["rule"] == "L3"]
        command = [sys.executable, str(ROOT / "tests" / "landing_stub.py")]
        self.assertEqual(set(check.run(command, l3).values()), {None})
        with mock.patch.dict(os.environ, {"LANDING_BREAK": "L3"}):
            self.assertNotIn(None, check.run(command, l3).values())


class Cited(unittest.TestCase):
    def test_every_cited_test_is_there_and_every_held_rule_has_a_case(self):
        self.assertEqual(check.cited(), [])
        self.assertLessEqual(len(check.SPEC.read_text(encoding="utf-8").splitlines()), 300)

    def test_a_cited_test_that_is_gone_fails_the_check(self):
        text = check.SPEC.read_text(encoding="utf-8")
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for file in {f for f, _, _ in check.CITED.findall(text)}:
                (root / file).parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(ROOT / file, root / file)
            judge = root / "tests" / "test_judge.py"
            judge.write_text(judge.read_text(encoding="utf-8").replace(
                "def test_well_formed_outputs_unchanged", "def renamed_away"), encoding="utf-8")
            self.assertEqual(check.cited(root=root),
                             ["L2: cites tests/test_judge.py::VerdictTests.test_well_formed_outputs_unchanged, which is not there"])
            (root / "tests" / "test_land.py").unlink()
            self.assertTrue(any("test_land.py::RefusalTests" in p for p in check.cited(root=root)))

    def test_a_held_rule_needs_a_test_and_a_case_and_a_not_held_one_needs_neither(self):
        base = "### L1. x\n\n`tests/test_judge.py::VerdictTests`\n\n"
        cases = [(base + "### L8. held\n\nno test\n", ["L8: cites no test", "L8: no case"]),
                 (base + "### L8. never (Not held)\n\nno test\n", []),
                 (base.replace("L1", "L9"), ["L9: no case", "names rule L1"])]
        with tempfile.TemporaryDirectory() as tmp:
            spec, one = Path(tmp) / "spec.md", Path(tmp) / "cases.json"
            one.write_text(json.dumps([{**CASES[0], "rule": "L1"}]), encoding="utf-8")
            for text, want in cases:
                with self.subTest(text=text):
                    spec.write_text(text, encoding="utf-8")
                    got = check.cited(spec=spec, cases_path=one)
                    self.assertEqual(len(got), len(want), got)
                    for part, line in zip(want, got):
                        self.assertIn(part, line)


if __name__ == "__main__":
    unittest.main()
