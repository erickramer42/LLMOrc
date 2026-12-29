"""M-89's replay runner: order, caps, resume, retry, the input held to the head, the data file's check and the score."""

import clean_env  # noqa: F401  # isort: skip
import json
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from tasks import dispatch_hand_read as hr  # noqa: E402
from tasks import dispatch_hand_replay as rp  # noqa: E402
from tests.dispatch_fakes import make_config  # noqa: E402
from tests.test_dispatch_hand_read import FakeClient, answer, found, git_run  # noqa: E402

H1, H2, H3 = "1" * 40, "2" * 40, "3" * 40
HEAD_AT = "2026-12-20T12:00:00-06:00"


def data(controls=(H3,)) -> dict:
    return {"heads": [{"pr": 2, "round": 1, "blocker": False, "head": H2, "safety": True, "item": "b",
                       "defects": [{"text": "safety defect", "model": True}]},
                      {"pr": 1, "round": 1, "blocker": False, "head": H1, "safety": False, "item": "a",
                       "defects": [{"text": "defect one"}, {"text": "defect two"}]}],
            "controls": [{"pr": 3 + n, "head": h, "safety": False} for n, h in enumerate(controls)], "left_out": []}


def replay_git(head=H1, subjects="add the thing\nfix the thing", calls=None, when=HEAD_AT, **diff):
    """git as the replay calls it, then as the reader calls it (git_run)."""
    inner = git_run(head, **diff)

    def run(argv, **kw):
        if calls is not None:
            calls.append(argv[3:])
        ok = lambda out="": subprocess.CompletedProcess(argv, 0, out, "")  # noqa: E731
        if argv[3] == "show":
            return ok(when + "\n")
        if argv[3] == "log":
            return ok(subjects)
        if argv[3:5] == ["diff", "--name-only"]:
            return ok("src/a.py\n")
        return inner(argv, **kw)
    return run


class Base(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.cfg = make_config(self.root, trunk="main")
        self.out, self.reviews, self.said = self.root / "replay", self.root / "reviews", []
        self.client = FakeClient(answer([]))
        self.reviews.mkdir()
        (self.cfg.state_dir / "jobs").mkdir(parents=True)

    def tearDown(self):
        self._tmp.cleanup()

    def job(self, name, **kw):
        (self.cfg.state_dir / "jobs" / f"{name}.json").write_text(json.dumps(kw), encoding="utf-8")

    def stub(self, *answers):
        """hr.at_head replaced: each call calls the client and takes the next answer, a (state, cost, findings) triple."""
        calls, left = [], list(answers)

        def at_head(cfg, rec, pr, head, out, run, client, packet):
            calls.append((cfg.hand_read.model, pr, head))
            client(["agent"], "", None, 0.0)
            state, cost, fs = left.pop(0)
            return {**out, "state": state, "cost": cost, "findings": fs, "note": state}
        return calls, mock.patch.object(hr, "at_head", at_head)

    def run_all(self, d, run=None, now=None):
        kw = {"now": now} if now else {}
        return rp.run_all(self.cfg, d, self.out, self.reviews, self.said.append, run or replay_git(), self.client, **kw)

    def put(self, h, model, attempts, **kw):
        hr._write(rp.path_of(self.out, h, model), {"pr": h["pr"], "head": h["head"], "model": model, "attempts": attempts,
                                                   "delta": rp.CODE, **kw})


class Order(Base):
    def test_the_sample_is_non_safety_then_safety_then_controls_and_each_head_is_read_by_both_models(self):
        heads = rp.sample(data(controls=(H3, "4" * 40)))
        self.assertEqual([(h["kind"], h["pr"]) for h in heads], [(rp.NON_SAFETY, 1), (rp.SAFETY, 2), (rp.CONTROL, 3), (rp.CONTROL, 4)])
        calls, patch = self.stub(*[(hr.DONE, 1.0, [])] * 8)
        with patch:
            self.run_all(data(controls=(H3, "4" * 40)))
        self.assertEqual([(m, pr) for m, pr, _ in calls],
                         [("opus", 1), ("fable", 1), ("opus", 2), ("fable", 2), ("opus", 3), ("fable", 3), ("opus", 4), ("fable", 4)])

    def test_the_control_order_is_the_sha256_of_the_entry_and_number(self):
        self.assertEqual(rp.control_order([229, 247, 329, 368, 489]), [368, 229, 489, 247, 329])

    def test_the_projection_reproduces_the_entrys_pair_counts(self):
        for cost, want in ((2.3, (59, 133.4)), (6.0, (23, 132.0)), (16.0, (9, 128.0))):
            with self.subTest(cost=cost):
                n, last = rp.fits(cost, 86)
                self.assertEqual((n, round(last, 2)), want)

    def test_the_registered_data_file_holds_the_entrys_counts(self):
        self.assertEqual(rp.counts_wrong(rp.load()), [])
        ref = rp.load()
        self.assertTrue(all(set(d) <= {"text", "model"} and "\n" not in d["text"] for h in ref["heads"] for d in h["defects"]))

    def test_the_dry_run_lists_the_order_and_the_spend_and_calls_no_model(self):
        calls, patch = self.stub()
        with patch:
            self.assertEqual(rp.dry_run(data(), self.said.append, []), 0)
        self.assertEqual(calls, [])
        self.assertIn("2 reference heads with 3 defects", self.said[0])
        self.assertTrue(self.said[1].strip().startswith("1. non-safety #1"))
        self.assertIn("at $16.00 a pair: 3 pair(s) start", "\n".join(self.said))
        self.assertFalse(self.out.exists())


class Caps(Base):
    def test_a_pair_starts_only_while_the_spend_plus_16_stays_within_150(self):
        d = data()
        first = rp.sample(d)[0]
        for spent, reads in ((134.0, 6), (134.01, 0)):
            with self.subTest(spent=spent):
                self._tmp.cleanup()
                self.setUp()
                self.put({"pr": 9, "head": "9" * 40}, "opus", [{"state": hr.DONE, "cost": spent, "at": HEAD_AT}])
                calls, patch = self.stub(*[(hr.DONE, 0.0, [])] * 6)
                with patch:
                    self.run_all(d, now=lambda: datetime.fromisoformat(HEAD_AT))
                self.assertEqual(len(calls), reads)
                if not reads:
                    self.assertIn(f"stopped at #{first['pr']}", self.said[-1])

    def test_a_started_pair_is_finished_past_the_cap(self):
        h = rp.sample(data())[0]
        self.put(h, "opus", [{"state": hr.DONE, "cost": 149.0, "at": HEAD_AT}])
        calls, patch = self.stub(*[(hr.DONE, 1.0, [])] * 5)
        with patch:
            self.run_all(data(), now=lambda: datetime.fromisoformat(HEAD_AT))
        self.assertEqual(calls, [("fable", 1, H1)])

    def test_reads_stop_14_days_after_the_first(self):
        self.put({"pr": 9, "head": "9" * 40}, "opus", [{"state": hr.DONE, "cost": 1.0, "at": HEAD_AT}])
        calls, patch = self.stub()
        with patch:
            self.run_all(data(), now=lambda: datetime.fromisoformat(HEAD_AT) + timedelta(days=14, seconds=1))
        self.assertEqual(calls, [])
        self.assertIn("14 days", self.said[-1])

    def test_each_read_runs_at_the_4_usd_cap_with_effort_high_and_its_own_model(self):
        self.job("a-0", pr=1, item="a", round=0, started="2026-12-20T10:00:00-06:00", text="add the thing", branch="dispatch/a")
        client, h = FakeClient(answer([found()])), rp.sample(data())[0]
        rec = rp.read_one(self.cfg, self.out, h, "fable", rp._jobs(self.cfg), [], replay_git(), client)
        cmd = client.calls[0][0]
        self.assertEqual((cmd[cmd.index("--model") + 1], cmd[cmd.index("--effort") + 1]), ("fable", "high"))
        self.assertEqual(cmd[cmd.index("--max-budget-usd") + 1], "4")
        self.assertEqual(rec["attempts"][-1]["state"], hr.DONE)
        kept = hr._load(rp.path_of(self.out, h, "fable"))
        self.assertEqual({k: kept.get(k) for k in ("pr", "head", "kind", "model", "effort")},
                         {"pr": 1, "head": H1, "kind": rp.NON_SAFETY, "model": "fable", "effort": "high"})


class Records(Base):
    def test_a_failed_read_is_retried_once_with_both_costs_counted(self):
        for answers, states, cost in (([(hr.FAILED, 4.0, []), (hr.DONE, 1.5, [found()])], [hr.FAILED, hr.DONE], 5.5),
                                      ([(hr.FAILED, 4.0, []), (hr.FAILED, 0.5, [])], [hr.FAILED, hr.FAILED], 4.5)):
            with self.subTest(states=states):
                self._tmp.cleanup()
                self.setUp()
                calls, patch = self.stub(*answers)
                with patch:
                    rec = rp.read_one(self.cfg, self.out, rp.sample(data())[0], "opus", [], [], replay_git(), self.client)
                self.assertEqual([a["state"] for a in rec["attempts"]], states)
                self.assertEqual(len(calls), 2)
                self.assertAlmostEqual(rp.spent(self.out), cost)
                self.assertTrue(rp.final(rec))
                self.assertEqual(rp.findings_of(rec), [found()] if states[-1] == hr.DONE else [])

    def test_a_failed_read_whose_cost_is_not_read_counts_the_cap(self):
        self.job("a-0", pr=1, item="a", round=0, started="2026-12-20T10:00:00-06:00", text="add the thing")
        rec = rp.read_one(self.cfg, self.out, rp.sample(data())[0], "opus", rp._jobs(self.cfg), [], replay_git(),
                          FakeClient(subprocess.TimeoutExpired("agent", 1)))
        self.assertEqual([a["cost"] for a in rec["attempts"]], [4.0, 4.0])

    def test_a_try_that_ends_before_the_client_is_called_stops_the_run_and_leaves_the_read_open(self):
        for why, git in (("no diff against origin/main", {"diff": ""}), ("commit time of 1111111 cannot be read", {"when": ""})):
            with self.subTest(why=why):
                self._tmp.cleanup()
                self.setUp()
                with self.assertRaises(rp.DispatchError) as got:
                    self.run_all(data(), run=replay_git(**git))
                self.assertIn(why, str(got.exception))
                self.assertIn("the client was not called, so the read stays open", str(got.exception))
                self.assertEqual((self.client.calls, [r["attempts"] for r in rp.records(self.out)]), ([], [[]]))
                self.run_all(data())
                self.assertEqual(len(self.client.calls), 6, "the next run reads the head the first left open")

    def test_a_resumed_run_reads_only_what_is_not_over_and_a_read_cut_off_counts_the_cap(self):
        heads = rp.sample(data())
        self.put(heads[0], "opus", [{"state": hr.DONE, "cost": 1.0, "at": HEAD_AT}])
        self.put(heads[0], "fable", [{"state": hr.RUNNING, "pid": 0, "cost": 0.0, "at": HEAD_AT}])
        calls, patch = self.stub(*[(hr.DONE, 1.0, [])] * 6)
        with patch:
            self.run_all(data(), now=lambda: datetime.fromisoformat(HEAD_AT))
        self.assertEqual(calls[0], ("fable", 1, H1))
        self.assertEqual(len(calls), 5)
        fable = rp.records(self.out)
        cut = next(r for r in fable if r["pr"] == 1 and r["model"] == "fable")
        self.assertEqual([(a["state"], a["cost"]) for a in cut["attempts"]], [(hr.FAILED, 4.0), (hr.DONE, 1.0)])
        calls2, patch = self.stub()
        with patch:
            self.run_all(data(), now=lambda: datetime.fromisoformat(HEAD_AT))
        self.assertEqual(calls2, [])
        self.assertEqual(len(list((self.out / "reads").glob("*.json"))), 6)


class Input(Base):
    def read(self, **git):
        client, calls = FakeClient(answer([])), []
        rec = rp.read_one(self.cfg, self.out, rp.sample(data())[0], "opus", rp._jobs(self.cfg), [], replay_git(calls=calls, **git),
                          client)
        return client.calls[0][1], calls, rec

    def test_the_task_is_the_item_text_from_before_the_head_and_the_packet_is_the_fixed_line(self):
        self.job("a-0", pr=1, item="a", round=0, started="2026-12-20T10:00:00-06:00", text="the item as first given")
        self.job("a-2", pr=1, item="a", round=2, started="2026-12-21T10:00:00-06:00", text="the item rewritten later")
        with mock.patch.object(hr, "default_packet", side_effect=AssertionError("today's packet read")):
            prompt, calls, _ = self.read()
        self.assertIn("Task:\nthe item as first given\n", prompt)
        self.assertNotIn("rewritten later", prompt)
        self.assertIn(rp.PACKET, prompt)
        self.assertNotIn(["ls-remote"], [c[:1] for c in calls])

    def test_with_every_job_record_after_the_head_the_task_is_the_commit_subjects_up_to_the_head(self):
        self.job("a-0", pr=1, item="a", round=0, started="2026-12-21T10:00:00-06:00", text="written after the head")
        prompt, calls, _ = self.read(subjects="first subject\nsecond subject")
        self.assertIn("Task:\nfirst subject\nsecond subject\n", prompt)
        self.assertNotIn("after the head", prompt)
        log = next(c for c in calls if c[0] == "log")
        self.assertEqual(log[-1], f"origin/main..{H1}")

    def test_the_delta_class_is_from_the_nearest_earlier_head(self):
        def run(argv, **kw):
            out = {"merge-base": "", "rev-list": "", "diff": "docs/a.md\ntests/t.py\n", "log": ""}
            if argv[3] == "rev-list" and "--count" in argv:
                out["rev-list"] = "3"
            if "--no-merges" in argv and self.own:
                out["rev-list"], out["log"] = "abc\n", self.files
            return subprocess.CompletedProcess(argv, 0, out.get(argv[3], ""), "")
        h = rp.sample(data())[0]
        for priors, own, files, want in (([], False, "", rp.TESTS_DOCS), ([H3], False, "", rp.MERGE_ONLY),
                                         ([H3], True, "docs/x.md\nchangelog.d/y.txt\n", rp.TESTS_DOCS),
                                         ([H3], True, "src/a.py\ntests/t.py\n", rp.CODE)):
            with self.subTest(want=want, own=own):
                self.own, self.files = own, files
                self.assertEqual(rp.delta_of(self.cfg, h, priors, run), want)


class Check(Base):
    def test_the_data_file_is_checked_against_the_records(self):
        self.job("a-0", pr=1, item="a", round=0, head=H3)
        self.job("a-1", pr=1, item="a", round=1, head="5" * 40, owner_note="fix it")
        self.job("b-0", pr=2, item="b", round=0, head="6" * 40)
        self.job("b-1", pr=2, item="b", round=1, head="7" * 40, owner_note=f"read at {H2[:8]}: fix it")
        (self.reviews / "o__demo_pr3_x.hand_check.json").write_text(json.dumps(
            {"pr": 3, "head": H3, "blockers": [], "recorded_utc": "2026-12-20T00:00:00Z"}), encoding="utf-8")
        d = data()
        d["heads"][1]["head"] = H3
        got = rp.check(self.cfg, d, self.reviews)
        self.assertEqual([g for g in got if g.startswith("#")], [])
        d["heads"][1]["head"] = "8" * 40
        self.assertIn("#1/1: 8888888 is neither the head the note names nor its item's last head before it",
                      rp.check(self.cfg, d, self.reviews))
        self.assertTrue(any(g.startswith("heads: 2 where the entry registers 33") for g in got))
        self.job("c-1", pr=3, item="c", round=1, head=H3, owner_note="ready", started_by="ready-check")
        self.assertEqual([g for g in rp.check(self.cfg, d, self.reviews) if g.startswith("the controls")], [],
                         "a round the ready check started is not a person's fix round, so #3 stays a control")
        d["controls"] = []
        self.assertIn("the controls are not the 1 the hand-check records give, in their order", rp.check(self.cfg, d, self.reviews))


class Score(Base):
    def test_the_score_on_a_small_made_up_sample(self):
        d = data(controls=())
        heads = rp.sample(d)
        f1, f2, f3 = found(claim="one"), found(claim="two"), found(claim="three")
        self.put(heads[0], "opus", [{"state": hr.DONE, "cost": 1.0, "findings": [f1, f2]}])
        self.put(heads[0], "fable", [{"state": hr.FAILED, "cost": 4.0}, {"state": hr.DONE, "cost": 2.0, "findings": [f3]}])
        self.put(heads[1], "opus", [{"state": hr.DONE, "cost": 1.0, "findings": []}])
        self.put(heads[1], "fable", [{"state": hr.FAILED, "cost": 4.0}, {"state": hr.FAILED, "cost": 4.0}])
        ids = {}
        for ident, src, _, it in rp.items(heads[0], rp._over(self.out, heads[0])):
            ids[it["text"] if src == rp.REF else it["claim"]] = ident
        safety = next(i for i, s, _, _ in rp.items(heads[1], rp._over(self.out, heads[1])) if s == rp.REF)
        labels = {ids["defect one"]: "serious", ids["defect two"]: "false", ids["one"]: {"label": "", "same": ids["defect one"]},
                  ids["two"]: "minor", ids["three"]: {"same": ids["defect two"]}, safety: "minor"}
        rp.label_list(d, self.out, self.said.append)
        listed = "\n".join(self.said)
        self.assertNotIn("opus", listed)
        self.assertNotIn("fable", listed)
        self.assertIn(f"  {ids['defect two']} defect two\n", listed + "\n")
        self.assertIn(f"  {ids['two']} two\n", listed + "\n", "a finding is listed in a defect's shape, its claim alone")
        self.said.clear()
        got = rp.score(d, self.out, labels, self.said.append, second={**labels, ids["two"]: "false"})
        one, two = (got["by"][m] for m in rp.MODELS)
        a, b = one["all"], two["all"]
        self.assertEqual((a["all"]["found"], a["all"]["of"], a["serious"]["found"]), (1, 2, 1))
        self.assertEqual((a["new_per_read"], a["false_per_read"], a["cost_per_read"]), (0.5, 0.0, 1.0))
        self.assertEqual((b["all"]["found"], b["false_per_read"], b["cost"]), (0, 0.5, 14.0))
        self.assertEqual(one[rp.SAFETY]["all"]["of"], 1)
        self.assertEqual((a["all_by_hand"]["of"], one[rp.NON_SAFETY]["serious"]["of"]), (1, 1))
        self.assertEqual([round(x, 4) for x in rp.wilson(1, 2)], [0.0945, 0.9055])
        self.assertTrue(got["ship"].startswith("undecided: 1 valid serious"))
        self.assertEqual(self.said[-1], "labelers agree on 5 of 6 item(s) (83%)")

    def test_a_head_is_listed_once_both_reads_are_over_and_an_unlabeled_item_holds_back_the_ship_line(self):
        d = data(controls=())
        h = rp.sample(d)[0]
        self.put(h, "opus", [{"state": hr.DONE, "cost": 1.0, "findings": [found(claim="one")]}])
        self.put(h, "fable", [{"state": hr.FAILED, "cost": 4.0}])
        self.assertEqual(rp._over(self.out, h), {})
        rp.label_list(d, self.out, self.said.append)
        self.assertEqual(self.said, [])
        self.put(h, "fable", [{"state": hr.DONE, "cost": 1.0, "findings": []}])
        its = rp.items(h, rp._over(self.out, h))
        got = rp.score(d, self.out, {i: "minor" for i, _, _, _ in its[1:]}, self.said.append)
        first = its[0][1]
        self.assertIn(f"unlabeled: {int(first == rp.REF)} reference defect(s) and {int(first == rp.FINDING)} finding(s) of the "
                      "scored heads", self.said)
        self.assertTrue(got["ship"].startswith("undecided: 1 item(s) of the scored heads carry no label"), got["ship"])

    def test_the_ship_rule(self):
        def m(serious, all_, false, cost, of=8):
            return {"serious": {"share": serious, "of": of}, "all": {"share": all_, "of": of}, "false_per_read": false,
                    "cost_per_read": cost, "reads": 10}
        light_ok, miss = m(0.8, 0.7, 0.5, 2.0), m(0.5, 0.5, 2.0, 2.0)
        for opus, fable, want in (((m(0.8, 0.6, 1.0, 2.0), light_ok), (m(0.9, 0.9, 0.2, 2.5), light_ok), "proposed: opus as"),
                                  ((miss, light_ok), (m(0.75, 0.6, 0.8, 3.0), light_ok), "proposed: fable as"),
                                  ((miss, light_ok), (miss, miss), "proposed: opus for merge-only"),
                                  ((m(0.9, 0.9, 0.0, 3.01), miss), (miss, miss), "no model meets"),
                                  ((m(1, 1, 0, 1, of=7), light_ok), (m(1, 1, 0, 1, of=7), light_ok), "undecided: 7")):
            with self.subTest(want=want):
                by = {"opus": {rp.NON_SAFETY: opus[0], "non-safety light": opus[1]},
                      "fable": {rp.NON_SAFETY: fable[0], "non-safety light": fable[1]}}
                self.assertTrue(rp.ship(by).startswith(want), rp.ship(by))


if __name__ == "__main__":
    unittest.main()
