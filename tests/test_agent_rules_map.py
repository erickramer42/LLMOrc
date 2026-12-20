"""agent_tools rules-map: rules split from an agent doc and a rules folder, each mapped to its enforcer."""

import clean_env  # noqa: F401  # isort: skip
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from agent_tools import rules_map  # noqa: E402
from tests.test_agent_lanes import call  # noqa: E402

DOC = """# Agent doc

- Run the checks before a commit.
- No comments beyond one trap line, enforced
  by the comment check.
  - A nested rule.

```
- not a rule, it is inside a fence
```

| Metric | Limit |
|---|---|
| File length | 1000 |

Plain text is not a rule.
"""
FRONT = "---\npaths:\n  - src/**\n---\n\n- Pin a changed file's callers.\n"


class MapCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)
        self.root = self.dir / "proj"
        (self.root / "rules").mkdir(parents=True)
        (self.root / "scripts").mkdir()
        (self.root / "tests").mkdir()
        self.write("AGENTS.md", DOC)
        self.write("rules/a.md", FRONT)
        self.write("scripts/check.py", "")
        self.write("tests/test_x.py", "class XTests:\n    def test_one(self):\n        pass\n")
        self.write("tests/test_x.cpp", "TEST(DumpTest, NoOtherCall) {}\n")
        self.entry = {"root": "proj", "github": "o/p", "rules": "rules",
                      "rules_map": {"agent_doc": "AGENTS.md", "map": "rules/map.json"}}
        self.projects()
        patch = mock.patch.dict(os.environ, {"LLMORCH_PROJECTS_FILE": str(self.dir / "projects.json")})
        patch.start()
        self.addCleanup(patch.stop)

    def write(self, rel: str, text: str):
        (self.root / rel).write_text(text, encoding="utf-8")

    def projects(self):
        (self.dir / "projects.json").write_text(json.dumps({"projects": {"p": self.entry}}), encoding="utf-8")

    def ids(self) -> dict:
        found, _ = rules_map.rows(rules_map.Config(self.root, ("AGENTS.md",), Path("rules"), self.root / "x"))
        return {r.rule.text[:12]: r.rule.id for r in found}

    def save(self, mapping: dict):
        (self.root / "rules" / "map.json").write_text(json.dumps(mapping), encoding="utf-8")


class SplitTests(unittest.TestCase):
    def test_what_is_a_rule(self):
        got = [(r.line, r.text) for r in rules_map.split("a.md", DOC)]
        self.assertEqual(got, [
            (3, "Run the checks before a commit."),
            (4, "No comments beyond one trap line, enforced by the comment check."),
            (6, "A nested rule."),
            (14, "| File length | 1000 |")])
        self.assertEqual([r.text for r in rules_map.split("b.md", FRONT)], ["Pin a changed file's callers."])

    def test_the_id_follows_the_file_and_the_normalized_text(self):
        one = rules_map.rule_id("a.md", "Run the **checks**\n  before `a` commit")
        cases = [("same words, other markup", rules_map.rule_id("a.md", "run the checks before a commit"), one, True),
                 ("another file", rules_map.rule_id("b.md", "run the checks before a commit"), one, False),
                 ("another word", rules_map.rule_id("a.md", "run the checks after a commit"), one, False)]
        for name, got, want, same in cases:
            with self.subTest(name):
                self.assertEqual(got == want, same)

    def test_a_repeated_rule_is_one_entry(self):
        self.assertEqual(len(rules_map.split("a.md", "- same\n- same\n")), 1)


class EnforcerTests(MapCase):
    def test_what_still_exists(self):
        cases = [("a script", "python scripts/check.py staged", ""),
                 ("a gone script", "python scripts/gone.py", "scripts/gone.py is gone"),
                 ("a flagged interpreter", "python -P scripts/check.py", ""),
                 ("a module of the standard library", "python -m unittest discover", ""),
                 ("a gone module", "python -m nomodule_xyz", "module nomodule_xyz is gone"),
                 ("a module of the project", "python -m scripts.check", ""),
                 ("a chain, second part gone", "python scripts/check.py && python scripts/gone.py",
                  "scripts/gone.py is gone"),
                 ("a program on the path", f"{Path(sys.executable).name} --version", ""),
                 ("a program not installed", "nosuchprogram_xyz run", "nosuchprogram_xyz is not installed"),
                 ("a test", "test:tests/test_x.py::XTests::test_one", ""),
                 ("a test file", "test:tests/test_x.py", ""),
                 ("a gtest case", "test:tests/test_x.cpp::DumpTest::NoOtherCall", ""),
                 ("a gone gtest case", "test:tests/test_x.cpp::DumpTest::Other", "Other is not in tests/test_x.cpp"),
                 ("a gone test", "test:tests/test_x.py::XTests::test_two", "test_two is not in tests/test_x.py"),
                 ("a gone test file", "test:tests/test_y.py", "tests/test_y.py is gone"),
                 ("no command", " ; ", "the command is empty")]
        for name, enforcer, want in cases:
            with self.subTest(name):
                self.assertEqual(rules_map.missing_enforcer(enforcer, self.root), want)


class CommandTests(MapCase):
    def run_map(self, *argv):
        return call("rules-map", "--project", "p", *argv)

    def test_check_names_each_rule_without_an_entry(self):
        status, out, _ = self.run_map("check")
        self.assertEqual(status, 1)
        self.assertEqual(out.count("no entry"), 5)
        self.assertIn("AGENTS.md:3", out)
        self.assertIn("map.json", out)
        self.assertIn("5 rules: 0 enforced, 0 prose, 5 unmapped", out)

    def test_check_needs_a_reason_for_prose_and_passes_a_full_map(self):
        ids = self.ids()
        full = {i: {"enforcer": "python scripts/check.py"} for i in ids.values()}
        self.save(full)
        self.assertEqual(self.run_map("check")[0], 0)
        full[ids["Run the chec"]] = {"enforcer": "prose"}
        full[ids["A nested rul"]] = {"enforcer": "prose", "reason": "  "}
        self.save(full)
        status, out, _ = self.run_map("check")
        self.assertEqual((status, out.count("prose with no reason")), (1, 2))
        full[ids["Run the chec"]] = {"enforcer": "prose", "reason": "judgment, no check can see intent"}
        full[ids["A nested rul"]] = {"enforcer": "prose", "reason": "judgment"}
        self.save(full)
        status, out, _ = self.run_map("check")
        self.assertEqual(status, 0)
        self.assertIn("2 prose, 0 unmapped", out)

    def test_an_entry_with_no_enforcer_is_unmapped(self):
        ids = self.ids()
        self.save({i: {"enforcer": "python scripts/check.py"} for i in ids.values()}
                  | {ids["Run the chec"]: {"reason": "x"}})
        status, out, _ = self.run_map("check")
        self.assertEqual((status, "the entry has no enforcer" in out), (1, True))

    def test_list_flags_a_gone_enforcer_and_a_stale_entry_and_check_notes_them(self):
        ids = self.ids()
        mapping = {i: {"enforcer": "python scripts/check.py"} for i in ids.values()}
        mapping[ids["Run the chec"]] = {"enforcer": "python scripts/gone.py"}
        mapping["AGENTS.md:00000000"] = {"enforcer": "prose", "reason": "x"}
        self.save(mapping)
        status, out, _ = self.run_map("list")
        self.assertEqual(status, 0)
        self.assertIn("BROKEN python scripts/gone.py  <- scripts/gone.py is gone", out)
        self.assertIn("AGENTS.md:00000000  STALE", out)
        self.assertIn("4 enforced", out)
        status, out, _ = self.run_map("check")
        self.assertEqual(status, 0)
        self.assertIn("note: AGENTS.md:00000000 matches no rule: remove it from map.json", out)
        self.assertIn("scripts/gone.py is gone: update the entry", out)

    def test_prose_entries_count_by_class_and_a_bad_class_is_noted(self):
        ids = self.ids()
        mapping = {i: {"enforcer": "prose", "reason": "judgment"} for i in ids.values()}
        mapping[ids["Run the chec"]] |= {"class": "deterministic"}
        mapping[ids["A nested rul"]] |= {"class": "cheap-reader"}
        mapping[ids["| File lengt"]] |= {"class": "bogus"}
        self.save(mapping)
        status, out, _ = self.run_map("list")
        self.assertEqual(status, 0)
        self.assertIn("prose by class: 1 deterministic, 1 cheap-reader, 0 full-read, 3 unclassed", out)
        data = json.loads(self.run_map("list", "--json")[1])
        self.assertEqual(data["counts"]["classes"]["deterministic"], 1)
        self.assertEqual(sorted(r["class"] for r in data["rules"])[-1], "deterministic")
        self.assertIn("class 'bogus' is none of deterministic, cheap-reader, full-read: fix the entry",
                      self.run_map("check")[1])

    def test_json_and_the_default_action(self):
        status, out, _ = call("rules-map", "--project", "p", "--json")
        data = json.loads(out)
        self.assertEqual((status, data["counts"]["unmapped"], len(data["rules"])), (0, 5, 5))
        self.assertEqual(data["rules"][0]["state"], "unmapped")

    def test_a_config_that_cannot_be_used_exits_2_with_the_fix(self):
        cases = [("no block", {k: v for k, v in self.entry.items() if k != "rules_map"}, "needs a rules_map block"),
                 ("an unknown key", self.entry | {"rules_map": {"agent_doc": "A.md", "map": "m", "x": 1}},
                  "needs a rules_map block"),
                 ("no rules folder", self.entry | {"rules": "nofolder"}, "rules folder nofolder is missing"),
                 ("no agent doc", self.entry | {"rules_map": {"agent_doc": "NO.md", "map": "m"}}, "cannot read NO.md")]
        for name, entry, want in cases:
            with self.subTest(name):
                self.entry = entry
                self.projects()
                status, _, err = self.run_map("check")
                self.assertEqual(status, 2)
                self.assertIn(want, err)

    def test_a_project_with_no_github_repository_is_named_with_the_flag(self):
        self.entry = {k: v for k, v in self.entry.items() if k != "github"}
        self.projects()
        self.assertEqual(self.run_map("list")[0], 0)
        self.assertEqual(call("rules-map")[0], 2)

    def test_a_map_that_is_not_json_exits_2(self):
        (self.root / "rules" / "map.json").write_text("{", encoding="utf-8")
        status, _, err = self.run_map("check")
        self.assertEqual((status, "map.json is not JSON" in err), (2, True))


if __name__ == "__main__":
    unittest.main()
