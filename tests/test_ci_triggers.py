"""The workflows' triggers: CI once per push to a pull request branch, macOS in its own workflow and in CI only on the way to main, Windows in its own workflow for the dispatcher, one path rule, and the rerun workflow's narrow token."""

import clean_env  # noqa: F401  # isort: skip
import os
import re
import subprocess
import tempfile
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

    def test_push_runs_get_a_group_per_sha_and_only_pull_request_runs_cancel(self):
        text = (WORKFLOWS / "ci.yml").read_text(encoding="utf-8")
        group = re.search(r"^  group: (.*)$", text, re.M)
        self.assertIsNotNone(group)
        self.assertIn("github.event_name == 'push' && github.sha", group.group(1))
        self.assertIn("github.ref", group.group(1))
        self.assertIn("cancel-in-progress: ${{ github.event_name == 'pull_request' }}", text)

    def test_macos_runs_in_its_own_workflow_and_in_ci_only_on_the_way_to_main(self):
        ci = (WORKFLOWS / "ci.yml").read_text(encoding="utf-8")
        self.assertNotIn("macos-latest", ci)
        self.assertNotIn("schedule:", ci)
        self.assertNotIn("'schedule'", ci)
        macos = re.search(r"^  macos:\n((?:    .*\n)+)", ci, re.M)
        self.assertIsNotNone(macos, "ci.yml needs the macos job that calls macos.yml on the way to main")
        self.assertIn("if: github.base_ref == 'main' || (github.event_name == 'push' && github.ref == 'refs/heads/main')",
                      macos.group(1))
        self.assertIn("uses: ./.github/workflows/macos.yml", macos.group(1))
        needs = re.search(r"^  ci-ok:\n    needs: \[([^\]]*)\]", ci, re.M)
        self.assertIn("macos", [x.strip() for x in needs.group(1).split(",")])
        text = (WORKFLOWS / "macos.yml").read_text(encoding="utf-8")
        self.assertTrue(text.startswith("name: macOS\n"))
        block = re.search(r"^on:\r?\n((?:[ \t]+.*\n|\r?\n)+)", text, re.M)
        self.assertEqual(re.findall(r"^  (\w+):", block.group(1), re.M),
                         ["push", "schedule", "workflow_dispatch", "workflow_call"])
        self.assertRegex(block.group(1), r"push:\s+branches: \[dev\]\n")
        self.assertRegex(block.group(1), r"schedule:\s+- cron: '17 3 \* \* \*'")
        self.assertIn("ref: ${{ github.event_name == 'schedule' && 'dev' || github.sha }}", text)
        self.assertIn('if [ "$EVENT" = push ] && [ "$REF" = refs/heads/dev ]; then\n            sh scripts/ci_changes.sh\n'
                      '          else\n            echo "portability=true" >> "$GITHUB_OUTPUT"', text)
        self.assertIn("  core-macos:\n    needs: changes\n    if: needs.changes.outputs.portability == 'true'\n", text)
        self.assertIn("group: macos-${{ github.event_name == 'push' && github.ref == 'refs/heads/dev' && 'dev' "
                      "|| github.run_id }}\n      cancel-in-progress: true", text)

    def test_windows_runs_the_dispatcher_tests_nightly_and_on_dev_pushes_to_dispatcher_paths_only(self):
        ci = (WORKFLOWS / "ci.yml").read_text(encoding="utf-8")
        self.assertEqual(re.findall(r"^.*windows.*$", ci, re.M), ["        os: [ubuntu-latest, windows-latest]"])
        self.assertIn("  package-install:\n    needs: package\n    strategy:\n      fail-fast: false\n      matrix:\n"
                      "        os: [ubuntu-latest, windows-latest]\n", ci)
        text = (WORKFLOWS / "windows.yml").read_text(encoding="utf-8")
        self.assertTrue(text.startswith("name: Windows\n"))
        block = re.search(r"^on:\r?\n((?:[ \t]+.*\n|\r?\n)+)", text, re.M)
        self.assertEqual(re.findall(r"^  (\w+):", block.group(1), re.M), ["push", "pull_request", "schedule", "workflow_dispatch"])
        self.assertRegex(block.group(1), r"push:\s+branches: \[dev\]\n\s+paths:\n")
        for path in ("tasks/**", "tests/test_dispatch*.py", "tests/dispatch_*.py", ".github/workflows/windows.yml"):
            self.assertIn(f"- '{path}'", block.group(1))
        pull = re.search(r"pull_request:\n    paths:\n((?:      - .*\n)+)", block.group(1)).group(1)
        self.assertEqual(re.findall(r"- '(.*)'", pull), [".github/workflows/windows.yml", "scripts/clean_install_check.sh", "README.md",
                                                         "examples/**", "plugin/**"])
        self.assertRegex(block.group(1), r"schedule:\s+- cron: '\d+ \d+ \* \* \*'")
        self.assertIn("runs-on: windows-latest", text)
        self.assertIn("ref: ${{ github.event_name == 'schedule' && 'dev' || github.sha }}", text)
        self.assertIn('python -m unittest discover -s tests -p "test_dispatch*.py" -v', text)
        self.assertIn('-v 2>&1 | tee "$RUNNER_TEMP/dispatch-tests.log"\n          rc=${PIPESTATUS[0]}', text)
        job_limit, install_limit, step_limit = (int(m) for m in re.findall(r"timeout-minutes: (\d+)", text))
        self.assertLess(step_limit, job_limit)
        self.assertLessEqual(install_limit, 5)
        self.assertIn("grep -E '^(FAIL|ERROR): '", text)
        self.assertIn('echo "::error::$line"', text)
        self.assertIn("exit $rc", text)
        self.assertIn("each red test named in an error line\n        if: github.event_name != 'pull_request'\n", text)

    def test_ci_and_macos_run_one_path_rule(self):
        for name in ("ci.yml", "macos.yml"):
            text = (WORKFLOWS / name).read_text(encoding="utf-8")
            self.assertEqual(text.count("sh scripts/ci_changes.sh"), 1, name)
            self.assertNotIn("agent_tools/schedule_os.py", text, name)
        rule = (WORKFLOWS.parent.parent / "scripts" / "ci_changes.sh").read_text(encoding="utf-8")
        self.assertIn("agent_tools/schedule_os.py|", rule)
        self.assertNotIn("schedule ]", rule)

    def test_the_path_rule_flags_portability_only_for_the_listed_paths(self):
        script = WORKFLOWS.parent.parent / "scripts" / "ci_changes.sh"
        cases = [("tasks/plain.py", "x = 1\n", "code=true\nimage=false\ndashboard=false\nportability=false"),
                 ("tasks/plain.py", "import sys\nx = sys.platform\n", "portability=true"),
                 ("tasks/dispatch_push_guard.py", "x = 1\n", "portability=true"),
                 ("docs/usage.md", "a\n", "code=false\nimage=false\ndashboard=false\nportability=false"),
                 ("README.md", "a\n", "code=true\nimage=false\ndashboard=false\nportability=false"),
                 (".github/workflows/x.yml", "a: 1\n", "code=true\nimage=true\ndashboard=true\nportability=true")]
        for path, body, want in cases:
            with self.subTest(path=path, body=body), tempfile.TemporaryDirectory() as tmp:
                git = ["git", "-C", tmp, "-c", "user.email=ci@example.invalid", "-c", "user.name=ci"]
                subprocess.run(git[:3] + ["init", "-q"], check=True)
                Path(tmp, "README.md").write_text("r\n", encoding="utf-8")
                subprocess.run(git + ["add", "-A"], check=True)
                subprocess.run(git + ["commit", "-qm", "a"], check=True)
                base = subprocess.run(git + ["rev-parse", "HEAD"], check=True, capture_output=True,
                                      text=True).stdout.strip()
                Path(tmp, path).parent.mkdir(parents=True, exist_ok=True)
                Path(tmp, path).write_text(body, encoding="utf-8")
                subprocess.run(git + ["add", "-A"], check=True)
                subprocess.run(git + ["commit", "-qm", "b"], check=True)
                out = Path(tmp, "out.txt")
                env = dict(os.environ, EVENT="pull_request", REF="refs/pull/1/merge", BASE=base,
                           GITHUB_OUTPUT=str(out))
                subprocess.run(["sh", str(script)], cwd=tmp, env=env, check=True, capture_output=True)
                self.assertIn(want, out.read_text(encoding="utf-8").replace("\r\n", "\n"))

    def test_the_rerun_workflow_writes_actions_on_its_job_alone_and_checks_out_no_pull_request_code(self):
        text = (WORKFLOWS / "rerun-no-runner.yml").read_text(encoding="utf-8")
        self.assertIn("  workflow_run:\n    workflows: [CI, macOS]\n    types: [completed]\n", text)
        self.assertIn("\npermissions: {}\n", text)
        self.assertEqual(text.count("actions: write"), 1)
        self.assertIn("    permissions:\n      actions: write\n      contents: read\n", text)
        self.assertNotIn("ref:", text)
        self.assertNotIn("head_sha", text)
        self.assertIn("persist-credentials: false", text)
        self.assertIn("run: python3 -m tasks.no_runner", text)

    def test_the_release_arm_reads_core_macos_through_the_carry_rule_and_may_ask_for_a_run(self):
        text = (WORKFLOWS / "release-pr.yml").read_text(encoding="utf-8")
        self.assertIn('elif ! mac=$(python scripts/release_macos.py "${{ github.repository }}" "$sha"); then\n'
                      '            reason="$mac"\n', text)
        self.assertNotIn("core-macos", text)
        self.assertIn("permissions:\n  actions: write\n", text)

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
