"""M-95's Sonnet run over M-89's heads: the sample, the reads, the 30 USD cap, the label list and the score."""

import clean_env  # noqa: F401  # isort: skip
import json
import re
import sys
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from tasks import dispatch_hand_read as hr  # noqa: E402
from tasks import dispatch_hand_replay as m89  # noqa: E402
from tasks import dispatch_sonnet_replay as sr  # noqa: E402
from tests.test_dispatch_hand_read import found  # noqa: E402
from tests.test_dispatch_hand_replay import H1, H2, H3, HEAD_AT, Base, data, replay_git  # noqa: E402

H4 = "4" * 40
NOW = lambda: datetime.fromisoformat(HEAD_AT)  # noqa: E731


class Sample(Base):
    def test_the_dry_run_lists_33_reads_non_safety_then_the_first_10_controls_and_calls_no_model(self):
        calls, patch = self.stub()
        with patch:
            self.assertEqual(sr.dry_run(m89.load(), self.out, self.said.append, []), 0)
        self.assertEqual(calls, [])
        listed = [m.group(1) for m in (re.match(r"\s*\d+\. (\S+)", line) for line in self.said) if m]
        self.assertEqual(listed, [m89.NON_SAFETY] * 23 + [m89.CONTROL] * 10)
        said = "\n".join(self.said)
        for line in ("33 reads by sonnet, effort high", "$30.00 in all", "at $0.30 a read: $9.90 in all",
                     "at $0.70 a read: $23.10 in all", "spent so far: $0.00", "#368 ", "#574 "):
            with self.subTest(line=line):
                self.assertIn(line, said)
        self.assertNotIn("#603 ", said, "no safety head is read")
        self.assertEqual(sr.counts_wrong(m89.load()), [])
        self.assertFalse(self.out.exists())

    def test_each_head_is_read_once_by_sonnet_and_a_rerun_reads_only_what_is_not_over(self):
        calls, patch = self.stub(*[(hr.DONE, 1.0, [])] * 3)
        with patch:
            self.assertEqual(sr.run_all(self.cfg, data(controls=(H3, H4)), self.out, self.reviews, self.said.append,
                                        replay_git(), self.client, NOW), 0)
            sr.run_all(self.cfg, data(controls=(H3, H4)), self.out, self.reviews, self.said.append, replay_git(),
                       self.client, NOW)
        self.assertEqual([(m, pr) for m, pr, _ in calls], [("sonnet", 1), ("sonnet", 3), ("sonnet", 4)])
        self.assertEqual(self.said[-1], "every head read: $3.00 spent")


class Cap(Base):
    def test_no_attempt_starts_that_could_pass_30_usd(self):
        """Each case: spend before the run, earlier attempts of the first head, answers, reads made, exit, spend after."""
        for before, first, answers, made, code, after in (
                (26.0, None, [(hr.DONE, 4.0, [])] * 3, [1], 2, 30.0),
                (26.01, None, [], [], 2, 26.01),
                (18.0, None, [(hr.DONE, 4.0, [])] * 3, [1, 3, 4], 0, 30.0),
                (22.0, None, [(hr.FAILED, 4.0, []), (hr.DONE, 4.0, [])], [1, 1], 2, 30.0),
                (26.5, [{"state": hr.RUNNING, "pid": 0, "cost": 0.0, "at": HEAD_AT}], [], [], 2, 30.5)):
            with self.subTest(before=before, first=first):
                self._tmp.cleanup()
                self.setUp()
                self.put({"pr": 9, "head": "9" * 40}, "sonnet", [{"state": hr.DONE, "cost": before, "at": HEAD_AT}])
                if first:
                    self.put({"pr": 1, "head": H1}, "sonnet", first)
                calls, patch = self.stub(*answers)
                with patch:
                    got = sr.run_all(self.cfg, data(controls=(H3, H4)), self.out, self.reviews, self.said.append,
                                     replay_git(), self.client, NOW)
                self.assertEqual(([pr for _, pr, _ in calls], got), (made, code))
                self.assertAlmostEqual(m89.spent(self.out), after)
                if code == 2:
                    self.assertIn("stopped at the cap", self.said[-1])
                    with patch:
                        self.assertEqual(sr.run_all(self.cfg, data(controls=(H3, H4)), self.out, self.reviews,
                                                    self.said.append, replay_git(), self.client, NOW), 2)
                    self.assertEqual(len(calls), len(made), "a rerun past the cap starts nothing")


class Labels(Base):
    """The label list and the score on a small fixture: reference head H1 (defects one and two) and control H3."""

    def setUp(self):
        super().setUp()
        self.m89_out = self.root / "m89"
        self.d = data(controls=(H3,))
        self.ref, self.control = sr.sample(self.d)
        self.opus_found = found(claim="opus one")
        for model, fs in (("opus", [self.opus_found]), ("fable", [])):
            hr._write(m89.path_of(self.m89_out, self.ref, model),
                      {"pr": 1, "head": H1, "model": model, "delta": m89.TESTS_DOCS,
                       "attempts": [{"state": hr.DONE, "cost": 1.5, "findings": fs}]})
        self.put(self.ref, "sonnet", [{"state": hr.FAILED, "cost": 4.0}, {"state": hr.DONE, "cost": 0.5, "findings": [
            found(claim="one"), found(claim="two"), found(claim="thr\u00e9e")]}], delta=m89.TESTS_DOCS)
        self.put(self.control, "sonnet", [{"state": hr.DONE, "cost": 0.25, "findings": [found(claim="four")]}])

    def ids(self, out=None, models=("sonnet",), seed=sr.SEED, tag=sr.TAG):
        got = {}
        for h in (self.ref, self.control):
            recs = {m: {"findings": m89.findings_of(hr._load(m89.path_of(out or self.out, h, m)) or {})} for m in models}
            for ident, src, _, it in m89.items(h, recs, models, seed, tag):
                got[it["text"] if src == m89.REF else it["claim"]] = ident
        return got

    def m89_labels(self, two=None):
        i = self.ids(self.m89_out, m89.MODELS, "M-89", "")
        return {i["defect one"]: "serious", i["defect two"]: two or "minor", i["opus one"]: {"same": i["defect one"]}}

    def test_the_run_must_be_whole_before_any_list_or_score(self):
        for name, change, problem in (
                ("a head not read", lambda: m89.path_of(self.out, self.control, "sonnet").unlink(), "#3 3333333: not read"),
                ("a read by another model", lambda: self.put(self.control, "opus", [{"state": hr.DONE, "cost": 1.0}]) or
                 m89.path_of(self.out, self.control, "opus").replace(m89.path_of(self.out, self.control, "sonnet")),
                 "#3 3333333: read by opus"),
                ("an attempt by another model", lambda: self.put(self.control, "sonnet", [
                    {"state": hr.DONE, "cost": 1.0, "model": "haiku"}]), "#3 3333333: read by haiku"),
                ("a read that failed twice", lambda: self.put(self.control, "sonnet", [
                    {"state": hr.FAILED, "cost": 1.0}, {"state": hr.FAILED, "cost": 1.0}]), "#3 3333333: failed"),
                ("a read outside the sample", lambda: self.put({"pr": 2, "head": H2}, "sonnet", [{"state": hr.DONE}]),
                 "reads outside the sample: pr-2.222222222222.sonnet.json")):
            with self.subTest(name):
                self._tmp.cleanup()
                self.setUp()
                self.assertEqual(sr.whole(self.d, self.out), [])
                change()
                self.assertEqual(sr.whole(self.d, self.out), [problem])
                with self.assertRaisesRegex(sr.DispatchError, "the run is not whole"):
                    sr.label_list(self.d, self.out, self.said.append)
                with self.assertRaisesRegex(sr.DispatchError, "the run is not whole"):
                    sr.score(self.d, self.out, self.m89_out, {}, self.said.append, first89=self.m89_labels())

    def test_the_list_command_writes_each_heads_shuffled_list_with_a_fixed_seed_and_no_source(self):
        to = self.root / "list.txt"
        with self.at_fixture():
            self.assertEqual(sr.main(["labels", "--out", str(self.out), "--to", str(to)], self.said.append), 0)
        text = to.read_text(encoding="utf-8")
        self.assertEqual(self.said, [f"6 item(s) on 2 head(s) written to {to}"])
        i = self.ids()
        want = ["#1 at 1111111:"] + [f"  {ident} {claim}" for claim, ident in sorted(
            ((c, x) for c, x in i.items() if c != "four"), key=lambda p: int(p[1].rsplit(".", 1)[1]))] + [
            "#3 at 3333333:", f"  {i['four']} four"]
        self.assertEqual(text, "\n".join(want) + "\n", "thr\u00e9e is written as UTF-8")
        self.assertTrue(all(x.startswith("m95.") for x in i.values()))
        self.assertNotEqual([i[c] for c in ("defect one", "defect two", "one", "two", "thr\u00e9e")],
                            [f"m95.1111111.{n}" for n in range(1, 6)], "the seed shuffles the list")
        for word in ("sonnet", "src/a.py", "serious", "Read x in f."):
            self.assertNotIn(word, text, "a finding shows its claim alone, as a defect shows its line")
        sr.label_list(self.d, self.out, self.said.append)
        self.assertEqual("\n".join(self.said[1:]) + "\n", text, "the same list on every run")

    def test_the_score_keeps_m89s_reference_labels_and_shows_m89s_opus_rows_beside(self):
        i = self.ids()
        labels = {i["defect one"]: "false", i["defect two"]: "false", i["one"]: {"label": "minor", "same": i["defect two"]},
                  i["two"]: "false", i["thr\u00e9e"]: "minor", i["four"]: "serious"}
        got = sr.score(self.d, self.out, self.m89_out, labels, self.said.append,
                       second={**labels, i["two"]: "minor"}, first89=self.m89_labels())
        s, o = got["by"]["sonnet"], got["by"]["opus"]
        a = s["all"]
        self.assertEqual((a["reads"], a["all"]["found"], a["all"]["of"], a["serious"]["found"], a["serious"]["of"]),
                         (2, 1, 2, 0, 1), "the reference defects keep M-89's labels, not the file's")
        self.assertEqual((a["false_per_read"], a["new_per_read"], a["cost"]), (0.5, 1.0, 4.75))
        self.assertEqual((s[m89.TESTS_DOCS]["reads"], s[m89.MERGE_ONLY]["reads"], s["code"]["reads"]), (1, 0, 1))
        self.assertEqual((o["all"]["reads"], o["all"]["serious"]["found"], o["all"]["all"]["found"], o["all"]["cost"]),
                         (1, 1, 1, 1.5))
        self.assertIn("opus (M-89, beside, in no line) all: 1 read(s)", "\n".join(self.said))
        self.assertTrue(got["ship"].startswith("undecided: 1 valid serious"))
        self.assertEqual((got["agree"], self.said[-1]), ((3, 4), "labelers agree on 3 of 4 finding(s) (75%)"))
        rows = sr.score(self.d, self.out, self.m89_out, labels, self.said.append,
                        first89=self.m89_labels(two={"same": self.ids(self.m89_out, m89.MODELS, "M-89", "")["defect one"]}))
        self.assertEqual((rows["by"]["sonnet"]["all"]["all"]["found"], rows["by"]["sonnet"]["all"]["all"]["of"]), (1, 2),
                         "a match to a defect that repeats another in M-89 finds that other one")

    def test_the_score_command_refuses_an_incomplete_or_foreign_label_file(self):
        i = self.ids()
        full = {x: "minor" for x in i.values()}
        m89_ids = self.ids(self.m89_out, m89.MODELS, "M-89", "")
        for name, labels, second, said in (
                ("a finding unlabeled", {k: v for k, v in full.items() if k != i["four"]}, None,
                 f"error: the first labels are incomplete: 1 of 6 item(s) carry no label ({i['four']})"),
                ("a reference defect unlabeled", {k: v for k, v in full.items() if k != i["defect one"]}, None,
                 "error: the first labels are incomplete: 1 of 6"),
                ("the second file incomplete", full, {}, "error: the second labels are incomplete: 6 of 6"),
                ("M-89's ids", {**full, m89_ids["defect one"]: "minor"}, None,
                 f"error: the first labels name 1 id(s) in no list: {m89_ids['defect one']}")):
            with self.subTest(name):
                self.said.clear()
                paths = []
                for n, lab in enumerate((labels, second)):
                    if lab is not None:
                        paths.append(self.root / f"l{n}.json")
                        paths[-1].write_text(json.dumps(lab), encoding="utf-8")
                self.assertEqual(self.main(paths), 1)
                self.assertTrue(self.said[-1].startswith(said), self.said)
                self.assertFalse(any("read(s)" in x for x in self.said), "no measure is printed from part of the labels")
        self.said.clear()
        (self.root / "ok.json").write_text(json.dumps(full), encoding="utf-8")
        self.assertEqual(self.main([self.root / "ok.json"]), 0)
        self.assertTrue(self.said[-1].startswith("undecided"), self.said)

    def main(self, paths):
        argv = ["score", "--out", str(self.out), "--m89", str(self.m89_out), "--labels", str(paths[0])]
        argv += ["--second", str(paths[1])] if len(paths) > 1 else []
        with mock.patch.object(m89, "merged_labels", lambda: self.m89_labels()), self.at_fixture():
            return sr.main(argv, self.said.append)

    def at_fixture(self):
        """main on this fixture: its data file and a records folder of its own."""
        both = mock.patch.object(m89, "load", lambda: self.d)
        both.start()
        self.addCleanup(both.stop)
        return mock.patch("tasks.board.records_dir", lambda: self.root)


class Fixture(unittest.TestCase):
    def test_m89s_merged_labels_give_the_first_family_by_default(self):
        got = m89.merged_labels()
        self.assertEqual((len(got), got["284bf8a.4"], got["284bf8a.8"]), (875, "minor", {"label": "minor", "same": "284bf8a.4"}))
        self.assertEqual(m89.merged_labels(which="second")["284bf8a.4"], "false")


if __name__ == "__main__":
    unittest.main()
