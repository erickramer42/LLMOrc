"""Tests of the llmorch profile: its layers, its drafts and the X13 pilot fixtures' round-1 requests."""

import clean_env  # noqa: F401  # isort: skip
import contextlib
import io
import json
import sys
import unittest
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
for p in (REPO_ROOT, REPO_ROOT / "tests"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from eval_harness import common, corpus  # noqa: E402
from llmorch import debate, profiles  # noqa: E402
from plugin.hooks import deny_commands  # noqa: E402

FOLDER = REPO_ROOT / "profiles" / "llmorch"
MANIFEST = REPO_ROOT / "docs" / "fixtures" / "corpus_llmorc.json"
PILOT = ("checks_rerun_0ddc342", "check_name_key_3567775", "job_finish_race_f0ffa5a",
         "audit_after_response_b137430", "escape_window_a7b04a3")
PILOT_BUGS = ("check_runs_stale_counted", "fix_base_latest_posted", "check_runs_name_collision",
              "finish_visible_before_metrics", "refusal_logged_after_response",
              "window_start_by_commit_time")


class LlmorchProfileTests(unittest.TestCase):
    def setUp(self):
        self.profile = profiles.load(FOLDER)

    def test_loads_without_drafts_and_keeps_the_output_rules_of_the_toy(self):
        toy = profiles.load(REPO_ROOT / "profiles" / "toy")
        self.assertEqual(self.profile.name, "llmorch")
        self.assertEqual(self.profile.index, "python")
        for key in ("reviewer", "engineer"):
            marker = "OUTPUT TAXONOMY" if key == "reviewer" else "OUTPUT AS VALID JSON ONLY:"
            text = getattr(self.profile, key)
            self.assertEqual(text[text.index(marker):],
                             getattr(toy, key)[getattr(toy, key).index(marker):], key)

    def test_each_module_boundary_is_its_own_layer(self):
        for path, layer in (("debate.py", "core"), ("adjudication.py", "core"),
                            ("tasks/pr_review.py", "tasks"), ("mcp_server/jobs.py", "mcp_server"),
                            ("agent_tools/precheck_hook.py", "agent_tools"),
                            ("eval_harness/corpus.py", "eval_harness"),
                            ("scripts/approve_at_green.py", "scripts"),
                            ("tests/test_corpus.py", "tests"), ("tests_mcp/test_guard.py", "tests_mcp"),
                            ("examples/toy/lib/stats.py", "examples"), ("docs/a.md", "unknown"),
                            ("", "unknown")):
            self.assertEqual(self.profile.layer_of(path).name, layer, path)

    def test_every_fixture_index_names_a_layer_for_each_file(self):
        known = {x.name for x in self.profile.layers} | {"meta"}
        for f in corpus.load_manifest(MANIFEST)["fixtures"]:
            index = json.loads(f["index_path"].read_text(encoding="utf-8"))
            self.assertEqual({e["layer"] for e in index["files"]} - known, set(), f["id"])
            for e in index["files"]:
                if e["layer"] != "meta":
                    self.assertEqual(e["layer"], self.profile.layer_of(e["path"]).name, e["path"])


class PilotRequestTests(unittest.TestCase):
    def setUp(self):
        self.profile = profiles.load(FOLDER)
        self.fixtures = {f["id"]: f for f in corpus.load_manifest(MANIFEST)["fixtures"]}

    def test_the_pilot_fixtures_hold_the_six_clear_bugs(self):
        clear = [b["id"] for f in self.fixtures.values() for b in f["known_bugs"]
                 if b["visible"] == "clear"]
        self.assertEqual(sorted(clear), sorted(PILOT_BUGS))
        held = [b["id"] for i in PILOT for b in self.fixtures[i]["known_bugs"]]
        self.assertEqual(sorted(held), sorted(PILOT_BUGS))

    def test_each_round_one_request_fits_the_input_limit_with_its_pack_and_layer_note(self):
        for fixture_id in PILOT:
            f = self.fixtures[fixture_id]
            diff = common.read_input(str(f["diff_path"]))
            setup = debate._prepare(diff, "", False, str(f["index_path"]), self.profile)
            check = debate._input_check(setup, f["proposal"], diff, "")
            self.assertIsNone(check["verdict"], fixture_id)
            self.assertLess(check["estimated_tokens"], check["token_limit"], fixture_id)
            self.assertIsNone(setup.pack_report.get("error"), fixture_id)
            self.assertEqual(debate._base_mismatch(setup.pack_report), [], fixture_id)
            self.assertNotEqual(setup.layer, "unknown", fixture_id)
            self.assertIn(setup.layer_note, setup.static_section, fixture_id)
            self.assertTrue(setup.reviewer_prompt.startswith(self.profile.reviewer), fixture_id)


class CorpusProfileOptionTests(unittest.TestCase):
    def corpus_main(self, *argv):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            corpus.main(["--manifest", str(MANIFEST), "--profile", str(FOLDER), *argv])
        return out.getvalue()

    def test_list_names_each_fixture_layer_from_the_profile(self):
        text = self.corpus_main("list")
        self.assertNotIn("unknown", text)
        for layer in ("tasks", "mcp_server", "scripts", "agent_tools"):
            self.assertIn(layer, text)

    def test_run_hands_the_profile_and_the_fixture_index_to_each_sample(self):
        calls = []

        def measure(proposal, code_diff, code_context, header_artifact, **kw):
            calls.append(kw)
            return {"record_path": "r.json", "blockers": 0, "attempts": 1}

        with mock.patch.object(corpus, "run_round1_review", measure),                 mock.patch.object(corpus, "live_run", contextlib.nullcontext):
            self.corpus_main("run", "--fixture", PILOT[0], "--runs", "2")
        self.assertEqual([c["profile"].name for c in calls], ["llmorch", "llmorch"])
        self.assertEqual({c["corpus_manifest"] for c in calls},
                         {"docs/fixtures/corpus_llmorc.json"})

    def test_a_folder_that_is_no_profile_is_a_usage_error(self):
        with self.assertRaises(SystemExit) as raised, contextlib.redirect_stderr(io.StringIO()):
            corpus.main(["--manifest", str(MANIFEST), "--profile", str(REPO_ROOT / "docs"), "list"])
        self.assertEqual(raised.exception.code, 2)


class DispatchDenyNoVerifyTests(unittest.TestCase):
    """A dispatcher job can never skip the commit hooks under a spelling git accepts."""

    RULE = "job-no-no-verify"

    @classmethod
    def setUpClass(cls):
        cls.rules = deny_commands.load_rules(FOLDER / "dispatch-deny.json")

    def hit(self, tool, command):
        return self.RULE in [r.id for r in deny_commands.hits(self.rules, {"tool_name": tool, "tool_input": {"command": command}})]

    def test_every_spelling_of_the_hook_skip_is_denied(self):
        for command in [
            "git commit --no-verify -m x", "git commit --no-verif -m x", "git commit --no-veri -m x",
            "git commit --no-ver -m x", "git commit --no-ve -m x", "git commit --no-v -m x",
            "git push --no-verify origin dispatch/x", "git push --no-v origin dispatch/x",
            "git merge --no-ve topic", "git commit -m x --no-veri",
            "git commit -n -m x", "git commit -nm x", "git commit -m x -n", "git commit -an -m x",
            "git commit -anm x", "git commit --amend -n --no-edit",
            "git -C ../w commit -n -m x", "git -c user.name=a commit -n -m x", "git --no-pager commit -n -m x",
            "cd w && git commit -n -m x", "git add . && git commit --no-v -m x",
        ]:
            for tool in ("Bash", "PowerShell"):
                with self.subTest(command=command, tool=tool):
                    self.assertTrue(self.hit(tool, command))

    def test_ordinary_git_commands_pass(self):
        for command in [
            "git commit -m x", "git commit -am x", "git commit --amend --no-edit", "git commit --no-gpg-sign -m x",
            "git commit --no-signoff -m x", "git commit -m 'no-verify is banned'", "git commit -m 'why --no-verify fails'",
            "git push -n origin dispatch/x", "git push --dry-run origin dispatch/x", "git log -n 3", "git log --no-merges",
            "git diff --no-index a b", "git status\necho --no-verify", "git status; git log -n 2", "echo -n hi",
        ]:
            with self.subTest(command=command):
                self.assertFalse(self.hit("Bash", command))


if __name__ == "__main__":
    unittest.main()
