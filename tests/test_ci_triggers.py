"""CI runs once per push to a pull request branch: the push trigger names the trunk branches only."""

import clean_env  # noqa: F401  # isort: skip
import re
import unittest
from pathlib import Path

WORKFLOWS = Path(__file__).resolve().parent.parent / ".github" / "workflows"


class CiTriggers(unittest.TestCase):
    def test_push_runs_only_on_the_trunk_branches_and_pull_requests_cover_the_rest(self):
        text = (WORKFLOWS / "ci.yml").read_text(encoding="utf-8")
        block = re.search(r"^on:\r?\n((?:[ \t]+.*\n|\r?\n)+)", text, re.M)
        self.assertIsNotNone(block, "ci.yml needs a block-form on: with push and pull_request keys, so a branch list fits")
        keys = re.findall(r"^  (\w+):", block.group(1), re.M)
        self.assertEqual(keys, ["push", "pull_request"])
        branches = re.search(r"push:\s+branches:\s*\[([^\]]*)\]", block.group(1))
        self.assertIsNotNone(branches, "push needs branches: [dev, main]: a bare push trigger runs CI twice on a pull request branch")
        self.assertEqual(sorted(x.strip() for x in branches.group(1).split(",")), ["dev", "main"])

    def test_pr_text_runs_on_pull_requests_only(self):
        text = (WORKFLOWS / "pr-text.yml").read_text(encoding="utf-8")
        block = re.search(r"^on:\r?\n((?:[ \t]+.*\n|\r?\n)+)", text, re.M)
        self.assertIsNotNone(block, "pr-text.yml needs a block-form on: so its trigger keys can be read")
        self.assertEqual(re.findall(r"^  (\w+):", block.group(1), re.M), ["pull_request"])


if __name__ == "__main__":
    unittest.main()
