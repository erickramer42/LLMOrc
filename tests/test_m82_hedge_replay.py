"""Tests of M-82's no-model hedge replay on a small committed sample of M-72's records."""

import clean_env  # noqa: F401  # isort: skip
import contextlib
import copy
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from eval_harness import m82_hedge_replay as replay  # noqa: E402
from eval_harness.corpus import MANIFEST_V2, load_manifest  # noqa: E402

SAMPLE = REPO_ROOT / "docs" / "fixtures" / "m82_replay_sample.json"
LOADER, COALESCING = "loader_count_0b43261", "coalescing_e0c4c31"


class HedgeReplayTests(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        cls.manifest = load_manifest(MANIFEST_V2)

    def setUp(self):
        self.sample = json.loads(SAMPLE.read_text(encoding="utf-8"))

    def _run(self, sample=None):
        s = sample or self.sample
        sets = [("M-72", [(f"r{i}", r) for i, r in enumerate(s["records"])],
                 {"valid": s["valid"], "records": s["labels"]})]
        return replay.replay(sets, self.manifest)

    def test_the_sample_replays_as_recorded_with_recall_and_false_blockers_beside_stored(self):
        res = self._run()["M-72"]
        self.assertEqual(res["runs"], 4)
        self.assertEqual((res["demoted_valid"], res["demoted_false"]), (2, 1))
        self.assertEqual(res["words"], {"potentially": {"valid": 2, "false": 1}})
        self.assertEqual(res["agree"], {"both": 3, "replay_only": 0, "record_only": 0})
        self.assertEqual((res["valid_demoted_per_run"], res["false_demoted_per_run"]), (0.5, 0.25))
        self.assertAlmostEqual(res["valid_share_demoted"], 2 / 3)
        self.assertEqual(res["per_bug"][LOADER]["count_under_error"], (1, 2, 3))
        self.assertEqual(res["per_bug"][COALESCING]["decode_length_8"], (1, 1, 1))
        self.assertAlmostEqual(res["mean_recall_stored"], (1 / 3 + 1) / 4)
        self.assertAlmostEqual(res["mean_recall_check_off"], (2 / 3 + 1) / 4)
        self.assertEqual((res["false_blockers_per_run_stored"], res["false_blockers_per_run_check_off"]), (0.0, 0.25))

    def test_the_trigger_reads_the_pooled_valid_items_per_run(self):
        out = self._run()
        self.assertEqual(out["pooled"]["trigger"], {"line": 0.15, "reached": True})
        sample = copy.deepcopy(self.sample)
        for labels in sample["labels"].values():
            labels["labels"] = {k: ["other-fp"] if k.startswith("#h") else v for k, v in labels["labels"].items()}
        self.assertEqual(self._run(sample)["pooled"]["trigger"]["reached"], False)

    def test_a_stored_blocker_the_replay_demotes_counts_as_demoted_and_still_as_stored(self):
        base = self._run()["M-72"]
        sample = copy.deepcopy(self.sample)
        rec = sample["records"][3]["outputs"]["round_history"][0]
        rec["reviewer"]["blockers"][0] = "claim: decode may read 8 bytes; " + rec["reviewer"]["blockers"][0]
        res = self._run(sample)["M-72"]
        self.assertEqual(res["agree"]["replay_only"], 1)
        self.assertEqual(res["words"]["may"], {"valid": 1, "false": 0})
        self.assertEqual(res["demoted_valid"], base["demoted_valid"] + 1)
        self.assertEqual(res["per_bug"][COALESCING]["decode_length_8"], (1, 1, 1))
        self.assertAlmostEqual(res["mean_recall_stored"], base["mean_recall_stored"])
        self.assertEqual(res["false_blockers_per_run_stored"], base["false_blockers_per_run_stored"])

    def test_a_recorded_hedged_item_the_replay_keeps_stays_out_of_the_stored_figures(self):
        base = self._run()["M-72"]
        sample = copy.deepcopy(self.sample)
        for r in sample["records"]:
            reviewer = r["outputs"]["round_history"][0]["reviewer"]
            reviewer["questions"] = [q.replace("potentially ", "").replace("Potentially ", "")
                                     for q in reviewer["questions"]]
        res = self._run(sample)["M-72"]
        self.assertEqual(res["agree"], {"both": 0, "replay_only": 0, "record_only": 3})
        self.assertEqual((res["demoted_valid"], res["demoted_false"]), (0, 0))
        self.assertAlmostEqual(res["mean_recall_stored"], base["mean_recall_stored"])
        self.assertAlmostEqual(res["mean_recall_check_off"], base["mean_recall_check_off"])
        self.assertEqual(res["false_blockers_per_run_stored"], base["false_blockers_per_run_stored"])
        self.assertEqual(res["false_blockers_per_run_check_off"], base["false_blockers_per_run_check_off"])

    def test_missing_labels_are_named_and_left_out(self):
        sample = copy.deepcopy(self.sample)
        first = sample["records"][0]["metadata"]["debate_id"]
        sample["labels"][first] = {"labels": None}
        del sample["labels"][sample["records"][2]["metadata"]["debate_id"]]["labels"]["#h1"]
        sample["labels"]["round1_no_such_record"] = {"labels": {}}
        out = self._run(sample)
        res = out["M-72"]
        item = f"{sample['records'][2]['metadata']['debate_id']} #h1"
        self.assertEqual(res["runs"], 2)
        self.assertEqual(res["unlabeled_records"], [first])
        self.assertEqual(res["unlabeled_items"], [item])
        self.assertEqual(out["pooled"]["unlabeled_items"], [item])
        self.assertEqual(out["pooled"]["unlabeled_records"], [first])
        self.assertEqual(res["labels_without_record"], 1)
        self.assertEqual(res["per_bug"][LOADER]["count_under_error"][2], 1)
        self.assertEqual(res["demoted_valid"], 0)

    def test_the_command_line_reads_records_and_labels_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            for r in self.sample["records"]:
                Path(tmp, f"measurement_{r['metadata']['debate_id']}.json").write_text(json.dumps(r), encoding="utf-8")
            labels = Path(tmp, "labels.json")
            labels.write_text(json.dumps({"valid": self.sample["valid"], "records": self.sample["labels"]}),
                              encoding="utf-8")
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                code = replay.main(["--set", "M-72", str(Path(tmp, "measurement_*.json")), str(labels)])
        self.assertEqual(code, 0)
        self.assertIn("potentially 2/1", out.getvalue())
        self.assertIn("the 0.15 trigger is reached", out.getvalue())


if __name__ == "__main__":
    unittest.main()
