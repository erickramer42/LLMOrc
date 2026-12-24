"""Tests of the hosted check of a stored blocker (ADR-0091): each verdict, a failed call, the cap, and the debate's setting off and on; no model."""

import clean_env  # noqa: F401  # isort: skip
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from llmorch import config, debate, hosted_check  # noqa: E402
from support import ENGINEER_CLEAN, QUOTE, QUOTED_DIFF, REVIEWER_CLEAN, NoSleep, fake_ollama, quoted  # noqa: E402

REASON = "memcpy copies msg->len bytes into buf with no bound on the length."
BLOCKER = "claim: memcpy overflows buf; file: core/src/x.cpp; quote: " + QUOTE


def cli(verdict, quote=QUOTE, reason=REASON, cost=0.04):
    answer = {"verdict": verdict, "quote": quote, "reason": reason}
    return {"result": json.dumps(answer), "total_cost_usd": cost, "is_error": False,
            "subtype": "success"}


class Runner:
    """Answers each call from a list of replies; an exception in it is raised."""

    def __init__(self, *replies):
        self.replies, self.calls = list(replies), []

    def __call__(self, system, user):
        self.calls.append((system, user))
        reply = self.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return reply


GARBLED = {"result": "I could not decide.", "total_cost_usd": 0.01, "is_error": False,
           "subtype": "success"}
CLI_ERROR = {"result": "overloaded", "total_cost_usd": 0.0, "is_error": True, "subtype": "error"}
TIMEOUT = subprocess.TimeoutExpired("hosted-cli", 300)

CASES = [
    ("supported", [cli("supported")], "supported", False, 1),
    ("refuted", [cli("refuted")], "refuted", True, 1),
    ("unclear", [cli("unclear", reason="The diff does not show who owns buf.")],
     "unclear", True, 1),
    ("the cli errors twice", [CLI_ERROR, CLI_ERROR], "failed", False, 2),
    ("a timeout twice", [TIMEOUT, TIMEOUT], "failed", False, 2),
    ("no parsable answer twice", [GARBLED, GARBLED], "failed", False, 2),
    ("an unparsable answer, then a refuted one", [GARBLED, cli("refuted")], "refuted", True, 2),
    ("a quote not in the diff is sent back, then fixed",
     [cli("supported", quote="free(buf);"), cli("supported")], "supported", False, 2),
    ("a hedged reason is sent back, then refuted",
     [cli("supported", reason="buf might overflow."), cli("refuted")], "refuted", True, 2),
    ("a short quote is sent back", [cli("supported", quote="buf"), cli("supported")],
     "supported", False, 2),
    ("a quote not in the diff twice", [cli("supported", quote="free(buf);")] * 2,
     "unverified", False, 2),
    ("a sent-back answer that fails", [cli("supported", quote="free(buf);"), TIMEOUT],
     "unverified", False, 2),
    ("a refuted quote not in the diff twice",
     [cli("refuted", quote="not in the diff", reason="it might be fine")] * 2,
     "unverified", False, 2),
    ("a refuted hedged reason is sent back, then fixed",
     [cli("refuted", reason="buf might be fine."), cli("refuted")], "refuted", True, 2),
    ("a refuted answer with no reason twice", [cli("refuted", reason="")] * 2, "unverified", False, 2),
    ("a refuted answer with a two-word reason twice", [cli("refuted", reason="Bounded already.")] * 2,
     "unverified", False, 2),
    ("a refuted reason hedged with words HEDGE_PATTERNS leaves out, twice",
     [cli("refuted", reason="This is probably fine; I guess the length is perhaps checked elsewhere, "
                            "presumably.")] * 2, "unverified", False, 2),
    ("a refuted answer sent back, then unclear",
     [cli("refuted", quote="not in the diff"), cli("unclear", reason="The diff does not show buf.")],
     "unverified", False, 2),
    ("a supported answer sent back, then unclear",
     [cli("supported", quote="free(buf);"), cli("unclear", reason="The diff does not show buf.")],
     "unverified", False, 2),
    ("a refuted answer with no reason, then a sound one", [cli("refuted", reason=""), cli("refuted")],
     "refuted", True, 2),
]

UNRELATED_DIFF = f"+++ b/core/src/x.cpp\n@@ -0,0 +1,2 @@\n+#include <string.h>\n+{QUOTE}\n"
PACK = "=== core/src/x.cpp ===\nstatic int unrelated_total = 0;\n"


class CheckerTests(unittest.TestCase):

    def test_each_verdict_and_each_failure_decides_the_blocker(self):
        for name, replies, verdict, demoted, calls in CASES:
            with self.subTest(name):
                runner = Runner(*replies)
                row = hosted_check.Checker(runner=runner).check(BLOCKER, QUOTED_DIFF, "")
                self.assertEqual((row["verdict"], row["demoted"], row["calls"]),
                                 (verdict, demoted, calls))
                self.assertEqual(len(runner.calls), calls)

    def test_a_refuting_quote_must_be_code_tied_to_the_finding(self):
        cases = [
            ("a diff line that shares no name with the finding", "#include <string.h>", "unverified"),
            ("a pack file header", "=== core/src/x.cpp ===", "unverified"),
            ("a pack line that shares no name with the finding", "static int unrelated_total = 0;", "unverified"),
            ("the finding's own line", QUOTE, "refuted"),
        ]
        for name, quote, verdict in cases:
            with self.subTest(name):
                runner = Runner(*[cli("refuted", quote=quote)] * 2)
                row = hosted_check.Checker(runner=runner).check(BLOCKER, UNRELATED_DIFF, PACK)
                self.assertEqual((row["verdict"], row["demoted"]), (verdict, verdict == "refuted"))

    def test_the_tie_ignores_keywords_short_names_and_the_finding_s_field_names(self):
        self.assertEqual(hosted_check.tie_names("claim: x is NULL; file: a.c; quote: if (p) return n;"), set())
        self.assertEqual(hosted_check.tie_names("memcpy(buf, n)"), {"memcpy", "buf"})

    def test_a_row_records_its_cost_and_time_and_the_checker_its_spend(self):
        checker = hosted_check.Checker(runner=Runner(GARBLED, cli("supported", cost=0.05)))
        row = checker.check(BLOCKER, QUOTED_DIFF, "")
        self.assertEqual((row["cost_usd"], round(checker.spent, 2), row["quote"]),
                         (0.06, 0.06, QUOTE))
        self.assertIsInstance(row["secs"], float)

    def test_the_call_gets_the_diff_the_pack_and_the_blocker_as_data(self):
        runner = Runner(cli("supported"))
        hosted_check.Checker(runner=runner).check(BLOCKER, QUOTED_DIFF, "PACK TEXT")
        system, user = runner.calls[0]
        self.assertIn(QUOTED_DIFF.rstrip("\n"), system)
        self.assertIn("PACK TEXT", system)
        self.assertEqual(user, "Finding:\nBEGIN DATA\n" + BLOCKER + "\nEND DATA\n")

    def test_the_cap_stops_calls_and_the_blocker_stays(self):
        runner = Runner(cli("supported", cost=0.5))
        checker = hosted_check.Checker(cap_usd=0.5, runner=runner)
        first = checker.check(BLOCKER, QUOTED_DIFF, "")
        second = checker.check(BLOCKER + " again", QUOTED_DIFF, "")
        self.assertEqual((first["verdict"], second["verdict"], second["demoted"], second["calls"]),
                         ("supported", "skipped", False, 0))
        self.assertEqual(len(runner.calls), 1)

    def test_a_blocker_raised_again_is_not_checked_again(self):
        runner = Runner(cli("refuted"))
        checker = hosted_check.Checker(runner=runner)
        checker.check(BLOCKER, QUOTED_DIFF, "")
        again = checker.check(BLOCKER, QUOTED_DIFF, "")
        self.assertEqual((again["verdict"], again["cost_usd"], len(runner.calls)),
                         ("refuted", 0.0, 1))


class SettingTests(unittest.TestCase):

    def test_the_command_is_the_setting_and_a_malformed_one_is_refused(self):
        good = '["hosted-cli", "-p", "--system-prompt-file", "{system_file}"]'
        for raw, expected in (("", []), (good, json.loads(good))):
            with self.subTest(raw), mock.patch.dict(os.environ, {"X_COMMAND": raw}):
                self.assertEqual(config._env_command("X_COMMAND"), expected)
        for raw in ("hosted-cli -p", '["hosted-cli", "-p"]', '["hosted-cli", 3, "{system_file}"]',
                    '{"a": "{system_file}"}'):
            with self.subTest(raw), mock.patch.dict(os.environ, {"X_COMMAND": raw}):
                with self.assertRaisesRegex(ValueError, "X_COMMAND: takes a JSON list"):
                    config._env_command("X_COMMAND")


class DebateTests(NoSleep):
    def setUp(self):
        super().setUp()
        self._cwd = os.getcwd()
        self._tmp = tempfile.TemporaryDirectory()
        os.chdir(self._tmp.name)

    def tearDown(self):
        os.chdir(self._cwd)
        self._tmp.cleanup()

    def run_debate(self, *answers, on=True, diff=QUOTED_DIFF, questions=()):
        rev = {**REVIEWER_CLEAN, "blockers": [quoted("memcpy overflows buf")],
               "questions": list(questions)}
        with mock.patch.object(config, "HOSTED_CHECK", on), \
                mock.patch.object(hosted_check, "run_cli", side_effect=Runner(*answers)) as run, \
                fake_ollama(*[rev, ENGINEER_CLEAN] * debate.MAX_DEBATE_ROUNDS):
            result = debate.run_debate("p", diff, "")
        record = json.loads(Path(result["decision_record_path"]).read_text(encoding="utf-8"))
        return result, record, run

    def test_with_the_setting_off_no_call_is_made_and_the_record_has_no_check(self):
        result, record, run = self.run_debate(on=False)
        self.assertEqual(run.call_count, 0)
        entry = record["outputs"]["round_history"][0]
        self.assertNotIn("hosted_check", entry)
        self.assertNotIn("hosted_check", record["metadata"])
        self.assertEqual(len(entry["reviewer"]["blockers"]), 1)
        self.assertEqual(result["final_verdict"], "MAX_ROUNDS_EXCEEDED - MANUAL_REVIEW_REQUIRED")

    def test_a_supported_blocker_stays_and_a_refuted_one_becomes_a_question(self):
        own = "Who frees buf?"
        for answer, verdict, blockers in ((cli("supported"), "supported", 1),
                                          (cli("refuted"), "refuted", 0)):
            with self.subTest(verdict):
                result, record, run = self.run_debate(*[answer] * debate.MAX_DEBATE_ROUNDS,
                                                      questions=[own])
                entry = record["outputs"]["round_history"][0]
                self.assertEqual(len(entry["reviewer"]["blockers"]), blockers)
                self.assertEqual(entry["reviewer"]["questions"],
                                 [own] if blockers else [own, BLOCKER])
                self.assertEqual([r["verdict"] for r in entry["hosted_check"]["rows"]], [verdict])
                self.assertEqual(entry["hosted_check"]["summary"]["cost_usd"], 0.04)
                self.assertEqual(record["metadata"]["hosted_check"]["version"],
                                 hosted_check.HOSTED_CHECK_VERSION)
                self.assertEqual(result["final_verdict"],
                                 "MAX_ROUNDS_EXCEEDED - MANUAL_REVIEW_REQUIRED" if blockers
                                 else "APPROVED_WITH_OPEN_QUESTIONS")

    def test_a_failed_check_keeps_the_blocker_and_is_counted(self):
        result, record, _ = self.run_debate(*[TIMEOUT] * (2 * debate.MAX_DEBATE_ROUNDS))
        entry = record["outputs"]["round_history"][0]
        self.assertEqual(len(entry["reviewer"]["blockers"]), 1)
        self.assertEqual(entry["hosted_check"]["summary"]["failed"], 1)
        self.assertEqual(result["final_verdict"], "MAX_ROUNDS_EXCEEDED - MANUAL_REVIEW_REQUIRED")

    def test_a_round_with_no_diff_checks_nothing_and_keeps_the_blocker(self):
        rev = {**REVIEWER_CLEAN, "blockers": ["a plain blocker"]}
        entry = hosted_check.check_round({"reviewer": rev}, "", "", hosted_check.Checker(
            runner=Runner()))
        self.assertEqual(entry["reviewer"]["blockers"], ["a plain blocker"])
        self.assertEqual(entry["hosted_check"]["rows"][0]["verdict"], "skipped")
