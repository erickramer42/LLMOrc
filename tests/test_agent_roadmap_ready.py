"""agent_tools roadmap ready and release, and followups reading a roadmap file's open items."""

import clean_env  # noqa: F401  # isort: skip
import json
import sys
import unittest
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from agent_tools import followups, roadmap  # noqa: E402
from tests.test_agent_roadmap import RoadmapCase, item  # noqa: E402


class ReadyTests(RoadmapCase):
    def test_ready_sets_the_tag_list_shows_it_and_clear_takes_it_off(self):
        status, out, _ = self.run_cmd("ready", "one", "sonnet   low area=docs", "--coordinator")
        self.assertEqual((status, out.strip()), (0, "one: ready sonnet low area=docs"))
        self.assertEqual(self.by_id()["one"]["ready"], "sonnet low area=docs")
        self.assertIn("ready: sonnet low area=docs", self.run_cmd("list")[1].splitlines()[0])
        self.assertEqual(self.run_cmd("check")[0], 0)
        status, out, _ = self.run_cmd("ready", "one", "--clear", "--coordinator", "--why", "replaced by another item")
        self.assertEqual((status, out.strip(), "ready" in self.by_id()["one"]), (0, "one: not queued (replaced by another item)", False))
        self.assertEqual(self.run_cmd("check")[0], 0)

    def merged(self, count, fault=None, model="sonnet", effort="low", cost=0.5):
        return [{"item": f"j{n}", "round": 0, "state": "merged", "kind": "task", "area": "ui", "text": "Title one", "model": model,
                 "effort": effort, "cost": cost + n, "fault": fault} for n in range(count)]

    def test_a_tag_with_no_model_takes_the_suggestion_with_its_basis(self):
        with mock.patch.object(roadmap, "history", return_value=self.merged(3)):
            status, out, _ = self.run_cmd("ready", "one", "area=ui", "--coordinator")
        self.assertEqual(status, 0)
        self.assertEqual(self.by_id()["one"]["ready"], "sonnet low area=ui")
        self.assertEqual(out.splitlines()[1],
                         "suggestion applied (no model in the tag): sonnet low: cheapest clean pair in short jobs in area ui: 3 clean merges, median $1.50")

    def fixes(self, rounds, cost=0.25):
        return [{"item": f"j{n}", "round": r, "state": "merged" if r == rounds else "ended", "kind": "fix", "area": "ui",
                 "text": "Title one", "model": "sonnet", "effort": "low", "cost": cost, "fault": None}
                for n in range(3) for r in range(1, rounds + 1)]

    def test_a_tag_with_no_model_finds_the_area_from_the_items_roadmap_tags(self):
        self.save([item("one", 1, tags=["ui"]), item("two", 2, tags=["other"])])
        with mock.patch.object(roadmap, "history", return_value=self.merged(3)):
            status, out, _ = self.run_cmd("ready", "one", "slug=one-ui", "--coordinator")
            self.assertEqual((status, self.by_id()["one"]["ready"]), (0, "sonnet low slug=one-ui area=ui"))
            self.assertIn("in area ui", out)
            self.assertEqual(self.run_cmd("ready", "two", "slug=two-x", "--coordinator")[0], 1)

    def test_a_job_with_more_than_one_fix_round_is_not_clean_and_fix_rounds_count_in_the_cost(self):
        with mock.patch.object(roadmap, "history", return_value=self.merged(3) + self.fixes(2)):
            self.assertEqual(self.run_cmd("ready", "one", "area=ui", "--coordinator")[0], 1)
        records = [dict(r, state="ended") for r in self.merged(3)] + self.fixes(1)
        with mock.patch.object(roadmap, "history", return_value=records):
            status, out, _ = self.run_cmd("ready", "one", "area=ui", "--coordinator")
        self.assertEqual(status, 0)
        self.assertIn("at most 1 fix round, median $1.75 with fix rounds", out)

    def test_a_tag_with_no_model_is_refused_without_three_jobs_free_of_faults(self):
        for name, records in {"two jobs": self.merged(2), "faulted and no cost": [dict(r, cost=0.0) for r in self.merged(3, fault="lost")], "none": []}.items():
            with self.subTest(name), mock.patch.object(roadmap, "history", return_value=records):
                status, _, err = self.run_cmd("ready", "one", "area=ui", "--coordinator")
                self.assertEqual(status, 1)
                self.assertIn("names no model", err)
                self.assertIn("clean merges of one pair with a recorded cost", err)
                self.assertNotIn("ready", self.by_id()["one"])

    def test_a_costlier_hand_tag_gets_the_suggestion_beside_it_and_stands(self):
        with mock.patch.object(roadmap, "history", return_value=self.merged(3)):
            status, out, _ = self.run_cmd("ready", "one", "opus high area=ui", "--coordinator")
            self.assertEqual(status, 0)
            self.assertEqual(self.by_id()["one"]["ready"], "opus high area=ui")
            self.assertEqual(out.splitlines()[1],
                             "suggestion (the tag stands): sonnet low: cheapest clean pair in short jobs in area ui: 3 clean merges, median $1.50")
            _, cheaper, _ = self.run_cmd("ready", "one", "haiku low area=ui", "--coordinator")
            self.assertEqual(len(cheaper.splitlines()), 1)

    def test_a_safety_tag_keeps_the_most_used_pair_not_the_cheapest(self):
        self.save([item("one", 1, detail="Design intent: the gate stays shut.")])
        records = self.merged(4, model="opus", effort="high", cost=5) + [dict(r, item=f"c{r['item']}") for r in self.merged(3)]
        for tag, want in (("area=ui", "sonnet low area=ui"), ("safety area=ui", "opus high safety area=ui")):
            with self.subTest(tag), mock.patch.object(roadmap, "history", return_value=records):
                self.assertEqual(self.run_cmd("ready", "one", tag, "--coordinator")[0], 0)
                self.assertEqual(self.by_id()["one"]["ready"], want)
        with mock.patch.object(roadmap, "history", return_value=records):
            self.assertEqual(len(self.run_cmd("ready", "one", "opus high safety area=ui", "--coordinator")[1].splitlines()), 1)

    def test_ready_refusals_change_nothing(self):
        self.run_cmd("take", "two", "--lane", "L1")
        cases = [("no flag", ["one", "sonnet low"], "is the coordinator's"),
                 ("no tag", ["one", "--coordinator"], "needs a tag"),
                 ("bad model", ["one", "nope low", "--coordinator"], "unknown model 'nope'"),
                 ("one word", ["one", "sonnet", "--coordinator"], f"names a model and no effort: write {roadmap.TAG_FORM}"),
                 ("bad option", ["one", "sonnet low colour=red", "--coordinator"], "cannot read 'colour=red'"),
                 ("safety needs intent", ["one", "sonnet low safety", "--coordinator"], "Design intent"),
                 ("not open", ["two", "sonnet low", "--coordinator"], "two is doing: only an open item is queued"),
                 ("no such item", ["nope", "sonnet low", "--coordinator"], "no item 'nope'")]
        for name, argv, want in cases:
            with self.subTest(name):
                before = self.file.read_text(encoding="utf-8")
                status, _, err = self.run_cmd("ready", *argv)
                self.assertEqual(status, 1)
                self.assertIn(want, err)
                self.assertEqual(self.file.read_text(encoding="utf-8"), before)

    def test_check_names_a_tag_that_queues_nothing_and_one_set_by_hand(self):
        rows = [dict(i) for i in self.items()]
        cases = [("unreadable", dict(rows[0], ready="nope low"), "one: the ready tag queues nothing (unknown model 'nope'"),
                 ("empty", dict(rows[0], ready=" "), "one: the ready tag queues nothing (write it as <model>"),
                 ("set by hand", dict(rows[0], ready="sonnet low"), "one: ready changed from None to 'sonnet low'")]
        for name, edited, want in cases:
            with self.subTest(name):
                self.save([edited, *rows[1:]])
                status, out, _ = self.run_cmd("check")
                self.assertEqual(status, 1)
                self.assertIn(want, out)


class ReleaseTests(RoadmapCase):
    def test_release_puts_back_an_item_one_of_the_lanes_holds_and_refuses_the_rest(self):
        self.run_cmd("take", "one", "--lane", "L1")
        self.run_cmd("take", "two", "--lane", "L9")
        got = roadmap.release(self.cfg, "one", {"L1", "L2"})
        self.assertEqual((got["state"], got["lane"], got["taken_utc"]), ("open", None, None))
        self.assertEqual(self.run_cmd("check")[0], 0)
        for key, want in (("two", "two is doing by L9, not held by L1, L2"), ("three", "three is open, not held by")):
            with self.subTest(key):
                before = self.file.read_text(encoding="utf-8")
                with self.assertRaisesRegex(roadmap.RoadmapError, want):
                    roadmap.release(self.cfg, key, {"L1", "L2"})
                self.assertEqual(self.file.read_text(encoding="utf-8"), before)


class FollowupsSourceTests(RoadmapCase):
    def write_config(self, **cfg) -> str:
        path = self.dir / "followups.json"
        path.write_text(json.dumps(cfg), encoding="utf-8")
        return str(path)

    def test_source_roadmap_needs_no_path_or_regexes_and_another_source_is_refused(self):
        base = {"trunk": "main", "default_days": 30, "max_days": 60, "common": 2, "ignore_files": []}
        self.assertEqual(followups.load_config("p", self.write_config(source="roadmap", **base))["source"], "roadmap")
        cases = [({"source": "markdown", **base}, "lacks roadmap, section, item"), ({**base}, "lacks roadmap, section, item"),
                 ({"source": "wiki", **base}, "source is markdown"), ({"source": "roadmap"}, "lacks trunk")]
        for cfg, want in cases:
            with self.subTest(cfg):
                with self.assertRaisesRegex(followups.FollowupsError, want):
                    followups.load_config("p", self.write_config(**cfg))

    def test_source_roadmap_reads_each_open_item_in_rank_order_as_title_then_detail(self):
        self.save([item("b", 2, detail="More about b."), item("a", 1), item("c", 3, state="doing", lane="L1"),
                   item("d", 4, state="done", sha="a" * 40)])
        self.assertEqual(followups.read_lines("p", {"source": "roadmap"}), ["Title a", "Title b More about b."])
        self.save([item("a", 1), item("b", 1)])
        with self.assertRaisesRegex(followups.FollowupsError, "the roadmap has problems"):
            followups.read_lines("p", {"source": "roadmap"})


if __name__ == "__main__":
    unittest.main()
