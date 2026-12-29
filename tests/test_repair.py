"""Tests of the repair runners and the shipped prompt they must leave alone."""

import clean_env  # noqa: F401  # isort: skip
import contextlib
import io
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from eval_harness import repair  # noqa: E402
from llmorch import adjudication, debate  # noqa: E402
from llmorch.adjudication import normalize_agent_output  # noqa: E402
from support import REPAIR_NONE, REVIEWER_CLEAN, NoSleep, fake_ollama  # noqa: E402

REPAIR_DIFF = ("--- a/app/x.cpp\n+++ b/app/x.cpp\n"
               "@@ -1,4 +1,4 @@ void onFrame()\n"
               " if (self->m_count >= MaxFrames) {\n"
               "-    m_inFlight.fetch_add(1);\n"
               "+    m_dropped.fetch_add(1);\n"
               "     return;\n"
               " }\n")


class ShippedPromptTests(unittest.TestCase):
    def test_debates_keep_the_v11_3_prompt_and_fingerprint(self):
        self.assertEqual(debate.PROMPT_VERSION, "v11.4-marked-intent+diff-facts2")
        # v14 (0e64900137072695), v15 (d0a576d5de90cb90, pack f4) and v16
        # (dbb1ed45156230be, per-file layer notes) were measured and not
        # shipped (ADR-0002, nineteenth to twenty-first measurements).
        diff = (REPO_ROOT / "docs/fixtures/qttune_bridge_refactor.diff").read_text(
            encoding="utf-8")
        with contextlib.redirect_stderr(io.StringIO()):
            setup = debate._prepare(diff, "", False)
            off = debate._prepare(diff, "", False, facts=False)
        self.assertEqual(debate._run_settings(setup, "debate", 3, {})["prompt_fingerprint"],
                         "42df9935cc8074a3")
        self.assertEqual(debate._run_settings(off, "debate", 3, {})["prompt_fingerprint"],
                         "f37872e446c5a8f8")


class RepairFactsTests(unittest.TestCase):
    """The repair runner rebuilds a source review's setup with the facts as
    it was sent, not with the local reader's default since M-81."""

    def test_the_offer_rebuilds_each_source_review_with_its_own_facts(self):
        bridge = str(REPO_ROOT / repair.BRIDGE_DIFF)
        for pack, fingerprint in (({"format_version": "f3-diff-authoritative"}, "f37872e446c5a8f8"),
                                  ({}, "f37872e446c5a8f8"),
                                  ({"format_version": "f6-diff-facts"}, "42df9935cc8074a3")):
            sample = {"record": {"metadata": {"repo_context_pack": pack}}, "labels": {},
                      "diff_path": bridge, "index_path": None}
            with mock.patch.object(repair, "judged_items", return_value=[]), \
                    contextlib.redirect_stderr(io.StringIO()):
                setup = repair._offer(sample)[0]
            with self.subTest(pack=pack):
                self.assertEqual(setup.facts, bool(pack) and pack["format_version"] != "f3-diff-authoritative")
                self.assertEqual(debate._run_settings(setup, "debate", 3, {})["prompt_fingerprint"],
                                 fingerprint)

    def test_a_keep_removed_base_pack_reads_as_facts_off(self):
        from llmorch import retrieval
        self.assertFalse(retrieval.record_facts(
            {"metadata": {"repo_context_pack": {"format_version": "f3-diff-authoritative+keep-removed1"}}}))
        self.assertFalse(retrieval.record_facts({"metadata": {}}))
        self.assertTrue(retrieval.record_facts(
            {"metadata": {"repo_context_pack": {"format_version": "f11-diff-facts-lean-flow-unread-base"}}}))


class RepairV13Tests(NoSleep):
    """v13, the repair successor (ADR-0002, eighteenth measurement):
    its own system prompt and the diff alone; the ceiling check; and the
    pilot's exits."""

    def offer(self):
        with contextlib.redirect_stderr(io.StringIO()):
            setup = debate._prepare(REPAIR_DIFF, "", False)
        ev = {"file": "app/x.cpp", "quote": "m_inFlight.fetch_add(1);",
              "claim": "m_inFlight leaks", "assertion": "m_inFlight leaks"}
        return setup, repair.repair_offer(adjudication.before_sources(REPAIR_DIFF),
                                          [{"blocker": "b", "evidence": ev, "reason": "quote"}])

    def test_the_ceiling_check_on_the_archived_offers(self):
        # ADR-0002, eighteenth measurement, Step 0: what any one-line repair
        # could restore of the seventeenth's offers, judged as a debate would.
        if not list(Path(REPO_ROOT, "coach_artifacts").glob(
                "measurement_round1_20261024_0*.json")):
            self.skipTest("corpus records not present")
        cwd = os.getcwd()
        os.chdir(REPO_ROOT)
        self.addCleanup(os.chdir, cwd)
        with contextlib.redirect_stderr(io.StringIO()):
            res = repair.ceiling("corpus")
        rows = res["items"]
        self.assertEqual(len(rows), 40)
        self.assertEqual(sum(r["hedged"] for r in rows), 6)
        self.assertEqual(sum(r["passing"] > 0 for r in rows), 33)
        # a hedged claim stays demoted whatever its quote
        self.assertFalse(any(r["hedged"] and r["passing"] for r in rows))
        self.assertAlmostEqual(res["arms"]["judge"]["mean_recall"]
                               - res["arms"]["A"]["mean_recall"], 0.137, places=3)

    def test_the_v13_request_has_its_own_prompt_and_only_the_diff(self):
        setup, offered = self.offer()
        transcript = debate._render_transcript("THE PROPOSAL", setup, 1)
        with fake_ollama({"repairs": [{"id": 1, "file": "app/x.cpp",
                                       "quote": "m_dropped.fetch_add(1);"}]}) as post:
            repairs, skipped = repair.repair_call(setup, transcript, offered, [],
                                                  repair.REPAIR_V13_VERSION,
                                                  code_diff=REPAIR_DIFF)
        messages = post.call_args.kwargs["json"]["messages"]
        self.assertEqual(messages[0]["content"], repair.REPAIR_SYSTEM_PROMPT)
        user = messages[1]["content"]
        self.assertIn(REPAIR_DIFF.strip(), user)
        self.assertIn("FINDINGS TO QUOTE", user)
        self.assertIn("m_inFlight leaks", user)
        self.assertIn(setup.layer_note, user)
        for absent in ("THE PROPOSAL", "role specification", "REPO CONTEXT", "DEBATE ROUND"):
            self.assertNotIn(absent, user)
        self.assertIsNone(skipped)
        self.assertEqual(repair.apply_repairs(setup, offered, repairs)[0]["result"],
                         "restored")

    def test_the_v13_1_request_drops_the_review_context(self):
        setup, offered = self.offer()
        with fake_ollama(REPAIR_NONE) as post:
            repair.repair_call(setup, "", offered, [], repair.REPAIR_V13_1_VERSION,
                               code_diff=REPAIR_DIFF)
        messages = post.call_args.kwargs["json"]["messages"]
        self.assertEqual(messages[0]["content"], repair.REPAIR_SYSTEM_PROMPT)
        user = messages[1]["content"]
        v13 = repair.repair_request_v13(setup, REPAIR_DIFF, offered)
        self.assertIn("material under review", v13)
        self.assertIn(setup.layer_note, v13)
        self.assertNotIn("material under review", user)
        self.assertNotIn(setup.layer_note, user)
        # the same fence, findings and closing line as v13
        fence = debate.text_sha256(f"{REPAIR_DIFF}\x00")[:16]
        self.assertIn(f"<<<BEGIN DATA {fence}>>>\n{REPAIR_DIFF}", user)
        self.assertTrue(user.endswith(v13[v13.index("\nFINDINGS TO QUOTE"):]))

    def test_the_v13_2_request_sends_no_empty_code_context(self):
        setup, offered = self.offer()
        v13_1 = repair.repair_request_v13(setup, REPAIR_DIFF, offered, repair.REPAIR_V13_1_VERSION)
        user = repair.repair_request_v13(setup, REPAIR_DIFF, offered, repair.REPAIR_V13_2_VERSION)
        self.assertIn("(none provided)", v13_1)
        for gone in ("CODE CONTEXT", "(none provided)", setup.layer_note, "material under review"):
            self.assertNotIn(gone, user)
        fence = debate.text_sha256(f"{REPAIR_DIFF}\x00")[:16]
        self.assertIn(f"CODE DIFF:\n<<<BEGIN DATA {fence}>>>\n{REPAIR_DIFF}\n<<<END DATA {fence}>>>\n", user)
        self.assertTrue(user.endswith(v13_1[v13_1.index("\nFINDINGS TO QUOTE"):]))

    def test_the_v12_request_is_unchanged_without_a_diff(self):
        setup, offered = self.offer()
        transcript = debate._render_transcript("p", setup, 1)
        with fake_ollama(REPAIR_NONE) as post:
            repair.repair_call(setup, transcript, offered, [], repair.REPAIR_VERSION)
        messages = post.call_args.kwargs["json"]["messages"]
        self.assertEqual(messages[0]["content"], setup.reviewer_prompt)
        self.assertEqual(messages[1]["content"],
                         repair.repair_request(setup, transcript, offered))

    def exit_of(self, firsts, restored_valid=0, corpus_fp=0, bridge_fp=0, declined=0):
        calls = [{"first": f} for f in firsts]
        rows = ([{"reply_from": "first", "set": "corpus", "class": "valid", "quotable": True,
                  "result": "restored"}] * restored_valid
                + [{"reply_from": "first", "set": "corpus", "class": "valid",
                    "quotable": True, "result": "declined"}] * declined
                + [{"reply_from": "first", "set": "corpus", "class": "fp", "quotable": True,
                    "result": "restored"}] * corpus_fp
                + [{"reply_from": "first", "set": "bridge", "class": "fp", "quotable": True,
                    "result": "restored"}] * bridge_fp)
        return repair.pilot_exit(calls, rows)["exit"]

    def test_the_pilot_exits_in_their_registered_order(self):
        ok = ["usable"] * 5
        # a loud selectivity failure closes the line, even when wiring failed
        self.assertTrue(self.exit_of(ok, 6, bridge_fp=1).startswith("selectivity"))
        self.assertTrue(self.exit_of(["runaway"] * 3 + ["usable"] * 2, 2,
                                     corpus_fp=2).startswith("selectivity"))
        # fewer than 4 usable first attempts is wiring, never incapacity
        self.assertTrue(self.exit_of(["runaway", "re-review"] + ["usable"] * 3,
                                     0).startswith("wiring"))
        self.assertTrue(self.exit_of(["runaway"] * 2 + ["usable"] * 3, 5).startswith("wiring"))
        inc = self.exit_of(ok, 2, declined=4)
        self.assertTrue(inc.startswith("incapacity"))
        self.assertIn("4 declined, 0 rejected", inc)
        self.assertTrue(self.exit_of(ok, 5, corpus_fp=1).startswith("pass"))
        self.assertTrue(self.exit_of(ok, 4).startswith("marginal"))
        # the arithmetic exit: below 59% of the recoverable valid items read
        self.assertTrue(self.exit_of(ok, 3, declined=3).startswith("arithmetic"))
        self.assertTrue(self.exit_of(ok, 4, declined=2).startswith("marginal"))
        self.assertTrue(self.exit_of(ok, 3, declined=2).startswith("marginal"))
        self.assertTrue(self.exit_of(["runaway"] + ["usable"] * 4, 3).startswith("marginal"))

    def test_an_unknown_version_or_a_missing_diff_raises_before_any_call(self):
        setup, offered = self.offer()
        for error, version, diff in ((KeyError, "v13.2-unknown", {"code_diff": REPAIR_DIFF}),
                                     (ValueError, repair.REPAIR_V13_1_VERSION, {})):
            with fake_ollama(REPAIR_NONE) as post:
                with self.assertRaises(error):
                    repair.repair_call(setup, "", offered, [], version, **diff)
            post.assert_not_called()
        with self.assertRaises(KeyError):
            repair.repair_request_v13(setup, REPAIR_DIFF, offered, "v13.2-unknown")
        with self.assertRaises(ValueError):
            repair.repair_request_v13(setup, REPAIR_DIFF, offered, repair.REPAIR_VERSION)
        with mock.patch.dict(repair.VERSIONS, {"v13.2": "v13.2-unknown"}):
            with self.assertRaises(KeyError):
                repair.repair_fingerprint("v13.2")

    def test_the_runner_reads_the_variant_it_is_given(self):
        # pilot refuses v12, and ceiling refuses --variant
        for argv in (["pilot", "--variant", "v12"],
                     ["ceiling", "--set", "corpus", "--variant", "v13"]):
            with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                repair.main(argv)
        if not list(Path(REPO_ROOT, "coach_artifacts").glob(
                "measurement_round1_20261023_01*.json")):
            self.skipTest("bridge records not present")
        cwd = os.getcwd()
        os.chdir(REPO_ROOT)
        self.addCleanup(os.chdir, cwd)
        first = repair.samples("bridge")[:1]
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.object(repair, "OUT_DIR", Path(tmp)), \
                mock.patch.object(repair, "samples", lambda _: first):
            repair.out_path(first[0]["id"], "v13.1").write_text(json.dumps(
                {"skipped": None, "telemetry": [], "offered": [], "outcomes": []}),
                encoding="utf-8")
            with contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(repair.score("bridge", "v13.1")["calls"].get("calls"), 1)
                self.assertIsNone(repair.score("bridge")["calls"].get("calls"))


class RepairCallTests(NoSleep):
    """v12, the repair pass (ADR-0002, seventeenth measurement), measured
    and not shipped: the runner's offer, call and re-judging. Debates
    hold no repair code."""

    def setUp(self):
        super().setUp()
        self._cwd = os.getcwd()
        self._tmp = tempfile.TemporaryDirectory()
        os.chdir(self._tmp.name)
        with contextlib.redirect_stderr(io.StringIO()):
            self.setup = debate._prepare(REPAIR_DIFF, "", False)

    def tearDown(self):
        os.chdir(self._cwd)
        self._tmp.cleanup()

    def block(self, claim, quote, file="app/x.cpp"):
        return {"claim": claim, "file": file, "quote": quote}

    def offered(self, blockers):
        """What the repair pass offers back of a round-1 reply judged as a
        debate judges it."""
        out, _ = normalize_agent_output({**REVIEWER_CLEAN, "blockers": blockers}, "reviewer")
        demoted: list = []
        adjudication.demote_unverified_blockers(out, self.setup.evidence, "questions",
                                                self.setup.hunks, self.setup.symbols, demoted)
        return repair.repair_offer(adjudication.before_sources(REPAIR_DIFF), demoted)

    def call(self, offered, *replies):
        transcript = debate._render_transcript("p", self.setup, 1)
        with fake_ollama(*replies) as post:
            result = repair.repair_call(self.setup, transcript, offered, [],
                                        repair.REPAIR_VERSION)
        return result, post

    def test_a_removed_line_quote_is_offered_and_restored_with_its_claim(self):
        offered = self.offered([self.block("removing m_inFlight leaves m_count unbounded",
                                           "m_inFlight.fetch_add(1);")])
        self.assertEqual([o["why"] for o in offered], ["before"])
        (repairs, skipped), post = self.call(offered, {"repairs": [
            {"id": 1, "file": "app/x.cpp", "quote": "m_dropped.fetch_add(1);",
             "claim": "a different claim"}]})
        self.assertIsNone(skipped)
        sent = post.call_args.kwargs["json"]
        self.assertEqual(sent["messages"][0]["content"], self.setup.reviewer_prompt)
        request = sent["messages"][1]["content"]
        self.assertIn("REPAIR (blockers from your reply", request)
        self.assertIn("your quote: m_inFlight.fetch_add(1);", request)
        self.assertIn("found only in the code before the change", request)
        self.assertEqual(sent["options"]["temperature"], debate.TEMPERATURE_RETRY)
        # the claim is the original; the reply's claim field is ignored
        outcome = repair.apply_repairs(self.setup, offered, repairs)[0]
        self.assertEqual(outcome["result"], "restored")
        self.assertEqual(outcome["blocker"],
                         "claim: removing m_inFlight leaves m_count unbounded; "
                         "file: app/x.cpp; quote: m_dropped.fetch_add(1);")

    def test_the_repaired_quote_reenters_every_check(self):
        offered = self.offered([self.block("m_count races", "no such line"),
                                self.block("m_lastReported races", "no such line either"),
                                self.block("m_count overflows", "still no such line"),
                                self.block("m_count might overflow", "nor this")])
        self.assertEqual([o["why"] for o in offered], ["nowhere"] * 4)
        outcomes = repair.apply_repairs(self.setup, offered, [
            {"id": 1, "file": "app/x.cpp", "quote": "if (self->m_count >= MaxFrames) {"},
            {"id": 2, "file": "app/x.cpp", "quote": "m_dropped.fetch_add(1);"},  # unlinked
            {"id": 3, "file": "app/x.cpp", "quote": "made up code();"},          # not found
            {"id": 4, "file": "app/x.cpp", "quote": "if (self->m_count >= MaxFrames) {"},
            {"id": 9, "file": "app/x.cpp", "quote": "if (self->m_count >= MaxFrames) {"},
            {"id": 1, "file": "app/x.cpp", "quote": "made up code();"}])        # repeat
        self.assertEqual([o["result"] for o in outcomes], ["restored", "link", "quote", "hedge"])
        self.assertEqual([bool(o["blocker"]) for o in outcomes], [True, False, False, False])

    def test_hedged_and_unlinked_blockers_are_never_offered(self):
        hedged = self.block("m_count might overflow", "if (self->m_count >= MaxFrames) {")
        unlinked = self.block("m_lastReported races", "if (self->m_count >= MaxFrames) {")
        self.assertEqual(self.offered([hedged, unlinked]), [])

    def test_a_failed_or_oversized_repair_call_restores_nothing(self):
        for claim, replies, calls, why in (
                ("m_count races", ("not json", "still not json", ["a list"]), 3,
                 "repair call failed"),
                ("m_count races " + "x" * 40000, (), 0, "estimated")):
            offered = self.offered([self.block(claim, "no such line")])
            (repairs, skipped), post = self.call(offered, *replies)
            self.assertEqual(post.call_count, calls, why)
            self.assertIsNone(repairs)
            self.assertIn(why, skipped)

    def test_debates_make_no_repair_call(self):
        rev = {**REVIEWER_CLEAN, "blockers": [self.block("m_count races", "no such line")]}
        with fake_ollama(rev) as post:
            result = debate.run_round1_review("p", REPAIR_DIFF, "")
        entry = json.loads(Path(result["record_path"]).read_text(
            encoding="utf-8"))["outputs"]["round_history"][0]
        self.assertEqual(post.call_count, 1)
        self.assertNotIn("repair", entry)
        self.assertEqual(list(entry["telemetry"]), ["reviewer"])
        self.assertEqual(entry["evidence_demotions"]["reviewer_demoted"], 1)

    def test_the_repair_fingerprints_match_the_records(self):
        # Each variant's hash as its records in coach_artifacts/ carry it;
        # a template edit changes it.
        self.assertEqual({v: repair.repair_fingerprint(v) for v in repair.VARIANTS},
                         {"v12": "42661b01253e5b13", "v13": "09a782e33e7aa6d6",
                          "v13.1": "71b3eb178777e3af", "v13.2": "2d82f937eb44c194"})
        with mock.patch.object(repair, "REPAIR_TEMPLATE", repair.REPAIR_TEMPLATE + " "):
            self.assertNotEqual(repair.repair_fingerprint("v12"), "42661b01253e5b13")


if __name__ == "__main__":
    unittest.main()
