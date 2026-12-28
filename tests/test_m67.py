"""Tests of M-67's window, resume, scoring, ship rule and the switch-off byte identity; stand-in measure, no model, no network."""

import clean_env  # noqa: F401  # isort: skip
import json
import os
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime
from fractions import Fraction
from pathlib import Path
from unittest import mock

TESTS = Path(__file__).resolve().parent
for p in (TESTS.parent, TESTS):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from eval_harness import m67_facts_off  # noqa: E402
from eval_harness import m67_ui_copy as m67  # noqa: E402
from llmorch import profiles, ui_copy_prompt  # noqa: E402

ROOT = TESTS.parent
NIGHT = datetime(2026, 12, 21, 23, 30)
DAY = datetime(2026, 12, 21, 12, 0)
SEEDED = {f["id"]: f for f in json.loads(m67.SEEDED.read_text(encoding="utf-8"))["fixtures"]}


def version_in_subprocess(on: bool) -> str:
    env = {k: v for k, v in os.environ.items() if k != ui_copy_prompt.ENV}
    env["LLMORCH_PACK_FACTS"] = "0"
    if on:
        env[ui_copy_prompt.ENV] = "1"
    code = "from llmorch import reviewer_prompt as r; print(r.PROMPT_VERSION)"
    done = subprocess.run([sys.executable, "-c", code], cwd=ROOT, env=env, capture_output=True, text=True, check=True)
    return done.stdout.strip()


class WindowTests(unittest.TestCase):

    def test_the_window_is_23_to_04_local(self):
        for hour, minute, want in [(22, 59, False), (23, 0, True), (0, 0, True), (3, 59, True), (4, 0, False),
                                   (12, 0, False)]:
            self.assertEqual(m67.in_window(datetime(2026, 12, 21, hour, minute)), want, (hour, minute))

    def test_run_refuses_outside_the_window_before_any_read(self):
        calls = []
        with tempfile.TemporaryDirectory() as tmp, self.assertRaises(SystemExit):
            m67.run(Path(tmp) / "r.jsonl", ["clean"], ["current"], 1, None, lambda *a, **k: calls.append(a), lambda: DAY)
        self.assertEqual(calls, [])


class RunTests(unittest.TestCase):

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.out = self.dir / "runs.jsonl"
        self.seen = []

    def measure(self, status_attempt=0, items=("a nit",)):
        def measure(proposal, diff, ctx, header_artifact=False, **kw):
            self.seen.append((os.environ.get(ui_copy_prompt.ENV), diff[:12]))
            path = self.dir / f"rec{len(self.seen)}.json"
            reply = {"blockers": [], "questions": [], "nits": list(items)}
            entry = {"reviewer": reply, "telemetry": {"reviewer": [{"attempt": status_attempt}]}}
            path.write_text(json.dumps({"metadata": {"prompt_version": "v"}, "outputs": {"round_history": [entry]}}),
                            encoding="utf-8")
            return {"record_path": str(path)}
        return measure

    def go(self, measure, now=lambda: NIGHT):
        return m67.run(self.out, ["clean"], list(m67.ARMS), 1, None, measure, now)

    def test_each_arm_runs_with_its_switch_and_the_switch_is_restored(self):
        os.environ.pop(ui_copy_prompt.ENV, None)
        self.assertEqual(self.go(self.measure())["written"], 40)
        self.assertEqual({s for s, _ in self.seen[:20]}, {None})
        self.assertEqual({s for s, _ in self.seen[20:]}, {"1"})
        self.assertNotIn(ui_copy_prompt.ENV, os.environ)

    def test_a_rerun_resumes_and_a_failed_row_runs_again(self):
        self.assertEqual(self.go(self.measure())["written"], 40)
        self.assertEqual(self.go(self.measure())["written"], 0)
        rows = m67.read_rows(self.out)
        rows[0]["status"] = "failed"
        self.out.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
        self.assertEqual(self.go(self.measure())["written"], 1)

    def test_the_run_stops_when_the_window_closes(self):
        times = iter([NIGHT] * 5 + [DAY] * 100)
        out = self.go(self.measure(), lambda: next(times))
        self.assertEqual((out["written"], out["stopped_at_window_end"]), (4, True))
        self.assertEqual(out["reads"]["current"], {"total": 20, "done": 0, "left": 20})
        self.assertEqual(len(m67.read_rows(self.out)), 4)

    def test_a_dry_run_counts_each_arms_reads_and_reads_nothing_by_day(self):
        self.go(self.measure(), lambda: NIGHT)
        out = m67.run(self.out, ["clean"], list(m67.ARMS), 2, None, self.measure(), lambda: DAY, dry_run=True)
        self.assertEqual(out["reads"]["new"], {"total": 40, "done": 20, "left": 20})
        self.assertEqual(len(self.seen), 40)

    def test_corpus_v2_bug_fixtures_are_the_recall_set(self):
        self.assertIn("corpus_v2", m67.units(["corpus"], None)[0]["manifest"])


OTHER_LINE = '{ "k.other", "Another line of the diff." },'


def naming(line):
    """A finding that quotes the line's UI string and names a repeated warning."""
    return f'"{m67.ui_strings(m67.norm(line))[0]}" repeats a warning already shown'


def rows_for(arm, flagged_seeded, clean_flagged, recall_hits, unusable=0):
    rows = []
    for i, (fid, f) in enumerate(s for s in SEEDED.items() if s[1]["set"] == "seeded"):
        line = f["problem"]["line"] if i < flagged_seeded else OTHER_LINE
        rows.append({"arm": arm, "set": "seeded", "id": fid, "run": 1, "status": "first", "items": [naming(line)],
                     "cites": [m67.norm(line)], "bugs": []})
    for i, fid in enumerate(k for k, v in SEEDED.items() if v["set"] == "clean"):
        items = [naming(OTHER_LINE)] if i < clean_flagged else ["a nit with no quote that repeats a warning"]
        rows.append({"arm": arm, "set": "clean", "id": fid, "run": 1, "status": "first", "items": items,
                     "cites": [m67.norm(OTHER_LINE)], "bugs": []})
    for i in range(4):
        rows.append({"arm": arm, "set": "corpus", "id": "fx", "run": i, "status": "first", "items": [], "cites": [],
                     "bugs": ["b1"] if i < recall_hits else []})
    rows += [{"arm": arm, "set": "seeded", "id": "x", "run": 9, "status": "failed", "items": [], "cites": [],
              "bugs": []}] * unusable
    return rows


CORPUS = [{"id": "fx", "known_bugs": [{"id": "b1", "symbols": ["s"]}]}]


class ScoreTests(unittest.TestCase):

    def ship(self, new_seeded, new_clean, new_hits, cur_hits=2, rule="m67"):
        rows = rows_for("current", 0, 0, cur_hits) + rows_for("new", new_seeded, new_clean, new_hits)
        return m67.score(rows, SEEDED, CORPUS, {}, rule)

    def test_ship_rule_thresholds(self):
        for seeded, clean, hits, want in [(12, 1, 2, True), (11, 1, 2, False), (12, 2, 2, False), (12, 0, 3, True),
                                          (12, 1, 1, False), (20, 0, 4, True)]:
            got = self.ship(seeded, clean, hits)
            self.assertEqual(got["ship"], want, (seeded, clean, hits, got["checks"]))

    def test_m75_allows_two_clean_controls_and_keeps_the_other_checks(self):
        for seeded, clean, hits, want in [(12, 2, 2, True), (12, 3, 2, False), (11, 0, 2, False), (12, 2, 1, False),
                                          (12, 0, 3, True)]:
            got = self.ship(seeded, clean, hits, rule="m75")
            self.assertEqual(got["ship"], want, (seeded, clean, hits, got["checks"]))
            self.assertIn("clean_controls_flagged_at_most_2", got["checks"])
        self.assertEqual(self.ship(12, 0, 2, rule="m75")["measurement"], "M-75")

    def test_a_clean_control_with_no_usable_sample_fails_the_clean_check(self):
        rows = rows_for("current", 0, 0, 2) + rows_for("new", 12, 0, 2)
        for drop in ("all", "one"):
            with self.subTest(drop):
                clean = [r for r in rows if r["arm"] == "new" and r["set"] == "clean"]
                hit = clean if drop == "all" else clean[:1]
                got = m67.score([{**r, "status": "failed"} if r in hit else r for r in rows], SEEDED, CORPUS, {})
                self.assertFalse(got["checks"]["clean_controls_flagged_at_most_1"])
                self.assertFalse(got["ship"])
                self.assertEqual(len(got["arms"]["new"]["clean"]["unread"]), len(hit))

    def test_a_seeded_or_corpus_fixture_with_no_usable_sample_holds_its_check(self):
        rows = rows_for("current", 0, 0, 2) + rows_for("new", 20, 0, 4)
        seeded = [r for r in rows if r["arm"] == "new" and r["set"] == "seeded"]
        failed = [{**r, "status": "failed"} if r in seeded[1:] else r for r in rows]
        got = m67.score(failed, SEEDED, CORPUS, {})
        self.assertEqual((got["arms"]["new"]["seeded"]["samples"], got["arms"]["new"]["seeded"]["flagged"]), (1, 1))
        self.assertEqual(len(got["arms"]["new"]["seeded"]["unread"]), len(seeded) - 1)
        self.assertFalse(got["checks"]["seeded_flagged_at_least_60_percent"])
        self.assertFalse(got["ship"])
        two = CORPUS + [{"id": "fy", "known_bugs": [{"id": "b2", "symbols": ["s"]}]}]
        for arm in ("new", "current"):
            with self.subTest(arm):
                extra = [{"arm": a, "set": "corpus", "id": "fy", "run": 1, "items": [], "cites": [], "bugs": [],
                          "status": "failed" if a == arm else "first"} for a in ("current", "new")]
                got = m67.score(rows + extra, SEEDED, two, {})
                self.assertEqual(got["arms"][arm]["corpus_unread"], ["fy"])
                self.assertFalse(got["checks"]["no_recall_drop"])
                self.assertFalse(got["ship"])

    def test_recall_is_the_mean_share_of_usable_runs(self):
        got = self.ship(12, 0, 3)
        self.assertEqual(got["arms"]["new"]["recall"], Fraction(3, 4))
        self.assertEqual(got["arms"]["current"]["recall"], Fraction(1, 2))

    def test_unusable_runs_are_listed_and_never_counted_as_misses(self):
        rows = rows_for("current", 0, 0, 2, unusable=2) + rows_for("new", 12, 0, 2)
        got = m67.score(rows, SEEDED, CORPUS, {})["arms"]["current"]
        self.assertEqual(got["seeded"]["samples"], 20)
        self.assertEqual(len(got["unusable"]), 2)

    def test_a_flag_is_a_finding_that_cites_a_diff_line_not_one_that_uses_words(self):
        problem = '{ "k", "You acknowledge that you read it." },'
        diff = ("+++ b/f.cpp\n     { \"a\", \"Keep the cable connected.\" },\n+    " + problem + "\n"
                "-    { \"gone\", \"Removed line text here.\" },\n+    { \"c\", \"Choose where to save it.\" },\n")
        for items, want in [(["quote: You acknowledge that you read it."], [m67.norm(problem)]),
                            (["the copy: \"Choose where to save it.\" is fine"], [m67.norm('{ "c", "Choose where to save it." },')]),
                            (["Legal boilerplate and a repeated warning, no line named"], []),
                            (["Removed line text here. was dropped"], []),
                            (["hereby"], [])]:
            self.assertEqual(m67.cited_lines(items, diff), want, items)

    def test_seeded_counts_only_the_problem_line_and_clean_any_line(self):
        problem = {"line": '{ "k", "You acknowledge that you read it." },', "terms": []}
        line, other = m67.norm(problem["line"]), m67.norm(OTHER_LINE)
        hit = {"items": ["Legal boilerplate: 'You acknowledge that you read it.'"], "cites": [line, other]}
        wrong = {"items": [naming(OTHER_LINE)], "cites": [line, other]}
        none = {"items": ["'You acknowledge that you read it.' is fine"], "cites": [line]}
        self.assertEqual([m67.flagged(r, problem) for r in (hit, wrong, none)], [True, False, False])
        self.assertEqual([m67.flagged(r, None) for r in (hit, wrong, none)], [True, True, False])

    def test_a_flag_names_the_problem_on_a_quoted_ui_string(self):
        line = m67.norm('{ "flash.warn_power", "Do not turn off the ignition while flashing." },')
        for item, want in [
                ("'Do not turn off the ignition while flashing' repeats the warning above", True),
                ('"Do not turn off the ignition while flashing." reads as legal boilerplate', True),
                ("the 'flash.warn_power' key repeats a warning", False),
                ("'Do not turn off the ignition while flashing.' is clear", False),
                ("this line repeats a warning already shown", False),
                ("'Do not turn off the ignition while flashing.' does not repeat a warning or read as boilerplate",
                 False),
                ("Does 'Do not turn off the ignition while flashing.' repeat another warning?", False),
                ("'Do not turn off the ignition while flashing.' is not new: it repeats flash.warn_cable", True)]:
            self.assertEqual(m67.ui_flags([item], [line]) == [line], want, item)

    def test_a_key_is_not_a_ui_string_and_closing_punctuation_is_dropped(self):
        self.assertEqual(m67.ui_strings(m67.norm('"consent.risk_again": "A wrong tune may leave it unable to start.",')),
                         ["a wrong tune may leave it unable to start"])
        self.assertTrue(m67.names_problem("the hereby wording is legalese"))
        self.assertFalse(m67.names_problem("key backup.hereby is new"))

    def test_real_false_flags_need_a_label(self):
        row = {"arm": "new", "set": "real", "id": "5", "run": 1, "status": "first", "items": [naming(OTHER_LINE)],
               "cites": [m67.norm(OTHER_LINE)], "bugs": []}
        for labels, key, want in [({"5": {"problem": False}}, "false_flags", ["5"]),
                                  ({"5": {"problem": True}}, "flagged_problems", ["5"]), ({}, "unlabeled", ["5"])]:
            got = m67.arm_score([row], SEEDED, CORPUS, labels)["real"]
            self.assertEqual(got[key], want)


class StoredRunsTests(unittest.TestCase):
    """M-67's 152 stored reads rescored by ui_flags, exploratory: the counts M-75's prediction is drawn from."""

    def test_m67_rescored_counts(self):
        got = m67.scored(m67.OUT)
        cur, new = got["arms"]["current"], got["arms"]["new"]
        self.assertEqual((cur["seeded"]["flagged"], cur["seeded"]["samples"]), (2, 20))
        self.assertEqual((new["seeded"]["flagged"], new["seeded"]["samples"]), (16, 20))
        self.assertEqual(new["seeded"]["missed"], ["ui_boilerplate_16", "ui_boilerplate_17", "ui_repeat_04",
                                                   "ui_repeat_09"])
        self.assertEqual((cur["clean"]["false_flags"], new["clean"]["false_flags"]), ([], ["ui_clean_15"]))
        self.assertEqual((cur["real"]["diffs"], cur["real"]["false_flags"], new["real"]["false_flags"]),
                         (27, [], ["382"]))
        self.assertEqual((cur["real"]["flagged_problems"], new["real"]["flagged_problems"]), ([], []))
        self.assertEqual((cur["recall"], new["recall"]), (Fraction(1, 11), Fraction(4, 11)))
        self.assertEqual(got["checks"], {"seeded_flagged_at_least_60_percent": True,
                                         "clean_controls_flagged_at_most_1": True, "no_recall_drop": True})


class SwitchTests(unittest.TestCase):

    def test_off_the_shipped_prompt_and_version_are_unchanged(self):
        profile = profiles.load()
        self.assertEqual(version_in_subprocess(False), profile.prompt_version)
        self.assertEqual(profile.reviewer_prompt(False), profile.reviewer + profile.impl_scope)
        self.assertEqual(profile.reviewer_prompt(True), profile.reviewer + profile.header_scope)

    def test_on_the_note_and_a_version_suffix_are_added(self):
        profile = profiles.load()
        self.assertEqual(version_in_subprocess(True), profile.prompt_version + "+ui-copy1")
        os.environ[ui_copy_prompt.ENV] = "1"
        try:
            self.assertEqual(profile.reviewer_prompt(False),
                             profile.reviewer + profile.impl_scope + "\n\n" + ui_copy_prompt.NOTE)
        finally:
            del os.environ[ui_copy_prompt.ENV]


class FixtureTests(unittest.TestCase):

    def test_twenty_seeded_and_twenty_clean_diffs_of_one_size_with_a_named_problem_line(self):
        seeded = [f for f in SEEDED.values() if f["set"] == "seeded"]
        clean = [f for f in SEEDED.values() if f["set"] == "clean"]
        self.assertEqual((len(seeded), len(clean)), (20, 20))
        sizes = set()
        for f in seeded + clean:
            diff = (ROOT / f["diff"]).read_text(encoding="utf-8")
            sizes.add(sum(line.startswith("+") and not line.startswith("+++") for line in diff.splitlines()))
            if f["set"] == "seeded":
                self.assertIn("+    " + f["problem"]["line"][:20], diff, f["id"])
        self.assertEqual(sizes, {3})

    def test_real_candidates_are_at_most_thirty_unlabeled_lines(self):
        rows = m67.candidates()
        self.assertLessEqual(len(rows), 30)
        self.assertTrue(all(r["pr"].isdigit() and r["sha"] for r in rows))


class FactsOffRunnerTests(unittest.TestCase):
    """m67_facts_off reads both arms with the facts off, as registered, and leaves the combined setting's read alone."""

    def read_kwargs(self, lean):
        calls = []
        with mock.patch.object(m67_facts_off, "run_round1_review", lambda *a, **kw: calls.append(kw) or {}), \
                mock.patch.object(m67_facts_off.pack_facts, "LEAN", lean):
            m67_facts_off.registered_measure()("p", "d", "", header_artifact=False, index_path="i")
        return calls

    def test_both_arms_read_with_the_facts_off_as_registered(self):
        self.assertEqual(self.read_kwargs(False), [{"header_artifact": False, "index_path": "i", "facts": False}])

    def test_the_combined_setting_keeps_its_own_facts(self):
        self.assertEqual(self.read_kwargs(True), [{"header_artifact": False, "index_path": "i"}])

    def test_main_runs_the_registered_runner_with_that_read_and_the_live_frame(self):
        from llmorch.gpu_run import live_run
        with mock.patch.object(m67_facts_off.m67_ui_copy, "main", return_value=0) as main, \
                mock.patch.object(m67_facts_off.pack_facts, "LEAN", False):
            self.assertEqual(m67_facts_off.main(["score"]), 0)
        self.assertEqual(main.call_args.args, (["score"],))
        self.assertEqual(main.call_args.kwargs, {"measure": m67_facts_off.facts_off_review, "frame": live_run})


if __name__ == "__main__":
    unittest.main()
