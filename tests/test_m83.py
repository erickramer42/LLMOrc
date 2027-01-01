"""Tests of M-83's separate UI-copy read, its runner, score and run in a debate, and the bug read's pinned prompt; no network."""

import clean_env  # noqa: F401  # isort: skip
import contextlib
import hashlib
import json
import os
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from typing import Optional
from unittest import mock

import requests

TESTS = Path(__file__).resolve().parent
for p in (TESTS.parent, TESTS):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from eval_harness import m67_ui_copy as m67  # noqa: E402
from eval_harness import m83_ui_copy_read as m83  # noqa: E402
from llmorch import debate, gpu_guard, profiles, ui_copy_prompt, ui_copy_read  # noqa: E402
from support import ENGINEER_CLEAN, REVIEWER_CLEAN, FakeResp, NoSleep, fake_ollama, transcripts  # noqa: E402

ROOT = TESTS.parent
NIGHT = datetime(2026, 12, 28, 23, 30)
DAY = datetime(2026, 12, 28, 12, 0)
BUG_VERSION = "v11.4-marked-intent"
BUG_PROMPT_SHA256 = {False: "dd515e32f17e9653afd2b1315a0d8a133a2db652add7dc6f60243c004230c368",
                     True: "203b8c295bc62e3389180e6cd6cfadcdc6b52c5be6b4d0da8694bd5e509a3547"}
M67_AT_REGISTRATION_SHA256 = "942930e2340ead6b67ffc24a0b0e2cbe906bcd4870b0991f7e3a4bc231edc31e"
SEEDED = {f["id"]: f for f in m83.fixtures()}
QML = ("diff --git a/app/qml/Page{pr}.qml b/app/qml/Page{pr}.qml\n--- a/app/qml/Page{pr}.qml\n"
       "+++ b/app/qml/Page{pr}.qml\n@@ -1,2 +1,3 @@\n Item {{\n"
       "+    text: qsTr(\"Keep the cable in for pull request {pr}.\")\n }}\n")
OTHER = "diff --git a/core/src/run.cpp b/core/src/run.cpp\n--- a/core/src/run.cpp\n+++ b/core/src/run.cpp\n+int x;\n"


def fetch(repo, sha, specs):
    pr = next(c["pr"] for c in m67.candidates() if c["sha"] == sha)
    return OTHER + QML.format(pr=pr)


def quote(line: str) -> str:
    """A finding that quotes the line's longest literal and names a repeated warning: a flag under m67.flagged."""
    lit = max(m67.LITERAL.findall(line), key=len)
    return f'The line "{lit}" repeats a warning already shown above.'


def added_ui_line(diff: str) -> str:
    return next(x[1:] for x in diff.splitlines() if x.startswith("+") and not x.startswith("+++")
                and m67.ui_strings(x[1:]))


def bug_read_in_subprocess(read: Optional[str] = None) -> dict:
    env = {k: v for k, v in os.environ.items() if not k.startswith(("LLMORCH_", "LLMORC_"))}
    env["LLMORCH_PACK_FACTS"] = "0"
    if read is not None:
        env[ui_copy_read.ENV] = read
    code = ("import hashlib, json\nfrom eval_harness import m83_ui_copy_read\nfrom llmorch import ui_copy_read\n"
            "from llmorch import profiles, reviewer_prompt\np = profiles.load()\n"
            "print(json.dumps({'version': reviewer_prompt.PROMPT_VERSION, 'impl': hashlib.sha256("
            "p.reviewer_prompt(False).encode()).hexdigest(), 'header': hashlib.sha256("
            "p.reviewer_prompt(True).encode()).hexdigest()}))")
    done = subprocess.run([sys.executable, "-c", code], cwd=ROOT, env=env, capture_output=True, text=True, check=True)
    return json.loads(done.stdout)


class PromptTests(unittest.TestCase):

    def test_the_prompt_is_the_note_unchanged_and_one_line_asking_for_a_json_list(self):
        self.assertEqual(ui_copy_read.LABEL, "ui-copy-read1")
        self.assertEqual(ui_copy_read.SYSTEM, ui_copy_prompt.NOTE + "\n" + ui_copy_read.ASK)
        self.assertNotIn("\n", ui_copy_read.ASK)
        self.assertIn("JSON list", ui_copy_read.ASK)

    def test_no_reviewer_template_scope_or_layer_text_goes_in(self):
        profile = profiles.load()
        for text in (profile.reviewer, profile.impl_scope, profile.header_scope):
            self.assertNotIn(text.strip()[:80], ui_copy_read.SYSTEM)
        system, user = ui_copy_read.prompt(OTHER + QML.format(pr=1))
        self.assertEqual(system, ui_copy_read.SYSTEM)
        self.assertEqual(user, QML.format(pr=1))

    def test_the_input_keeps_only_files_the_ui_sources_globs_match(self):
        globs = ui_copy_read.ui_globs()
        self.assertEqual(globs, [s["glob"] for s in json.loads(m67.LANES.read_text(encoding="utf-8"))
                                 ["prose"]["ui_sources"]])
        keep = ["core/src/consent_lines.cpp", "core/src/a/b/consent_lines.cpp", "cli/x_lines.h", "cli/a/x_lines.cpp",
                "app/qml/A.qml", "app/qml/a/b/A.qml", "python/havne/consent.py"]
        drop = ["core/src/run.cpp", "app/A.qml", "cli/x_lines.hpp", "python/havne/consent.pyc", "xcli/x_lines.h"]
        for path in keep + drop:
            diff = f"diff --git a/{path} b/{path}\n+x\n"
            self.assertEqual(ui_copy_read.narrow(diff, globs), diff if path in keep else "", path)

    def test_a_renamed_file_is_kept_when_either_path_matches(self):
        diff = "diff --git a/app/qml/Old.qml b/app/Old.qml\n+x\n"
        self.assertEqual(ui_copy_read.narrow(diff, ui_copy_read.ui_globs()), diff)

    def test_a_reply_parses_to_its_list_of_strings_or_none(self):
        cases = [('["a", "b"]', ["a", "b"]), ("[]", []), ('```json\n["a"]\n```', ["a"]),
                 ('Here: ["a"].', ["a"]), ('[{"nit": "a"}]', ['{"nit": "a"}']),
                 ('[{"nit": "Café ✓"}]', ['{"nit": "Café ✓"}']), ('{"nits": ["a"]}', None),
                 ("no nits", None), ("", None), ("[not json]", None)]
        for reply, want in cases:
            self.assertEqual(ui_copy_read.parse(reply), want, reply)


class BugReadHoldsTests(unittest.TestCase):

    def test_the_bug_prompts_bytes_and_prompt_version_hold_with_the_read_imported(self):
        for read in (None, "1"):
            self.assertEqual(bug_read_in_subprocess(read),
                             {"version": BUG_VERSION, "impl": BUG_PROMPT_SHA256[False],
                              "header": BUG_PROMPT_SHA256[True]}, read)

    def test_the_flag_module_is_the_one_registered(self):
        text = (ROOT / "eval_harness" / "m67_ui_copy.py").read_bytes().replace(b"\r\n", b"\n")
        self.assertEqual(hashlib.sha256(text).hexdigest(), M67_AT_REGISTRATION_SHA256)


class SampleTests(unittest.TestCase):

    def test_the_sample_is_20_seeded_20_clean_and_the_27_real_m75_read_usably(self):
        sets = [f["set"] for f in SEEDED.values()]
        self.assertEqual((sets.count("seeded"), sets.count("clean")), (20, 20))
        real = [c["pr"] for c in m83.real_candidates()]
        self.assertEqual(len(real), 27)
        self.assertNotIn("60", real)
        self.assertNotIn("141", real)
        m75 = {r["id"] for r in m67.read_rows(m67.FIXTURES / "m75_runs.jsonl")
               if r["set"] == "real" and r["status"] not in m67.UNUSABLE}
        self.assertEqual(set(real), m75)

    def test_every_fixture_diff_touches_a_ui_copy_source(self):
        todo = m83.units("repo", fetch)
        self.assertEqual(len(todo), 67)
        for u in todo:
            self.assertTrue(u["diff"].startswith("diff --git a/"), u["id"])
            self.assertNotIn("core/src/run.cpp", u["diff"], u["id"])

    def test_a_diff_with_no_ui_copy_file_fails_before_any_read(self):
        with self.assertRaises(ValueError):
            m83.units("repo", lambda repo, sha, specs: OTHER)
        with self.assertRaises(ValueError):
            m83.units(None, fetch)


class RunTests(unittest.TestCase):

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.out = self.dir / "runs.jsonl"
        self.calls = []

    def model(self, replies=None, error=None):
        def measure(system, user):
            self.calls.append(user)
            reply = replies(len(self.calls)) if replies else "[]"
            return reply, {"error": error, "wall_s": 2.0}
        return measure

    def guarded(self, reads):
        """A model that answers `reads` calls, then closes the GPU guard as a queued build does and fails."""
        self.addCleanup(gpu_guard.reset)

        def measure(system, user):
            self.calls.append(user)
            if len(self.calls) <= reads:
                return "[]", {"error": None, "wall_s": 2.0}
            gpu_guard.close("a build was queued")
            return "", {"error": f"GPU window closed: {gpu_guard.closed()}"}
        return measure

    def go(self, measure, now=lambda: DAY, records=None):
        return m83.run(self.out, "repo", measure, now, fetch, records=records or self.dir / "records")

    def test_a_fake_run_writes_67_rows_in_m75s_form(self):
        got = self.go(self.model())
        self.assertEqual((got["written"], got["left"], got["gpu_closed"]), (67, 67, None))
        self.assertNotIn("stopped_at_window_end", got)
        rows = m67.read_rows(self.out)
        self.assertEqual(len(rows), 67)
        m75 = m67.read_rows(m67.FIXTURES / "m75_runs.jsonl")[0]
        for row in rows:
            self.assertLessEqual(set(m75), set(row))
            self.assertEqual((row["arm"], row["run"], row["status"], row["prompt_version"], row["bugs"]),
                             ("ui-copy-read1", 1, "first", "ui-copy-read1", []))
            rec = json.loads(Path(row["record_path"]).read_text(encoding="utf-8"))
            self.assertEqual(rec["system"], ui_copy_read.SYSTEM)
        self.assertEqual(len(self.calls), 67)

    def test_a_stopped_run_resumes_with_no_row_twice(self):
        got = self.go(self.guarded(30))
        self.assertEqual((got["written"], got["gpu_closed"]), (30, "a build was queued"))
        gpu_guard.reset()
        got = self.go(self.model())
        self.assertEqual((got["written"], got["left"]), (37, 37))
        keys = [m67.row_key(r) for r in m67.read_rows(self.out)]
        self.assertEqual((len(keys), len(set(keys))), (67, 67))
        self.assertEqual(self.go(self.model())["written"], 0)

    def test_a_refused_read_is_retried_and_its_row_says_so(self):
        self.go(self.model(lambda n: "I cannot" if n == 1 else '["a"]'))
        rows = m67.read_rows(self.out)
        self.assertEqual((rows[0]["status"], rows[0]["attempts"], rows[0]["items"], rows[0]["wall_s"]),
                         ("retry", 2, ["a"], 4.0))
        self.assertEqual({r["status"] for r in rows[1:]}, {"first"})

    def test_a_read_refused_every_time_is_read_again_on_resume(self):
        self.go(self.model(lambda n: "no list" if n <= 3 else "[]"))
        rows = m67.read_rows(self.out)
        self.assertEqual((rows[0]["status"], rows[0]["attempts"]), ("refused", 3))
        self.calls.clear()
        self.assertEqual(self.go(self.model())["written"], 1)
        rows = m67.read_rows(self.out)
        self.assertEqual((rows[-1]["id"], rows[-1]["status"]), (rows[0]["id"], "first"))

    def test_a_failed_call_is_failed_not_refused(self):
        self.go(self.model(error="timeout after 1800s"))
        self.assertEqual({r["status"] for r in m67.read_rows(self.out)}, {"failed"})

    def test_a_closed_gpu_window_stops_the_run_with_no_row_for_the_diff_it_stopped_on(self):
        got = self.go(self.guarded(4))
        self.assertEqual((got["written"], got["gpu_closed"]), (4, "a build was queued"))
        self.assertEqual(len(self.calls), 5)
        self.assertEqual([r["status"] for r in m67.read_rows(self.out)], ["first"] * 4)
        self.assertEqual(len(list((self.dir / "records").iterdir())), 4)
        got = self.go(self.model())
        self.assertEqual((got["written"], got["gpu_closed"]), (0, "a build was queued"))
        self.assertEqual(len(self.calls), 5)

    def test_a_row_keeps_a_record_under_the_repository_relative(self):
        with mock.patch.object(m83, "ROOT", self.dir):
            self.go(self.model(), records=self.dir / "coach_artifacts")
        row = m67.read_rows(self.out)[0]
        self.assertFalse(Path(row["record_path"]).is_absolute())
        self.assertEqual(Path(row["record_path"]).parts[0], "coach_artifacts")
        self.assertTrue((self.dir / row["record_path"]).is_file())
        self.assertEqual(m83.record_ref(m83.RECORDS / "x.json"), str(Path("coach_artifacts") / "x.json"))

    def test_a_read_starts_at_a_daytime_hour_and_at_night_alike(self):
        for hour in (DAY, NIGHT):
            self.calls.clear()
            self.out.unlink(missing_ok=True)
            got = self.go(self.model(), now=lambda hour=hour: hour)
            self.assertEqual((got["written"], len(self.calls)), (67, 67), hour)
        self.assertEqual(len(m67.read_rows(self.out)), 67)

    def test_a_dry_run_reads_nothing(self):
        got = m83.run(self.out, "repo", self.model(), lambda: DAY, fetch, dry_run=True)
        self.assertEqual((got["written"], got["left"], got["missing"]), (0, 67, []))
        self.assertEqual(len(set(got["to_read"])), 67)
        self.assertEqual([x.split("/")[0] for x in got["to_read"]].count("real"), 27)
        self.assertEqual(self.calls, [])
        self.assertFalse(self.out.exists())

    def test_a_dry_run_lists_only_the_reads_left_and_none_missing_after_a_partial_run(self):
        self.go(self.guarded(10))
        got = m83.run(self.out, "repo", self.model(), lambda: DAY, fetch, dry_run=True)
        self.assertEqual((got["reads"], got["left"], len(got["to_read"]), got["missing"]), (67, 57, 57, []))
        done = {f"{r['set']}/{r['id']}" for r in m67.read_rows(self.out)}
        self.assertEqual(done & set(got["to_read"]), set())

    def test_a_dry_run_names_a_registered_diff_lost_from_the_fixture_files(self):
        first, fixtures = m83.fixtures()[0], m83.fixtures()[1:]
        last, candidates = m83.real_candidates()[-1], m83.real_candidates()[:-1]
        with mock.patch.object(m83, "fixtures", lambda: fixtures), \
                mock.patch.object(m83, "real_candidates", lambda: candidates):
            got = m83.run(self.out, "repo", self.model(), lambda: DAY, fetch, dry_run=True)
        self.assertEqual((got["left"], got["missing"]),
                         (65, [f"{first['set']}/{first['id']}", f"real/{last['pr']}"]))

    def test_the_pinned_sample_is_the_one_the_fixture_files_hold(self):
        files = [(f["set"], f["id"]) for f in m83.fixtures()] + [("real", c["pr"]) for c in m83.real_candidates()]
        self.assertEqual(files, m83.REGISTERED)
        self.assertEqual([s for s, _ in m83.REGISTERED].count("seeded"), 20)
        self.assertEqual([s for s, _ in m83.REGISTERED].count("clean"), 20)
        self.assertEqual(len(m83.REGISTERED), 67)


class ScoreTests(unittest.TestCase):

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.units = {u["diff"]: u for u in m83.units("repo", fetch)}

    def rows(self, seeded_hits: int, clean_hits: int, real_hits=("72", "382")):
        seeded = sorted(i for i, f in SEEDED.items() if f["set"] == "seeded")[:seeded_hits]
        clean = sorted(i for i, f in SEEDED.items() if f["set"] == "clean")[:clean_hits]

        def measure(system, user):
            u = self.units[user]
            if u["id"] in seeded:
                return json.dumps([quote(SEEDED[u["id"]]["problem"]["line"])]), {"error": None, "wall_s": 3.0}
            if u["id"] in clean or u["id"] in real_hits:
                return json.dumps([quote(added_ui_line(user))]), {"error": None, "wall_s": 1.0}
            return '["The copy reads fine."]', {"error": None, "wall_s": 1.0}
        out = self.dir / f"r{seeded_hits}_{clean_hits}.jsonl"
        m83.run(out, "repo", measure, lambda: NIGHT, fetch, records=self.dir / "records")
        return m67.read_rows(out)

    def score(self, rows):
        return m83.score(rows, SEEDED, m67.load_labels(), [c["pr"] for c in m83.real_candidates()])

    def test_both_lines_met(self):
        got = self.score(self.rows(20, 2))
        self.assertEqual((got["seeded"]["flagged"], got["seeded"]["of"], len(got["clean"]["false_flags"])), (20, 20, 2))
        self.assertEqual(got["checks"], {"seeded_flagged_at_least_60_percent": True,
                                         "clean_controls_flagged_at_most_2": True})
        self.assertTrue(got["ship"])
        self.assertEqual((got["measurement"], got["registration"], got["label"]), ("M-83", "d414fbd", "ui-copy-read1"))

    def test_the_seeded_line_is_60_percent_of_20(self):
        self.assertTrue(self.score(self.rows(12, 0))["checks"]["seeded_flagged_at_least_60_percent"])
        got = self.score(self.rows(11, 0))
        self.assertEqual((got["seeded"]["flagged"], got["ship"]), (11, False))

    def test_three_clean_controls_flagged_miss_the_clean_line(self):
        got = self.score(self.rows(20, 3))
        self.assertEqual((got["checks"]["clean_controls_flagged_at_most_2"], got["ship"]), (False, False))

    def test_an_unread_seeded_diff_or_control_fails_its_line(self):
        rows = self.rows(20, 0)
        seeded_one = next(r for r in rows if r["set"] == "seeded")
        clean_one = next(r for r in rows if r["set"] == "clean")
        got = self.score([r for r in rows if r is not seeded_one])
        self.assertFalse(got["checks"]["seeded_flagged_at_least_60_percent"])
        got = self.score([dict(r, status="refused") if r is clean_one else r for r in rows])
        self.assertFalse(got["checks"]["clean_controls_flagged_at_most_2"])
        self.assertEqual(got["unusable"], [f"clean/{clean_one['id']}#1"])

    def test_the_real_set_is_reported_with_no_line(self):
        got = self.score(self.rows(0, 0))
        self.assertEqual(got["real"]["labeled_problems"], ["229", "234", "394", "72"])
        self.assertEqual((got["real"]["diffs"], got["real"]["labeled_no_problem"], got["real"]["unread"]), (27, 23, []))
        self.assertEqual((got["real"]["flagged_problems"], got["real"]["false_flags"]), (["72"], ["382"]))
        self.assertEqual(set(got["checks"]), {"seeded_flagged_at_least_60_percent", "clean_controls_flagged_at_most_2"})

    def test_flags_per_read_and_median_wall_time(self):
        got = self.score(self.rows(20, 0))
        self.assertEqual(got["flags_per_read"], {"seeded": 1.0, "clean": 0.0, "real": round(2 / 27, 2)})
        self.assertEqual(got["median_wall_s"], 1.0)


NIT = 'The line "Keep the cable in for pull request 1." repeats a warning already shown above.'
UI_DIFF = OTHER + QML.format(pr=1)


def review_view(result: dict, record: dict) -> dict:
    """What a review says, less its id, record path and the read's own keys."""
    meta = record["metadata"]
    return {"result": {k: v for k, v in result.items() if k not in ("debate_id", "decision_record_path", "ui_copy_nits")},
            "versions": (meta["prompt_version"], meta["judge_version"], meta["prompt_fingerprint"]),
            "outputs": sorted(k for k in record["outputs"] if k != "ui_copy_read"),
            "verdict": record["outputs"]["final_verdict"]}


class ReviewReadTests(NoSleep):
    """A debate runs the read once after its rounds only with the setting on and a UI-copy file in the diff; its nits
    never move the review (M-83's decision)."""

    def setUp(self):
        super().setUp()
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(tmp.name)

    def review(self, setting: Optional[str], diff: str = UI_DIFF, *read_replies):
        env = {k: v for k, v in os.environ.items() if k != ui_copy_read.ENV}
        if setting is not None:
            env[ui_copy_read.ENV] = setting
        with mock.patch.dict(os.environ, env, clear=True), \
                fake_ollama(REVIEWER_CLEAN, ENGINEER_CLEAN, *read_replies) as post:
            result = debate.run_debate("p", diff, "")
        record = json.loads(Path(result["decision_record_path"]).read_text(encoding="utf-8"))
        return result, record, post

    def test_off_sends_the_same_requests_and_keeps_no_read(self):
        base, base_record, base_post = self.review(None)
        self.assertEqual(base["final_verdict"], "APPROVED_FOR_MERGE")
        for setting in ("", "0", "true", "yes"):
            result, record, post = self.review(setting, UI_DIFF, FakeResp(json.dumps([NIT])))
            self.assertEqual(post.call_count, 2, setting)
            self.assertEqual(transcripts(post), transcripts(base_post), setting)
            self.assertNotIn("ui_copy_nits", result, setting)
            self.assertNotIn("ui_copy_read", record["outputs"], setting)
            self.assertEqual(review_view(result, record), review_view(base, base_record), setting)

    def test_a_diff_with_no_ui_copy_source_runs_no_read(self):
        headless = "--- a/app/qml/Page1.qml\n+++ b/app/qml/Page1.qml\n@@ -1 +1,2 @@\n Item {\n+    text: qsTr(\"x\")\n"
        for diff in (OTHER, headless):
            result, record, post = self.review("1", diff, FakeResp(json.dumps([NIT])))
            self.assertEqual(post.call_count, 2, diff)
            self.assertNotIn("ui_copy_nits", result, diff)
            self.assertNotIn("ui_copy_read", record["outputs"], diff)
        with mock.patch.dict(os.environ, {ui_copy_read.ENV: "1"}):
            self.assertEqual(ui_copy_read.review_read(UI_DIFF, Path("no-profile"), send=self.fail), {})

    def test_on_a_ui_copy_diff_the_read_adds_nits_and_nothing_else(self):
        base, base_record, base_post = self.review(None)
        for replies, calls in (([FakeResp(json.dumps([NIT]))], 1),
                               ([FakeResp("no nits"), FakeResp(f"Here:\n{json.dumps([NIT])}")], 2)):
            result, record, post = self.review("1", UI_DIFF, *replies)
            self.assertEqual(post.call_count, 2 + calls)
            self.assertEqual(transcripts(post)[:2], transcripts(base_post))
            sent = post.call_args_list[2].kwargs["json"]
            self.assertEqual((sent["model"], sent["messages"][0]["content"], sent["messages"][1]["content"]),
                             (ui_copy_read.MODEL, ui_copy_read.SYSTEM, QML.format(pr=1)))
            self.assertNotIn("format", sent)
            self.assertEqual(sent["options"]["temperature"], 0.7)
            self.assertEqual(result["ui_copy_nits"], [NIT])
            read = record["outputs"]["ui_copy_read"]
            self.assertEqual((read["label"], read["status"], read["nits"], len(read["calls"])),
                             (ui_copy_read.LABEL, "read", [NIT], calls))
            self.assertEqual(review_view(result, record), review_view(base, base_record))

    def test_a_failed_read_leaves_the_review_as_it_was(self):
        base, base_record, _ = self.review(None)
        down = requests.exceptions.ConnectionError("refused")
        cases = (("no reply", [down] * 3, None, 3), ("no list", [FakeResp("no nits")] * 3, None, 3),
                 ("raised", [], RuntimeError("boom"), 1))
        for why, replies, raised, calls in cases:
            with mock.patch.object(ui_copy_read, "chat", side_effect=raised) if raised else contextlib.nullcontext():
                result, record, post = self.review("1", UI_DIFF, *replies)
            self.assertEqual(post.call_count, 2 + len(replies), why)
            self.assertNotIn("ui_copy_nits", result, why)
            read = record["outputs"]["ui_copy_read"]
            self.assertEqual((read["status"], read["nits"], len(read["calls"])), ("failed", [], calls), why)
            self.assertEqual(review_view(result, record), review_view(base, base_record), why)


if __name__ == "__main__":
    unittest.main()
