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
        self.assertEqual(keys, ["push", "pull_request", "schedule"])
        self.assertRegex(block.group(1), r"schedule:\s+- cron: '17 3 \* \* \*'")
        self.assertIn('if [ "$EVENT" = schedule ]; then', text)
        self.assertIn(
            "printf 'code=false\\nimage=false\\ndashboard=false\\nportability=true\\n'", text
        )
        self.assertIn("github.event_name == 'schedule' || needs.changes.outputs.portability == 'true'", text)
        branches = re.search(r"push:\s+branches:\s*\[([^\]]*)\]", block.group(1))
        self.assertIsNotNone(branches, "push needs branches: [dev, main]: a bare push trigger runs CI twice on a pull request branch")
        self.assertEqual(sorted(x.strip() for x in branches.group(1).split(",")), ["dev", "main"])

    def test_push_runs_get_a_group_per_sha_and_only_pull_request_runs_cancel(self):
        text = (WORKFLOWS / "ci.yml").read_text(encoding="utf-8")
        group = re.search(r"^  group: (.*)$", text, re.M)
        self.assertIsNotNone(group)
        self.assertIn("github.event_name == 'push' && github.sha", group.group(1))
        self.assertIn("github.ref", group.group(1))
        self.assertIn("cancel-in-progress: ${{ github.event_name == 'pull_request' }}", text)

    def test_pr_text_runs_on_pull_requests_only(self):
        text = (WORKFLOWS / "pr-text.yml").read_text(encoding="utf-8")
        block = re.search(r"^on:\r?\n((?:[ \t]+.*\n|\r?\n)+)", text, re.M)
        self.assertIsNotNone(block, "pr-text.yml needs a block-form on: so its trigger keys can be read")
        self.assertEqual(re.findall(r"^  (\w+):", block.group(1), re.M), ["pull_request"])

    def test_ci_reads_the_commit_messages_and_the_added_markdown_and_runs_the_base_comment_check(self):
        text = (WORKFLOWS / "pr-text.yml").read_text(encoding="utf-8")
        self.assertIn('prose-check --range "$BASE..$HEAD_SHA" --strict', text)
        ci = (WORKFLOWS / "ci.yml").read_text(encoding="utf-8")
        self.assertIn('prose-check --lines "$BASE..HEAD" --docs-only', ci)
        self.assertIn('git show "$BASE:scripts/comment_check.py" > scripts/comment_check.py', ci)
        self.assertLess(ci.index("git show"), ci.index('python scripts/comment_check.py check "$BASE" HEAD'))


if __name__ == "__main__":
    unittest.main()
