"""agent_tools context-cost: the bytes and estimated tokens a session loads before its first turn, per role and source."""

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

from tests.test_agent_lanes import call  # noqa: E402


class CostCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)

    def put(self, name: str, text: str = "", size: int | None = None) -> None:
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(("x" * size).encode() if size is not None else text.encode("utf-8"))

    def run_cost(self, config: dict, *extra: str) -> tuple:
        cfg = self.root / "cost.json"
        cfg.write_text(json.dumps(config), encoding="utf-8")
        return call("context-cost", "--config", str(cfg), "--root", str(self.root), *extra)

    def roles(self, config: dict, *extra: str) -> dict:
        status, out, err = self.run_cost(config, "--json", *extra)
        self.assertEqual(err, "")
        return json.loads(out)["roles"]


class SizesCase(CostCase):
    def test_lines_are_biggest_first_with_the_estimate_named_and_a_total(self):
        self.put("small.md", size=10)
        self.put("big.md", size=4001)
        config = {"shared": [{"name": "small", "kind": "file", "path": "small.md"}],
                  "roles": {"lane": [{"name": "big", "kind": "file", "path": "big.md"}], "coordinator": []}}
        status, out, _ = self.run_cost(config)
        self.assertEqual(status, 0)
        self.assertIn("estimate = bytes / 4, rounded up", out)
        lane = out.split("lane:")[1]
        self.assertLess(lane.index("big"), lane.index("small"))
        self.assertIn("4,011 B", lane)
        self.assertIn("~1,003 tok  total", lane)
        roles = self.roles(config)
        self.assertEqual(roles["lane"]["total"], {"bytes": 4011, "tokens": 1003, "unread": 0})
        self.assertEqual(roles["coordinator"]["total"], {"bytes": 10, "tokens": 3, "unread": 0})
        self.assertEqual(roles, self.roles(config))

    def test_a_role_reads_a_shared_file_once_and_bytes_per_token_is_config(self):
        self.put("a.md", size=100)
        config = {"bytes_per_token": 3.5, "shared": [{"name": "a", "kind": "file", "path": "a.md"}],
                  "roles": {"lane": [{"name": "again", "kind": "file", "path": "a.md"}]}}
        roles = self.roles(config)
        self.assertEqual(roles["lane"]["total"], {"bytes": 100, "tokens": 29, "unread": 0})
        self.assertIn("bytes / 3.5", self.run_cost(config)[1])

    def test_a_source_it_cannot_read_is_unread_not_zero_and_fails_the_exit(self):
        self.put("a.md", size=40)
        config = {"roles": {"lane": [{"name": "a", "kind": "file", "path": "a.md"},
                                     {"name": "gone", "kind": "file", "path": "gone.md"}]}}
        status, out, _ = self.run_cost(config)
        self.assertEqual(status, 1)
        self.assertRegex(out, r"unread\s+gone \(.*gone\.md")
        self.assertIn("total; 1 unread, not counted", out)
        gone = self.roles(config)["lane"]["sources"][-1]
        self.assertEqual((gone["name"], gone["bytes"], gone["tokens"]), ("gone", None, None))


class ImportsCase(CostCase):
    def test_imports_count_once_each_and_only_real_files_outside_code(self):
        self.put("AGENTS.md", "See @docs/a.md and `@docs/code.md` and mail me@host.com and @docs/none.md.\n"
                              "```\n@docs/fenced.md\n```\n@docs/b.md\n")
        self.put("docs/a.md", "back to @../AGENTS.md and @b.md\n")
        for name in ("b", "code", "fenced"):
            self.put(f"docs/{name}.md", size=7)
        config = {"roles": {"lane": [{"name": "AGENTS.md", "kind": "file", "path": "AGENTS.md", "imports": True}]}}
        names = [s["name"] for s in self.roles(config)["lane"]["sources"]]
        self.assertEqual(sorted(names), ["AGENTS.md", "AGENTS.md @docs/a.md", "AGENTS.md @docs/b.md"])

    def test_no_imports_flag_reads_the_file_alone(self):
        self.put("AGENTS.md", "@docs/a.md\n")
        self.put("docs/a.md", size=9)
        config = {"roles": {"lane": [{"name": "c", "kind": "file", "path": "AGENTS.md"}]}}
        self.assertEqual(len(self.roles(config)["lane"]["sources"]), 1)


class SkillsCase(CostCase):
    def test_a_skill_costs_its_name_and_description_not_its_body(self):
        self.put("sk/one/SKILL.md", "---\nname: one\ndescription: Does one thing.\n---\n" + "body " * 500)
        self.put("sk/two/SKILL.md", "---\nname: two\ndescription: >\n  Folded\n  text.\n---\nbody\n")
        self.put("sk/three/SKILL.md", "no front matter")
        config = {"roles": {"lane": [{"name": "skills", "kind": "skills", "glob": "sk/*/SKILL.md"}]}}
        lane = self.roles(config)["lane"]
        listing = "- one: Does one thing.\n- three: \n- two: Folded text.\n"
        self.assertEqual(lane["total"]["bytes"], len(listing))
        self.assertEqual(lane["sources"][0]["name"], "skills (3 skills)")

    def test_a_glob_that_matches_nothing_is_unread(self):
        config = {"roles": {"lane": [{"name": "skills", "kind": "skills", "glob": "none/*/SKILL.md"}]}}
        self.assertEqual(self.run_cost(config)[0], 1)
        self.assertIsNone(self.roles(config)["lane"]["sources"][0]["bytes"])


class RulesCase(CostCase):
    def test_only_a_rule_without_paths_loads_at_start(self):
        self.put("r/always.md", size=50)
        self.put("r/scoped.md", "---\npaths:\n  - 'src/**'\n---\n" + "x" * 500)
        config = {"roles": {"lane": [{"name": "rules", "kind": "rules", "glob": "r/*.md"}]}}
        lane = self.roles(config)["lane"]
        self.assertEqual(lane["total"]["bytes"], 50)
        self.assertEqual(lane["sources"][0]["name"], "rules (1 of 2 load at start, the rest are path-scoped)")

    def test_a_glob_that_matches_nothing_is_unread(self):
        config = {"roles": {"lane": [{"name": "rules", "kind": "rules", "glob": "none/*.md"}]}}
        self.assertEqual(self.run_cost(config)[0], 1)


class CommandCase(CostCase):
    def test_a_command_costs_its_stdout_and_a_failure_is_unread(self):
        py = sys.executable
        good = {"name": "hook", "kind": "command", "argv": [py, "-c", "import sys; sys.stdout.write('x' * 100)"]}
        bad = {"name": "bad", "kind": "command", "argv": [py, "-c", "raise SystemExit(3)"]}
        missing = {"name": "missing", "kind": "command", "argv": ["no-such-program-context-cost"]}
        slow = {"name": "slow", "kind": "command", "argv": [py, "-c", "import time; time.sleep(5)"], "timeout": 0.2}
        sources = {s["name"]: s for s in self.roles({"roles": {"lane": [good, bad, missing, slow]}})["lane"]["sources"]}
        self.assertEqual(sources["hook"]["bytes"], 100)
        self.assertIn("exited 3", sources["bad"]["reason"])
        for name in ("bad", "missing", "slow"):
            self.assertIsNone(sources[name]["bytes"])


class ConfigCase(CostCase):
    def test_a_bad_config_exits_2_naming_the_fix(self):
        cases = [({}, "roles"), ({"roles": {"lane": [{"name": "a", "kind": "web"}]}}, "kind"),
                 ({"roles": {"lane": [{"name": "a", "kind": "file"}]}}, '"path"'),
                 ({"roles": {"lane": [{"name": "a", "kind": "command", "argv": []}]}}, '"argv"'),
                 ({"roles": {"lane": []}, "bytes_per_token": 0}, "bytes_per_token")]
        for config, word in cases:
            status, _, err = self.run_cost(config)
            self.assertEqual(status, 2, config)
            self.assertIn(word, err)

    def test_an_unknown_role_names_the_roles(self):
        status, _, err = self.run_cost({"roles": {"lane": []}}, "--role", "boss")
        self.assertEqual(status, 2)
        self.assertIn("lane", err)

    def test_role_picks_one_role(self):
        self.put("a.md", size=8)
        src = [{"name": "a", "kind": "file", "path": "a.md"}]
        self.assertEqual(list(self.roles({"roles": {"lane": src, "coordinator": src}}, "--role", "lane")), ["lane"])

    def test_the_project_block_is_the_default_config(self):
        self.put("a.md", size=8)
        projects = self.root / "projects.json"
        block = {"roles": {"lane": [{"name": "a", "kind": "file", "path": "a.md"}]}}
        projects.write_text(json.dumps({"projects": {"p": {"root": str(self.root), "context_cost": block}}}), encoding="utf-8")
        with mock.patch.dict(os.environ, {"LLMORCH_PROJECTS_FILE": str(projects)}):
            status, out, _ = call("context-cost", "--project", "p", "--json")
        self.assertEqual(status, 0)
        self.assertEqual(json.loads(out)["roles"]["lane"]["total"]["bytes"], 8)


if __name__ == "__main__":
    unittest.main()
