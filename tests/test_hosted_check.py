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
from llmorch.data_fence import fence  # noqa: E402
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
    ("supported", [cli("supported")], "supported", 1),
    ("refuted", [cli("refuted")], "refuted", 1),
    ("unclear", [cli("unclear", reason="The diff does not show who owns buf.")],
     "unclear", 1),
    ("the cli errors twice", [CLI_ERROR, CLI_ERROR], "failed", 2),
    ("a timeout twice", [TIMEOUT, TIMEOUT], "failed", 2),
    ("no parsable answer twice", [GARBLED, GARBLED], "failed", 2),
    ("an unparsable answer, then a refuted one", [GARBLED, cli("refuted")], "refuted", 2),
    ("a quote not in the diff is sent back, then fixed",
     [cli("supported", quote="free(buf);"), cli("supported")], "supported", 2),
    ("a hedged reason is sent back, then refuted",
     [cli("supported", reason="buf might overflow."), cli("refuted")], "refuted", 2),
    ("a short quote is sent back", [cli("supported", quote="buf"), cli("supported")],
     "supported", 2),
    ("a quote not in the diff twice", [cli("supported", quote="free(buf);")] * 2,
     "unverified", 2),
    ("a sent-back answer that fails", [cli("supported", quote="free(buf);"), TIMEOUT],
     "unverified", 2),
    ("a refuted quote not in the diff twice",
     [cli("refuted", quote="not in the diff", reason="it might be fine")] * 2,
     "unverified", 2),
    ("a refuted hedged reason is sent back, then fixed",
     [cli("refuted", reason="buf might be fine."), cli("refuted")], "refuted", 2),
    ("a refuted answer with no reason twice", [cli("refuted", reason="")] * 2, "unverified", 2),
    ("a refuted answer with a two-word reason twice", [cli("refuted", reason="Bounded already.")] * 2,
     "unverified", 2),
    ("a refuted reason hedged with words HEDGE_PATTERNS leaves out, twice",
     [cli("refuted", reason="This is probably fine; I guess the length is perhaps checked elsewhere, "
                            "presumably.")] * 2, "unverified", 2),
    ("a refuted answer sent back, then unclear",
     [cli("refuted", quote="not in the diff"), cli("unclear", reason="The diff does not show buf.")],
     "unverified", 2),
    ("a supported answer sent back, then unclear",
     [cli("supported", quote="free(buf);"), cli("unclear", reason="The diff does not show buf.")],
     "unverified", 2),
    ("a refuted answer with no reason, then a sound one", [cli("refuted", reason=""), cli("refuted")],
     "refuted", 2),
    ("a refuted reason of dots twice", [cli("refuted", reason=". . .")] * 2, "unverified", 2),
    ("a refuted reason of one word three times twice", [cli("refuted", reason="n/a n/a n/a")] * 2,
     "unverified", 2),
    ("a refuted reason with a look-alike letter twice", [cli("refuted", reason="It m\u0430y overflow buf.")] * 2,
     "unverified", 2),
    *[(f"a refuted reason hedged with {r!r} twice", [cli("refuted", reason=r)] * 2, "unverified", 2)
      for r in ("This should be fine in practice.", "It seems bounded by the caller.", "It looks like the bound holds.",
                "I suspect the caller checks it.", "As far as I can tell it is bounded.", "It is unlikely to overflow buf.",
                "I didn't check the caller, but buf is fine.")],
]

PACK = "=== core/src/x.cpp ===\nstatic int unrelated_total = 0;\n"
TIE_DIFF = ("+++ b/core/src/x.cpp\n@@ -0,0 +1,7 @@\n+#include <string.h>\n+#include \"core/src/log.h\"\n"
            "+// memcpy into buf when idle\n+static const char *kTag = \"memcpy of buf\";\n"
            f"+rememcpy(buf_table);\n+{QUOTE}\n+int line = 0;\n core/src/x.cpp | 6 ++++++\n")


class CheckerTests(unittest.TestCase):

    def test_each_verdict_and_each_failure_decides_the_blocker(self):
        for name, replies, verdict, calls in CASES:
            with self.subTest(name):
                runner = Runner(*replies)
                row = hosted_check.Checker(runner=runner).check(BLOCKER, QUOTED_DIFF, "")
                self.assertEqual((row["verdict"], row["demoted"], row["calls"]),
                                 (verdict, verdict == "refuted", calls))
                self.assertEqual(len(runner.calls), calls)

    def test_a_refuting_quote_must_be_code_tied_to_the_finding(self):
        index = "[core/src/x.cpp] (bridge): memcpy copies each msg into buf.\n"
        two_files = "=== core/src/a.cpp ===\nmemcpy(buf, n);\n=== core/src/b.cpp ===\nfree(buf);\n"
        fields = "line: 4; rule: buffer; issue: memcpy overflows; file: core/src/x.cpp; quote: " + QUOTE
        cases = [
            ("a diff line that shares no name with the finding", "#include <string.h>", PACK, BLOCKER, "unverified"),
            ("a pack file header", "=== core/src/x.cpp ===", PACK, BLOCKER, "unverified"),
            ("a pack line that shares no name with the finding", "static int unrelated_total = 0;", PACK, BLOCKER,
             "unverified"),
            ("the finding's own line", QUOTE, PACK, BLOCKER, "refuted"),
            ("a comment naming the finding's names", "// memcpy into buf when idle", PACK, BLOCKER, "unverified"),
            ("an include tied by the finding's path", '#include "core/src/log.h"', PACK, BLOCKER, "unverified"),
            ("a quote that starts inside an identifier", "memcpy(buf_table);", PACK, BLOCKER, "unverified"),
            ("names in a string literal", 'static const char *kTag = "memcpy of buf";', PACK, BLOCKER, "unverified"),
            ("a stat line after the hunk", "core/src/x.cpp | 6 ++++++", PACK, BLOCKER, "unverified"),
            ("an index summary line", index.strip(), index, BLOCKER, "unverified"),
            ("a header a PACK_CHARS cut leaves", "=== core/src/memcpy_buf.cpp", "=== core/src/memcpy_buf.cpp",
             BLOCKER, "unverified"),
            ("a quote across two pack files", "memcpy(buf, n); free(buf);", two_files, BLOCKER, "unverified"),
            ("a pack line tied by name", "memcpy(buf, n);", two_files, BLOCKER, "refuted"),
            ("a field name of an object finding", "int line = 0;", PACK, fields, "unverified"),
        ]
        for name, quote, pack, finding, verdict in cases:
            with self.subTest(name):
                runner = Runner(*[cli("refuted", quote=quote)] * 2)
                row = hosted_check.Checker(runner=runner).check(finding, TIE_DIFF, pack)
                self.assertEqual((row["verdict"], row["demoted"]), (verdict, verdict == "refuted"))

    def test_the_tie_ignores_keywords_short_names_and_the_finding_s_field_names(self):
        self.assertEqual(hosted_check.finding_names("claim: x is NULL; file: a.c; quote: if (p) return n;"), set())
        self.assertEqual(hosted_check.finding_names("claim: m_len is off; file: core/src/x_y.cpp; quote: // memcpy"),
                         {"m_len"})
        self.assertEqual(hosted_check.tie_names("memcpy(buf, n)"), {"memcpy", "buf"})
        self.assertEqual(hosted_check.tie_names('log("memcpy buf"); /* buf */ x_len++;'), {"log", "x_len"})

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
        self.assertIn("=== DIFF ===\n" + fence(QUOTED_DIFF.rstrip("\n")) + "\n\n", system)
        self.assertIn("=== REPOSITORY CONTEXT ===\n" + fence("PACK TEXT") + "\n", system)
        self.assertEqual(user, "Finding:\n" + fence(BLOCKER) + "\n")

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

    def test_a_sound_refuted_answer_demotes_and_unclear_or_supported_keeps(self):
        own = "Who frees buf?"
        for answer, verdict in ((cli("supported"), "supported"), (cli("refuted"), "refuted"),
                                (cli("unclear", reason="The diff does not show buf."), "unclear")):
            with self.subTest(verdict):
                result, record, run = self.run_debate(*[answer] * debate.MAX_DEBATE_ROUNDS,
                                                      questions=[own])
                entry = record["outputs"]["round_history"][0]
                demoted = verdict == "refuted"
                self.assertEqual(len(entry["reviewer"]["blockers"]), 0 if demoted else 1)
                self.assertEqual(entry["reviewer"]["questions"][0], own)
                self.assertEqual(len(entry["reviewer"]["questions"]), 2 if demoted else 1)
                self.assertEqual([(r["verdict"], r["demoted"]) for r in entry["hosted_check"]["rows"]],
                                 [(verdict, demoted)])
                self.assertEqual(entry["hosted_check"]["summary"]["cost_usd"], 0.04)
                self.assertEqual(record["metadata"]["hosted_check"]["version"],
                                 hosted_check.HOSTED_CHECK_VERSION)
                self.assertEqual(result["final_verdict"], "APPROVED_WITH_OPEN_QUESTIONS" if demoted
                                 else "MAX_ROUNDS_EXCEEDED - MANUAL_REVIEW_REQUIRED")

    def test_each_answer_hc5_found_releasing_a_blocker_under_unsound_as_now(self):
        """hc6 keeps unsound() as it is (M-74): a hedge or an unclear answer keeps the blocker,
        while an echoed quote, a short plain reason, a comment quoted without its slashes and
        a tie on a common name pass it and demote; M-74 measures what that costs."""
        diff = ("+++ b/core/src/x.cpp\n@@ -0,0 +1,3 @@\n+// memcpy into buf when idle\n"
                "+size_t used = strlen(dst);\n+" + QUOTE + "\n")
        size = "claim: size_t used overflows dst; file: core/src/x.cpp; quote: size_t used = strlen(dst);"
        classes = [
            ("the blocker's own quote echoed", BLOCKER, [cli("refuted", reason="It is bounded here.")], True),
            ("'It is fine.' as the reason", BLOCKER, [cli("refuted", reason="It is fine.")], True),
            ("a comment quoted without its slashes", BLOCKER,
             [cli("refuted", quote="memcpy into buf when idle", reason="The copy happens when idle only.")], True),
            ("a tie on a common word", size,
             [cli("refuted", quote="size_t used = strlen(dst);", reason="The length fits in size_t.")], True),
            *[(f"the hedge {h!r}", BLOCKER, [cli("refuted", reason=h)] * 2, False)
              for h in ("I expect the caller checks it.", "I have not checked the caller but it holds.",
                        "Pretty sure the caller checks it.", "Generally the caller checks it.",
                        "It sh\u200bould be fine here.")],
            ("an unclear first answer", BLOCKER, [cli("unclear", quote="", reason="")], False),
        ]
        for name, finding, answers, demoted in classes:
            with self.subTest(name):
                entry = hosted_check.check_round({"reviewer": {"blockers": [finding], "questions": []}},
                                                 diff, "", hosted_check.Checker(runner=Runner(*answers)))
                self.assertEqual(entry["reviewer"], {"blockers": [], "questions": [finding]} if demoted
                                 else {"blockers": [finding], "questions": []})
                self.assertEqual([r["demoted"] for r in entry["hosted_check"]["rows"]], [demoted])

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
