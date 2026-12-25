"""Tests of the step journal (ADR-0110): a replayed step makes no model call, and a changed input, a corrupt line or a lost record reruns it."""

import clean_env  # noqa: F401  # isort: skip
import contextlib
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from eval_harness import common  # noqa: E402
from llmorch import config, hosted_check, step_journal  # noqa: E402
from support import QUOTED_DIFF  # noqa: E402
from test_hosted_check import BLOCKER, Runner, cli  # noqa: E402


class FakeMeasure:
    """A measurement that writes a record file and counts its calls."""

    def __init__(self, folder: Path, failures=None):
        self.folder, self.calls, self.failures = folder, 0, failures or []

    def __call__(self, proposal, code_diff, code_context, header_artifact=False, **kw):
        self.calls += 1
        path = self.folder / f"record_{self.calls}_{len(proposal)}.json"
        path.write_text(json.dumps({"n": self.calls}), encoding="utf-8")
        return {"record_path": str(path), "blockers": 1, "attempts": 1,
                "agent_failures": list(self.failures)}


def collect(measure, journal, proposal="p", diff="d", runs=3, **kw):
    with contextlib.redirect_stdout(io.StringIO()) as out:
        common.collect(measure, lambda r: "s", "m", proposal, diff, "", False, runs,
                       journal=journal, **kw)
    return out.getvalue()


class SampleReplayTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.path = self.dir / "journal.jsonl"
        self.measure = FakeMeasure(self.dir)

    def journal(self):
        return step_journal.Journal(self.path)

    def test_a_rerun_replays_finished_samples_and_samples_only_the_rest(self):
        collect(self.measure, self.journal(), runs=2)
        self.assertEqual(self.measure.calls, 2)
        out = collect(self.measure, self.journal(), runs=3)
        self.assertEqual(self.measure.calls, 3)
        self.assertEqual(out.count("replayed"), 2)

    def test_no_journal_samples_every_time(self):
        collect(self.measure, None, runs=2)
        collect(self.measure, None, runs=2)
        self.assertEqual(self.measure.calls, 4)

    def test_nothing_is_replayed_across_a_prompt_model_or_input_change(self):
        collect(self.measure, self.journal(), runs=1)
        cases = [
            ("PROMPT_VERSION", lambda: mock.patch("llmorch.reviewer_prompt.PROMPT_VERSION", "v-next")),
            ("JUDGE_VERSION", lambda: mock.patch.object(common, "JUDGE_VERSION", "j-next")),
            ("model", lambda: mock.patch.dict(config.MODELS, {"code_reviewer": "other:7b"})),
            ("NUM_CTX", lambda: mock.patch.object(config, "NUM_CTX", config.NUM_CTX + 1)),
        ]
        before = self.measure.calls
        for name, patch in cases:
            with self.subTest(name), patch():
                collect(self.measure, self.journal(), runs=1)
                before += 1
                self.assertEqual(self.measure.calls, before)
        for name, kw in (("proposal", {"proposal": "p2"}), ("diff", {"diff": "d2"})):
            with self.subTest(name):
                collect(self.measure, self.journal(), runs=1, **kw)
                before += 1
                self.assertEqual(self.measure.calls, before)

    def test_a_corrupt_or_partial_line_reruns_its_step_and_keeps_the_rest(self):
        collect(self.measure, self.journal(), runs=2)
        lines = [ln for ln in self.path.read_text(encoding="utf-8").splitlines() if ln]
        damaged = json.loads(lines[0])
        damaged["value"]["res"]["blockers"] = 99
        self.path.write_text("\n".join([json.dumps(damaged), lines[1][:-9]]) + "\n", encoding="utf-8")
        journal = self.journal()
        self.assertEqual(journal.skipped, 2)
        collect(self.measure, journal, runs=2)
        self.assertEqual(self.measure.calls, 4)

    def test_a_cut_off_write_does_not_spoil_the_next_line(self):
        collect(self.measure, self.journal(), runs=1)
        with open(self.path, "a", encoding="utf-8") as f:
            f.write('{"name": "sample", "ke')
        collect(self.measure, self.journal(), runs=2)
        out = collect(self.measure, self.journal(), runs=2)
        self.assertEqual(out.count("replayed"), 2)
        self.assertEqual(self.measure.calls, 2)

    def test_a_lost_or_changed_record_reruns_the_sample(self):
        collect(self.measure, self.journal(), runs=2)
        first = sorted(self.dir.glob("record_*.json"))
        first[0].unlink()
        first[1].write_text("{}", encoding="utf-8")
        collect(self.measure, self.journal(), runs=2)
        self.assertEqual(self.measure.calls, 4)

    def test_a_failed_sample_is_not_kept(self):
        failing = FakeMeasure(self.dir, failures=["reviewer: request failed"])
        with self.assertRaises(SystemExit):
            collect(failing, self.journal(), runs=1)
        self.assertEqual(self.journal().entries, {})
        collect(self.measure, self.journal(), runs=1)
        self.assertEqual(self.measure.calls, 1)


class HostedRowReplayTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "hosted.jsonl"

    def checker(self, *replies):
        self.runner = Runner(*replies)
        return hosted_check.Checker(runner=self.runner, journal=step_journal.Journal(self.path))

    def test_a_decided_row_is_replayed_by_a_new_run_with_no_call_and_no_spend(self):
        first = self.checker(cli("refuted")).check(BLOCKER, QUOTED_DIFF, "")
        self.assertEqual(len(self.runner.calls), 1)
        again = self.checker()
        row = again.check(BLOCKER, QUOTED_DIFF, "")
        self.assertEqual((row["verdict"], row["demoted"], row["replayed"], row["calls"], row["cost_usd"]),
                         (first["verdict"], False, True, 0, 0.0))
        self.assertEqual(self.runner.calls, [])
        self.assertEqual(again.spent, 0.0)

    def test_a_changed_command_prompt_diff_or_finding_is_checked_again(self):
        self.checker(cli("supported")).check(BLOCKER, QUOTED_DIFF, "")
        cases = [
            ("command", BLOCKER, QUOTED_DIFF, "", mock.patch.object(config, "HOSTED_CHECK_COMMAND", ["other-model"])),
            ("version", BLOCKER, QUOTED_DIFF, "", mock.patch.object(hosted_check, "HOSTED_CHECK_VERSION", "hc-next")),
            ("diff", BLOCKER, QUOTED_DIFF + "\n+ more", "", mock.patch.object(config, "NUM_CTX", config.NUM_CTX)),
            ("pack", BLOCKER, QUOTED_DIFF, "other pack", mock.patch.object(config, "NUM_CTX", config.NUM_CTX)),
            ("finding", BLOCKER + " again", QUOTED_DIFF, "", mock.patch.object(config, "NUM_CTX", config.NUM_CTX)),
        ]
        for name, text, diff, pack, patch in cases:
            with self.subTest(name), patch:
                checker = self.checker(cli("supported"))
                row = checker.check(text, diff, pack)
                self.assertNotIn("replayed", row)
                self.assertEqual(len(self.runner.calls), 1)

    def test_an_undecided_row_is_never_kept(self):
        garbled = {"result": "I could not decide.", "total_cost_usd": 0.01, "is_error": False,
                   "subtype": "success"}
        row = self.checker(garbled, garbled).check(BLOCKER, QUOTED_DIFF, "")
        self.assertEqual(row["verdict"], "failed")
        self.assertEqual(step_journal.Journal(self.path).entries, {})
        self.checker(cli("supported")).check(BLOCKER, QUOTED_DIFF, "")
        self.assertEqual(len(self.runner.calls), 1)

    def test_a_row_edited_on_disk_is_not_replayed(self):
        self.checker(cli("supported")).check(BLOCKER, QUOTED_DIFF, "")
        row = json.loads(self.path.read_text(encoding="utf-8").strip())
        row["value"]["verdict"], row["value"]["demoted"] = "refuted", True
        self.path.write_text(json.dumps(row) + "\n", encoding="utf-8")
        checker = self.checker(cli("supported"))
        self.assertEqual(checker.check(BLOCKER, QUOTED_DIFF, "")["verdict"], "supported")
        self.assertEqual(len(self.runner.calls), 1)


if __name__ == "__main__":
    unittest.main()
