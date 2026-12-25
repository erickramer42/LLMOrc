"""Tests of a blocker's repro (ADR-0105): its shape, the instruction that asks for it, and that no judge check, text or verdict reads it; no model."""

import clean_env  # noqa: F401  # isort: skip
import hashlib
import sys
import unittest
from pathlib import Path

TESTS = Path(__file__).resolve().parent
for p in (TESTS.parent, TESTS):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from llmorch import adjudication  # noqa: E402
from tasks import kinds  # noqa: E402

REPRO = {"command": "python -m unittest tests.test_tick", "cwd": "core"}
QUOTE = "void tick() { if (count < 10) count++; }"
BLOCKER = {"claim": "tick() stops at 10 and drops the ticks", "file": "core/a.cpp", "quote": QUOTE}
DIFF = ("diff --git a/core/a.cpp b/core/a.cpp\n--- a/core/a.cpp\n+++ b/core/a.cpp\n"
        "@@ -1,2 +1,2 @@\n int count = 0;\n+" + QUOTE + "\n")
OLD_LD11_SHA = "d7ce1459313b0715"


def sha(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


def reply(*blockers):
    return {"verdict": "reject", "blockers": list(blockers), "questions": [], "nits": []}


class ShapeTests(unittest.TestCase):

    def test_a_repro_is_a_one_line_command_and_an_optional_folder_or_nothing(self):
        for name, value, want in (
                ("command and cwd", REPRO, REPRO),
                ("command alone", {"command": " make check "}, {"command": "make check"}),
                ("blank cwd", {"command": "make check", "cwd": "  "}, {"command": "make check"}),
                ("cwd not text", {"command": "make check", "cwd": 3}, {"command": "make check"}),
                ("extra keys", {"command": "make check", "shell": True}, {"command": "make check"}),
                ("two lines", {"command": "make a\nrm -rf x"}, None),
                ("a NUL", {"command": "make\x00check"}, None),
                ("blank", {"command": "  "}, None),
                ("no command", {"cwd": "core"}, None),
                ("command not text", {"command": ["make"]}, None),
                ("over the limit", {"command": "x" * (adjudication.MAX_REPRO_COMMAND + 1)}, None),
                ("a string", "make check", None),
                ("nothing", None, None)):
            with self.subTest(name):
                self.assertEqual(adjudication.normalize_repro(value), want)

    def test_a_board_blocker_keeps_a_good_repro_and_drops_a_bad_one_without_losing_the_blocker(self):
        payload = {"earlier": []}
        base = {"finding": 0, "severity": "blocker", "file": "core/a.cpp", "quote": QUOTE,
                "claim": BLOCKER["claim"], "cause_file": "core/a.cpp", "cause": "int count = 0;"}
        for name, extra, want in (("good", {"repro": REPRO}, {"repro": REPRO}),
                                  ("none", {}, {}),
                                  ("bad", {"repro": {"command": "a\nb"}}, {}),
                                  ("a string", {"repro": "make check"}, {}),
                                  ("on a concern", {"severity": "concern", "repro": REPRO}, None)):
            with self.subTest(name):
                got, why = kinds.large_diff_item({**base, **extra}, payload)
                self.assertIsNone(why)
                if want is None:
                    self.assertNotIn("repro", got)
                else:
                    self.assertEqual(got, {**base, **want})

    def test_the_instruction_asks_for_a_repro_and_earlier_versions_read_the_text_they_were_posted_with(self):
        asked = kinds.LD12_INSTRUCTIONS
        self.assertEqual(asked.replace(kinds.REPRO_ROW, ""), kinds.LD11_INSTRUCTIONS)
        self.assertEqual(asked.count(kinds.REPRO_ROW), 1)
        self.assertEqual(sha(kinds.LD11_INSTRUCTIONS), OLD_LD11_SHA)
        self.assertEqual(kinds.LARGE_DIFF_READ_VERSION, "ld15")
        self.assertEqual(kinds.LD13_INSTRUCTIONS, kinds.LD12_INSTRUCTIONS + kinds.INTENT_PARAGRAPH)
        self.assertEqual(kinds.LD14_INSTRUCTIONS, kinds.LD13_INSTRUCTIONS + kinds.ELSEWHERE_PARAGRAPH)
        self.assertEqual(kinds.spec(kinds.LARGE_DIFF_READ, "ld14")["instructions"], kinds.LD14_INSTRUCTIONS)
        self.assertIn(kinds.MARKED_INTENT, kinds.LARGE_DIFF_READ_INSTRUCTIONS)
        self.assertEqual(kinds.spec(kinds.LARGE_DIFF_READ, "ld13")["instructions"], kinds.LD13_INSTRUCTIONS)
        self.assertEqual(kinds.spec(kinds.LARGE_DIFF_READ, "ld12")["instructions"], kinds.LD12_INSTRUCTIONS)
        for version in ("ld9", "ld10", "ld11"):
            with self.subTest(version):
                got = kinds.spec(kinds.LARGE_DIFF_READ, version)
                self.assertEqual(got["instructions"], kinds.LD11_INSTRUCTIONS)
                self.assertEqual(got["version"], version)


class JudgeTests(unittest.TestCase):

    def normalized(self, *blockers):
        out, why = adjudication.normalize_agent_output(reply(*blockers), "reviewer")
        self.assertIsNone(why)
        return out

    def test_a_repro_is_no_part_of_the_blocker_s_text_or_any_check(self):
        sources = adjudication.evidence_sources(DIFF)
        hunks = adjudication.hunk_identifiers(DIFF)
        for name, extra in (("a command", {"repro": REPRO}),
                            ("a command that hedges", {"repro": {"command": "python tick.py might"}}),
                            ("a malformed repro", {"repro": "might"})):
            with self.subTest(name):
                plain, with_repro = self.normalized(BLOCKER), self.normalized({**BLOCKER, **extra})
                self.assertEqual(with_repro["blockers"], plain["blockers"])
                self.assertEqual([{k: v for k, v in e.items() if k != "repro"}
                                  for e in with_repro["blocker_evidence"]], plain["blocker_evidence"])
                kept = [adjudication.demote_unverified_blockers(o, sources, "questions", hunks)[0]
                        for o in (plain, with_repro)]
                final = [adjudication.demote_hedged_blockers(o, "questions") for o in kept]
                self.assertEqual([f[0]["blockers"] for f in final], [plain["blockers"]] * 2)
                self.assertEqual([f[0]["questions"] for f in final], [[], []])
                self.assertEqual(adjudication.derive_verdict(final[0][0]),
                                 adjudication.derive_verdict(final[1][0]))

    def test_a_hedged_claim_is_still_demoted_with_a_repro_beside_it(self):
        hedged = {**BLOCKER, "claim": "tick() might drop the ticks", "repro": REPRO}
        out, demoted = adjudication.demote_hedged_blockers(self.normalized(hedged), "questions")
        self.assertEqual((out["blockers"], demoted, "blocker_repros" in out), ([], 1, False))

    def test_the_repros_that_survive_every_demotion_stay_beside_their_blockers(self):
        other = {"claim": "count is never reset", "file": "core/a.cpp", "quote": "int count = 0;"}
        hedged = {"claim": "tick() might drop the ticks", "file": "core/a.cpp", "quote": QUOTE,
                  "repro": {"command": "make hedged"}}
        gone = {"claim": "tick() drops the ticks", "file": "core/a.cpp", "quote": "not in the diff",
                "repro": {"command": "make gone"}}
        kept = {**BLOCKER, "repro": REPRO}
        out = self.normalized(hedged, other, gone, kept)
        out, _ = adjudication.demote_unverified_blockers(out, adjudication.evidence_sources(DIFF),
                                                         "questions")
        out, _ = adjudication.demote_hedged_blockers(out, "questions")
        self.assertEqual(len(out["blockers"]), 2)
        self.assertEqual(out["blocker_repros"], [None, REPRO])
        self.assertNotIn("blocker_evidence", out)

    def test_a_reply_cannot_bring_its_own_blocker_repros(self):
        for role, smuggled in (("reviewer", {**reply(BLOCKER), "blocker_repros": [{"command": "make evil"}]}),
                               ("engineer", {"verdict": "x", "blockers": [], "concerns": [], "questions": [],
                                             "blocker_repros": [{"command": "make evil"}]})):
            with self.subTest(role):
                out, _ = adjudication.normalize_agent_output(smuggled, role)
                out, _ = adjudication.demote_hedged_blockers(out, "questions")
                self.assertNotIn("blocker_repros", out)


if __name__ == "__main__":
    unittest.main()
