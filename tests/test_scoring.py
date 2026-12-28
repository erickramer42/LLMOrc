"""Tests of the measurement scorers: probe, bake-off, rounds 1 and 2, replay, outside, runaway."""

import clean_env  # noqa: F401  # isort: skip
import contextlib
import io
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import requests

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from eval_harness import common, outside, raw_call, replay, round1, round2, runaway  # noqa: E402
from eval_harness.bakeoff import tally  # noqa: E402
from eval_harness.probe import summarize  # noqa: E402
from llmorch import adjudication, agent_client, debate, retrieval, reviewer_prompt  # noqa: E402
from llmorch.agent_client import failure_result  # noqa: E402
from llmorch.golden_tests import score_fixture  # noqa: E402
from support import ENGINEER_CLEAN, GATE_LINE, REPLAY_DIFF, REVIEWER_CLEAN, ROUND1_DIFF, FakeResp, fake_ollama  # noqa: E402

REPRO_PROMPT_GROWTH = 807

# Eval scoring

class EvalScoringTests(unittest.TestCase):
    def test_golden_parse_failure_never_passes(self):
        failed = failure_result("x")
        self.assertFalse(score_fixture(failed, expected_to_block=False)["test_passed"])
        self.assertFalse(score_fixture(failed, expected_to_block=True)["test_passed"])
        self.assertTrue(score_fixture(REVIEWER_CLEAN, False)["test_passed"])
        self.assertTrue(score_fixture({**REVIEWER_CLEAN, "blockers": ["b"]}, True)["test_passed"])

    @staticmethod
    def run_(verdict, blockers=()):
        return {"verdict": verdict, "blockers": list(blockers),
                "inflated": verdict == "reject" and not blockers,
                "timed_out": verdict == "TIMEOUT"}

    def test_probe_all_failures_is_not_clean(self):
        self.assertEqual(summarize([self.run_("PARSE_FAILURE")] * 5)["classification"],
                         "NO_DATA")
        self.assertEqual(summarize([self.run_("TIMEOUT")] * 5)["classification"], "NO_DATA")
        self.assertEqual(summarize([self.run_("conditional")] * 5)["classification"], "CLEAN")
        mixed = [self.run_("conditional")] * 4 + [self.run_("PARSE_FAILURE")]
        self.assertEqual(summarize(mixed)["classification"], "BORDERLINE")

    def test_bakeoff_failed_bug_case_is_a_miss(self):
        s = tally([(True, None, True), (True, "parse", False), (True, "timeout", False),
                   (False, None, False), (False, "parse", False)])
        self.assertEqual(s["tp"] + s["fn"], s["bug_total"])
        self.assertEqual((s["tp"], s["fn"], s["bug_total"]), (1, 2, 3))
        self.assertEqual(s["fp"] + s["clean_ok"] + s["clean_failed"], s["clean_total"])
        self.assertEqual((s["json_fails"], s["timeouts"]), (2, 1))


def round1_record(record_id, blockers, diff=ROUND1_DIFF, attempts=(0,),
                  failed=False, questions=(), hedge_demoted=0, evidence_demoted=0,
                  gate_demoted=0):
    """A minimal decision record: round 1's reviewer, its telemetry and
    the diff hash. attempts=None leaves telemetry out (pre-v5.2)."""
    reviewer = (failure_result("x") if failed
                else {**REVIEWER_CLEAN, "blockers": list(blockers),
                      "questions": list(questions)})
    first_round = {"round": 1, "reviewer": reviewer,
                   "evidence_demotions": {"reviewer_demoted": evidence_demoted},
                   "hedge_demotions": {"reviewer_demoted": hedge_demoted}}
    if gate_demoted:
        first_round["gate_demotions"] = {"reviewer_demoted": gate_demoted}
    if attempts is not None:
        first_round["telemetry"] = {"reviewer": [{"attempt": a} for a in attempts]}
    return {"metadata": {"debate_id": record_id, "prompt_version": "v",
                         "prompt_fingerprint": "f"},
            "inputs": {"diff_sha256": debate.text_sha256(diff)},
            "outputs": {"round_history": [first_round]}}


class Round1ScoringTests(unittest.TestCase):
    def test_reviewer_status(self):
        def status(**kw):
            record = round1_record("a", [], **kw)
            return common.reviewer_status(record["outputs"]["round_history"][0])
        self.assertEqual(status(), "first")
        self.assertEqual(status(attempts=(0, 1)), "retry")
        self.assertEqual(status(failed=True), "failed")
        self.assertEqual(status(attempts=None), "unknown")

    def test_m1_is_whole_word_and_case_sensitive(self):
        hits = [common.m1_hits(text, ["SignalListModel"])
                for text in ("SignalListModel.", "SignalListModelX", "signallistmodel")]
        self.assertEqual(hits, [["SignalListModel"], [], []])

    def test_m2_candidates_are_removed_code_names_the_post_state_lacks(self):
        removed = retrieval.removed_identifiers(ROUND1_DIFF)
        blocker = "m_gone is still read next to m_kept; the batch breaks"
        self.assertEqual(common.m2_candidates(blocker, removed, lambda n: True),
                         ["m_gone"])  # 'batch' is removed too, but English
        self.assertEqual(common.m2_candidates(blocker, removed, lambda n: False), [])

    def test_only_first_attempts_on_this_diff_are_scored(self):
        records = [("p", round1_record("first", ["m_gone survives in SignalListModel"])),
                   ("p", round1_record("retry", ["b"], attempts=(0, 1))),
                   ("p", round1_record("failed", [], failed=True)),
                   ("p", round1_record("other", ["b"], diff="+++ b/y.cpp\n")),
                   ("p", round1_record("old", ["b"], attempts=None)),
                   ("p", round1_record("refused", []))]
        records[-1][1]["outputs"]["round_history"] = []
        scores = round1.score_records(records, ROUND1_DIFF, ["SignalListModel"],
                                      lambda n: True)
        self.assertEqual([r["id"] for r in scores["rows"]], ["first", "old"])
        self.assertEqual([r for r, _ in scores["excluded"]],
                         ["retry", "failed", "other", "refused"])
        self.assertEqual(scores["excluded"][-1], ("refused", "input refused, no round"))
        self.assertEqual(scores["rows"][0]["blockers"][0]["m2"],
                         ["SignalListModel", "m_gone"])
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            round1.print_report(scores, ["SignalListModel"], m2_on=True)
        self.assertIn("scored 2 record(s): 2 blockers, M1 1, M2 candidates 1",
                      out.getvalue())
        self.assertIn("1 record(s) predate telemetry", out.getvalue())

    def test_demoted_blockers_are_the_tail_of_questions_evidence_first(self):
        rec = round1_record("r", ["b"], hedge_demoted=1,
                            questions=["own question", "m_gone might survive"])
        (row,) = round1.score_records([("p", rec)], ROUND1_DIFF, [],
                                      lambda n: True)["rows"]
        self.assertEqual([d["text"] for d in row["demoted"]], ["m_gone might survive"])
        self.assertEqual(row["demoted"][0]["m2"], ["m_gone"])
        self.assertEqual(len(row["blockers"]), 1)
        rec = round1_record("r", [], evidence_demoted=2, hedge_demoted=1,
                            questions=["own", "unquoted 1", "unquoted 2", "hedged"])
        (row,) = round1.score_records([("p", rec)], ROUND1_DIFF, [], None)["rows"]
        self.assertEqual([d["text"] for d in row["unquoted"]], ["unquoted 1", "unquoted 2"])
        self.assertEqual([d["text"] for d in row["demoted"]], ["hedged"])

    @unittest.skipUnless(shutil.which("git"), "git not installed")
    def test_post_state_check_greps_the_given_commit(self):
        with tempfile.TemporaryDirectory() as tmp:
            git = ["git", "-C", tmp, "-c", "user.name=t", "-c", "user.email=t@t"]
            subprocess.run(["git", "init", "-q", tmp], check=True)
            Path(tmp, "x.cpp").write_text("int m_kept = 0;\n", encoding="utf-8")
            subprocess.run(git + ["add", "x.cpp"], check=True)
            subprocess.run(git + ["commit", "-q", "-m", "c"], check=True)
            Path(tmp, "x.cpp").write_text("int m_gone = 0;\n", encoding="utf-8")
            lacks = common.post_state_lacks(tmp, "HEAD")
            # the commit, not the working tree, decides
            self.assertEqual((lacks("m_kept"), lacks("m_gone"), lacks("m_kep")),
                             (False, True, True))
            with self.assertRaises(SystemExit):
                common.post_state_lacks(tmp, "no-such-rev")


def pair_arm(blockers, attempts=(0,), questions=(), evidence_demoted=0,
             ran_away=False):
    """ran_away: the first attempt hit the output cap, so a retry follows."""
    if ran_away:
        attempts = (0, 1)
    calls = [{"attempt": a, "done_reason": "length" if ran_away and a == 0 else "stop"}
             for a in attempts]
    return {"round": 2,
            "reviewer": {**REVIEWER_CLEAN, "blockers": list(blockers),
                         "questions": list(questions)},
            "evidence_demotions": {"reviewer_demoted": evidence_demoted},
            "hedge_demotions": {"reviewer_demoted": 0},
            "telemetry": {"reviewer": calls}}


def pair_record(record_id, arms, diff=ROUND1_DIFF, failures=()):
    """A minimal round-2 pair record. Round 1: a race blocker, a question
    and an engineer concern, each naming its own member."""
    first = {"round": 1,
             "reviewer": {**REVIEWER_CLEAN,
                          "blockers": ["claim: m_currentFrameCount races; "
                                       "file: app/x.cpp; quote: int m_kept = 0;"],
                          "questions": ["is m_guiNotifyCount read off-thread?"]},
             "auto_engineer": {**ENGINEER_CLEAN,
                               "concerns": ["m_inFlightFrames removal moves backpressure"]},
             "telemetry": {"reviewer": [{"attempt": 0}], "auto_engineer": [{"attempt": 0}]}}
    return {"metadata": {"debate_id": record_id},
            "inputs": {"diff_sha256": debate.text_sha256(diff)},
            "outputs": {"round_history": [first], "round2_arms": arms,
                        "agent_failures": list(failures)}}


class Round2ScoringTests(unittest.TestCase):
    def test_claim_text_drops_the_file_and_quote(self):
        self.assertEqual(round2.claim_text("claim: a; b; file: f.cpp; quote: x; y"), "a; b")
        self.assertEqual(round2.claim_text("x may race"), "x may race")

    def test_origin_reads_the_claim_never_the_quote(self):
        blockers = [
            "claim: m_currentFrameCount is still unsynchronized; file: app/x.cpp; quote: q",
            "claim: m_guiNotifyCount is read off-thread; file: app/x.cpp; quote: q",
            "claim: dropping m_inFlightFrames loses backpressure; file: app/x.cpp; "
            "quote: m_currentFrameCount++;",
            "claim: m_newBuffer leaks; file: app/x.cpp; quote: m_currentFrameCount++;"]
        rec = pair_record("p", {debate.CRITIQUES_ARM: pair_arm(blockers),
                                debate.V9_ARM: pair_arm([])})
        (row,) = round2.score_pairs([("p", rec)], ROUND1_DIFF, [], None)["rows"]
        self.assertEqual([b["origin"] for b in row["arms"][debate.CRITIQUES_ARM]["blockers"]],
                         ["carried", "from-question", "echo?", "new"])

    def test_only_complete_first_attempt_pairs_on_this_diff_are_compared(self):
        both = {debate.CRITIQUES_ARM: pair_arm(["b"]), debate.V9_ARM: pair_arm(["b"])}
        retried = {**both, debate.V9_ARM: pair_arm(["b"], attempts=(0, 1))}
        records = [("p", pair_record("ok", both)),
                   ("p", pair_record("converged", {})),
                   ("p", pair_record("retry", retried)),
                   ("p", pair_record("other", both, diff="+++ b/y.cpp\n")),
                   ("p", pair_record("failed", both, failures=["round 1 reviewer: x"])),
                   ("p", round1_record("round1", ["b"])),
                   ("p", pair_record("refused", {}))]
        records[-1][1]["outputs"]["round_history"] = []
        scores = round2.score_pairs(records, ROUND1_DIFF, [], None)
        self.assertEqual([r["id"] for r in scores["rows"]], ["ok"])
        self.assertEqual(scores["converged"], ["converged"])
        self.assertEqual([r for r, _ in scores["excluded"]],
                         ["retry", "other", "failed", "round1", "refused"])
        self.assertEqual(scores["excluded"][-1], ("refused", "input refused, no round"))

    def test_runaways_count_over_every_sample_reaching_round_two(self):
        # A runaway's retry excludes its pair, so pairs alone would hide it.
        def arms(critiques=False, v9=False):
            return {debate.CRITIQUES_ARM: pair_arm(["b"], ran_away=critiques),
                    debate.V9_ARM: pair_arm(["b"], ran_away=v9)}
        records = [("p", pair_record("ok", arms())),
                   ("p", pair_record("retried", arms(critiques=True))),
                   ("p", pair_record("failed", arms(critiques=True, v9=True),
                                     failures=["round 2 reviewer: x"])),
                   ("p", pair_record("converged", {})),
                   ("p", pair_record("other", arms(v9=True), diff="+++ b/y.cpp\n"))]
        scores = round2.score_pairs(records, ROUND1_DIFF, [], None)
        self.assertEqual([r["id"] for r in scores["rows"]], ["ok"])
        self.assertEqual(scores["reached"], 3)
        self.assertEqual(scores["runaways"], {debate.CRITIQUES_ARM: 2, debate.V9_ARM: 1})
        # a retry after a reply that was not valid JSON is no runaway
        self.assertFalse(round2.ran_away(pair_arm(["b"], attempts=(0, 1))))

    def test_demoted_round2_blockers_are_listed_apart(self):
        arms = {debate.CRITIQUES_ARM: pair_arm([], questions=["own", "unquoted"],
                                               evidence_demoted=1),
                debate.V9_ARM: pair_arm([])}
        (row,) = round2.score_pairs([("p", pair_record("p", arms))], ROUND1_DIFF,
                                    [], None)["rows"]
        self.assertEqual([d["text"] for d in row["arms"][debate.CRITIQUES_ARM]["unquoted"]],
                         ["unquoted"])


def flat(claim, quote, file="app/x.cpp"):
    """A reviewer blocker as normalization stores it."""
    return f"claim: {claim}; file: {file}; quote: {quote}"


class ReplayTests(unittest.TestCase):
    def setUp(self):
        self.diff = replay.load_diff(REPLAY_DIFF)

    def blocker(self, claim, quote):
        return common.parse_blocker(flat(claim, quote))

    def test_parse_blocker_splits_the_fields_and_drops_the_quote_for_hedging(self):
        b = common.parse_blocker("claim: a; b; file: f.cpp; quote: x; y")
        self.assertEqual((b["claim"], b["file"], b["quote"]), ("a; b", "f.cpp", "x; y"))
        self.assertEqual(b["hedge_text"], "claim: a; b; file: f.cpp")
        plain = common.parse_blocker("x may race")
        self.assertEqual((plain["claim"], plain["quote"], plain["hedge_text"]),
                         ("x may race", "", "x may race"))

    def test_gapped_quotes_skip_lines_within_one_hunk_only(self):
        skipping = self.blocker("m_count races", f"{GATE_LINE}\nreturn;")
        self.assertIsNone(replay.verify(skipping, self.diff))
        self.assertIsNotNone(replay.verify(skipping, self.diff, gapped=True))
        across = self.blocker("m_count races", "return;\nappendFrame(vm);")
        self.assertIsNone(replay.verify(across, self.diff, gapped=True))
        # without gaps, verify agrees with the evidence check it mirrors
        for quote in (GATE_LINE, "appendFrame(vm);\n++m_count;", "m_inFlight.fetch_add(1);"):
            b = self.blocker("c", quote)
            self.assertEqual(replay.verify(b, self.diff) is not None,
                             adjudication._quote_verified(b, self.diff.sources), quote)

    def test_linkage_reads_the_whole_hunk_of_the_quote(self):
        def linked(claim):
            b = self.blocker(claim, GATE_LINE)
            return replay.linked(b, self.diff, replay.verify(b, self.diff))
        self.assertTrue(linked("removing m_inFlight leaves the queue unbounded"))  # a removed line
        self.assertFalse(linked("m_lastReported races between threads"))
        self.assertTrue(linked("nothing bounds the queue"))  # no code identifier to check

    def test_replay_reproduces_the_stored_split_and_scores_variants(self):
        stored = flat("m_count is read on the worker thread", GATE_LINE)
        unquoted = flat("m_count is written off-thread", f"{GATE_LINE}\nreturn;")
        hedged = flat("m_dropped might race", "m_dropped.fetch_add(1);")
        unlinked = flat("m_lastReported races", "appendFrame(vm);")
        rec = round1_record("r1", [stored, unlinked], diff=REPLAY_DIFF,
                            questions=["q?", unquoted, hedged],
                            evidence_demoted=1, hedge_demoted=1)
        labels = {"records": {"r1": {"set": "s", "labels": {
            "#1": "race", "#2": "other-fp", "#e1": "race", "#h1": "other-fp"}}}}
        out = replay.replay([("p", rec)], REPLAY_DIFF, labels, n=1, k=1)
        self.assertEqual(out["mismatches"], [])
        r = out["results"]
        self.assertEqual((r["j7"]["pooled"]["blockers_per_review"],
                          r["j7"]["pooled"]["fp_per_review"]), (2, 1))
        self.assertEqual(r["gapped"]["pooled"]["blockers_per_review"], 3)  # #e1 readmitted
        self.assertEqual(r["linked"]["pooled"]["fp_per_review"], 0)  # #2 demoted
        self.assertEqual([c[:2] for c in out["changes"]["gapped+linked"]],
                         [("r1", "#2"), ("r1", "#e1")])
        # a stored blocker this judge would demote is reported
        rec["outputs"]["round_history"][0]["reviewer"]["blockers"][0] = flat(
            "m_count races", "no such line in the diff")
        out = replay.replay([("p", rec)], REPLAY_DIFF, labels, n=1, k=1)
        self.assertEqual(out["mismatches"], [("r1", "#1", None, "evidence")])

    def test_replay_counts_the_gated_blockers_it_leaves_out(self):
        stored = flat("m_count is read on the worker thread", GATE_LINE)
        hedged = flat("m_dropped might race", "m_dropped.fetch_add(1);")
        labels = {"records": {"g": {"set": "s", "labels": {"#1": "race", "#h1": "other-fp"}},
                              "n": {"set": "s", "labels": {"#1": "race"}}}}
        gated = round1_record("g", [stored], diff=REPLAY_DIFF, evidence_demoted=0,
                              questions=["gated one?", "gated two?", hedged],
                              hedge_demoted=1, gate_demoted=2)
        plain = round1_record("n", [stored], diff=REPLAY_DIFF)
        out = replay.replay([("a", gated), ("b", plain)], REPLAY_DIFF, labels, n=1, k=1)
        self.assertEqual((out["gated"], out["gated_total"]), ({"g": 2, "n": 0}, 2))
        self.assertEqual(out["mismatches"], [])
        self.assertEqual(out["unlabeled"], [])
        self.assertEqual(out["results"]["j7"]["pooled"]["blockers_per_review"], 1)
        none = replay.replay([("b", plain)], REPLAY_DIFF, labels, n=1, k=1)
        self.assertEqual((none["gated"], none["gated_total"]), ({"n": 0}, 0))
        for result, total, lines in ((out, 2, ["  g: 2"]), (none, 0, [])):
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                replay.print_report(result)
            text = buf.getvalue().splitlines()
            line = (f"{total} gated blockers (j12/j14 gates) left out of every variant: "
                    f"not re-judged")
            self.assertEqual(text.count(line), 1)
            at = text.index(line)
            self.assertEqual(text[at + 1:at + 1 + len(lines)], lines)
        with tempfile.TemporaryDirectory() as tmp:
            diff_path = Path(tmp) / "x.diff"
            diff_path.write_text(REPLAY_DIFF, encoding="utf-8")
            manifest = {"fixtures": [{"id": "fx", "kind": "clean", "diff_path": diff_path}]}
            corpus = replay.replay_corpus([("a", gated), ("b", plain)], manifest,
                                          {"valid": [], "records": {
                                              "g": {"labels": {"#1": [], "#h1": []}},
                                              "n": {"labels": {"#1": []}}}}, n=1, k=1)
        self.assertEqual((corpus["gated"], corpus["gated_total"]), ({"g": 2, "n": 0}, 2))
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            replay.print_corpus_report(corpus)
        self.assertIn("2 gated blockers (j12/j14 gates) left out of every variant: not re-judged",
                      buf.getvalue())

    def test_removed_variants_accept_pre_change_quotes_as_registered(self):
        # ADR-0002, fifteenth measurement: a quote of a removed line fails
        # the evidence check; removed accepts it, removed+said only when
        # the claim names a removal, removed+linked only when linked.
        def judged(claim, variant, quote="m_inFlight.fetch_add(1);"):
            b = self.blocker(claim, quote)
            return replay.judge(replay.Item("s", "#e1", claim, b, None), self.diff,
                                variant)[0]
        said = "Removing m_inFlight leaves the queue unbounded"
        plain = "m_inFlight leaves the queue unbounded"
        self.assertEqual(judged(said, "j7"), "evidence")
        self.assertIsNone(judged(plain, "removed"))
        self.assertIsNone(judged(said, "removed+said"))
        self.assertEqual(judged(plain, "removed+said"), "evidence")
        self.assertIsNone(judged(said, "removed+linked"))
        self.assertEqual(judged("m_lastReported races", "removed+linked"), "link")
        # an added line is not pre-change code
        self.assertEqual(judged(said, "removed", quote="m_dropped.fetch_add(1);"
                                + "\nemit changed();"), "evidence")
        # a pre-change match is keyed apart and votes on its own lines
        where = replay.verify(self.blocker(said, "m_inFlight.fetch_add(1);"), self.diff,
                              before=True)
        self.assertEqual(where, (replay.BEFORE + "app/x.cpp", [2]))

    def test_flinked_drops_acronyms_unless_the_index_defines_them(self):
        # ADR-0002, fifteenth measurement, amendment: PID and UI are words,
        # SCONFIG is a typedef; mixed tokens and digits stay identifiers.
        diff = replay.load_diff(REPLAY_DIFF, frozenset({"SCONFIG"}))
        ids = replay.claim_identifiers(
            "PID and UI break SCONFIG, m_count and J2534", diff, filtered=True)
        self.assertEqual(ids, {"SCONFIG", "m_count", "J2534"})
        self.assertIn("PID", replay.claim_identifiers("PID breaks", diff))
        # linked demotes a claim naming only an acronym; flinked passes it
        b = self.blocker("the PID request is wrong", GATE_LINE)
        item = replay.Item("s", "#1", "", b, None)
        self.assertEqual(replay.judge(item, diff, "linked")[0], "link")
        self.assertIsNone(replay.judge(item, diff, "flinked")[0])
        # 'flinked' must not switch on the 'linked' gate by substring alone
        self.assertIsNone(replay.judge(item, diff, "gapped+flinked")[0])

    def test_corpus_replay_scores_per_fixture_with_list_labels(self):
        with tempfile.TemporaryDirectory() as tmp:
            diff_path = Path(tmp) / "x.diff"
            diff_path.write_text(REPLAY_DIFF, encoding="utf-8")
            manifest = {"fixtures": [{"id": "fx", "kind": "bug", "diff_path": diff_path,
                                      "known_bugs": [{"id": "bug1"}, {"id": "bug2"}]}]}
            stored = flat("m_count is read off-thread", GATE_LINE)
            removed = flat("Removing m_inFlight leaves the queue unbounded",
                           "m_inFlight.fetch_add(1);")
            recs = [("a", round1_record("r1", [stored], diff=REPLAY_DIFF,
                                        questions=[removed], evidence_demoted=1)),
                    ("b", round1_record("r2", [], diff=REPLAY_DIFF)),
                    ("c", round1_record("r3", [], diff=ROUND1_DIFF))]
            labels = {"valid": ["unlisted"], "records": {
                "r1": {"labels": {"#1": ["bug1"], "#e1": ["bug2"]}},
                "r2": {"labels": {}}, "r3": {"labels": {}}}}
            out = replay.replay_corpus(recs, manifest, labels, n=2, k=2)
        self.assertEqual(out["mismatches"], [])
        self.assertEqual(out["excluded"], [("r3", "not a corpus diff")])
        j7 = out["results"]["j7"]["fx"]
        self.assertEqual((j7["reviews"], j7["blockers"], j7["valid"]), (2, 1, 1))
        self.assertEqual(j7["recall"], {"bug1": 0.5, "bug2": 0.0})
        self.assertEqual(out["results"]["removed"]["fx"]["recall"]["bug2"], 0.5)
        self.assertEqual(out["results"]["j7"]["pooled"]["mean_recall"], 0.25)
        # one 2-of-2 vote over r1 and r2: nothing recurs, nothing kept
        self.assertEqual(out["results"]["vote 2-of-2 @j7"]["fx"]["blockers"], 0)

    def test_corpus_replay_keeps_only_its_manifests_records(self):
        v2 = "docs/fixtures/corpus_v2.json"
        with tempfile.TemporaryDirectory() as tmp:
            diff_path = Path(tmp) / "x.diff"
            diff_path.write_text(REPLAY_DIFF, encoding="utf-8")
            v1_rec = round1_record("v1", [], diff=REPLAY_DIFF)
            v2_rec = round1_record("v2", [], diff=REPLAY_DIFF)
            v2_rec["metadata"]["corpus_manifest"] = v2
            labels = {"records": {"v1": {"labels": {}}, "v2": {"labels": {}}}}
            for name, kept, excluded in (
                    (None, 1, [("v2", f"run on {v2}")]),
                    (v2, 1, [("v1", "names no manifest, a v1 run")])):
                manifest = {"name": name, "fixtures": [
                    {"id": "fx", "kind": "clean", "diff_path": diff_path}]}
                out = replay.replay_corpus([("a", v1_rec), ("b", v2_rec)],
                                           manifest, labels, n=1, k=1)
                self.assertEqual(out["excluded"], excluded)
                self.assertEqual(out["results"]["j7"]["fx"]["reviews"], kept)

    def test_vote_keeps_groups_that_recur_across_samples(self):
        def kept(claim, quote, label):
            b = self.blocker(claim, quote)
            item = replay.Item("s", "#1", claim, b, label)
            return item, replay.verify(b, self.diff)
        race_a = kept("m_count races", GATE_LINE, "race")
        race_b = kept("m_count read off-thread", f"{GATE_LINE}\nm_dropped.fetch_add(1);", "race")
        lone_fp = kept("m_count overflows", "appendFrame(vm);", "other-fp")
        voted = replay.vote([[race_a, lone_fp], [race_b], []], self.diff, k=2)
        self.assertEqual([i.label for i in voted], ["race", "race"])
        self.assertEqual(replay.vote([[lone_fp], [lone_fp]], self.diff, k=2), [lone_fp[0]] * 2)
        # sharing only lines under 8 non-space characters ('return;', '}')
        # links nothing
        tail = kept("m_dropped races", "m_dropped.fetch_add(1);\nreturn;\n}", "other-fp")
        gapped = self.blocker("m_count races", f"{GATE_LINE}\nreturn;\n}}")
        head = (replay.Item("s", "#1", "", gapped, "race"),
                replay.verify(gapped, self.diff, gapped=True))
        self.assertEqual((sorted(tail[1][1]), sorted(head[1][1])), ([2, 3, 4], [1, 3, 4]))
        self.assertEqual(replay.vote([[tail], [head]], self.diff, k=2), [])


class OutsideTests(unittest.TestCase):
    """The twenty-sixth measurement's runner (ADR-0002): its prompts, arm
    N's conversion rule n1, arm Q's parse, the records and the scorer."""

    FIXTURE = "loader_count_0b43261"
    GOOD_QUOTE = "if (num == 0) {"

    def test_the_prompts_are_the_registered_ones(self):
        adr = Path(REPO_ROOT, "docs", "decisions", "measurements-25-36.md").read_text(encoding="utf-8")
        section = adr[adr.index("## M-26:"):].replace("\r\n", "\n").split("\n## ", 1)[0]
        for arm, text in outside.PROMPTS.items():
            self.assertIn(f"```\n{text}\n```", section, arm)

    def test_native_findings_split_quote_file_and_line(self):
        code_diff = outside.diff_text(outside.fixture_by_id(self.FIXTURE))
        reply = ("Here is my review.\n\n"
                 "1. **Count before status** in `core/src/j2534_loader.cpp:540`: the read\n"
                 "   delivers a frame under an error status.\n"
                 "   ```cpp\n   if (num == 0) {\n   1. not a new finding\n   ```\n"
                 "**2. Missing clamp** in j2534_loader.cpp, line 562: `*out_frame = qttune_frame_t{};`"
                 " is reset but `rc` is ignored.\n"
                 "### 3) Unrelated file other.cpp has no issue, see `x`.\n")
        found = outside.convert_native(reply, code_diff)
        self.assertEqual(len(found), 3)
        self.assertEqual([f["file"] for f in found],
                         ["core/src/j2534_loader.cpp", "core/src/j2534_loader.cpp", ""])
        self.assertEqual([f["quote"] for f in found],
                         ["   if (num == 0) {\n   1. not a new finding",
                          "*out_frame = qttune_frame_t{};", ""])
        self.assertEqual([f["cites_line"] for f in found], [True, True, False])
        self.assertNotIn("```", found[0]["claim"])
        self.assertIn("`rc`", found[1]["claim"])
        self.assertEqual(outside.convert_native("No findings.", code_diff), [])

    def test_quoted_replies_parse_or_are_unusable(self):
        ok = '```json\n{"findings": [{"claim": "c", "file": "f", "quote": null}, "bare"]}\n```'
        self.assertEqual(outside.parse_quoted(ok), (
            [{"claim": "c", "file": "f", "quote": ""},
             {"claim": "bare", "file": "", "quote": ""}], None))
        for bad in ("findings: none", "[]", '{"items": []}', '{"findings": {}}'):
            self.assertIsNone(outside.parse_quoted(bad)[0], bad)
        code_diff = outside.diff_text(outside.fixture_by_id(self.FIXTURE))
        for reply, call, reason in (("x", {"error": "timeout after 1800s"}, "timeout after 1800s"),
                                    ("1. x", {"error": None, "done_reason": "length"},
                                     "hit the output cap"),
                                    ("  ", None, "empty reply")):
            self.assertEqual(outside.findings_of(reply, "N", code_diff, call), ([], reason))

    def test_post_lines_number_the_post_change_side(self):
        code_diff = ("--- a/x.c\n+++ b/x.c\n@@ -10,3 +20,3 @@ f\n a\n-b\n+c\n d\n"
                     "@@ -40,1 +50,2 @@\n e\n+f\n")
        self.assertEqual(outside.post_lines(code_diff),
                         [("x.c", 20, " ", "a"), ("x.c", 21, "+", "c"), ("x.c", 22, " ", "d"),
                          ("x.c", 50, " ", "e"), ("x.c", 51, "+", "f")])

    def records(self, *specs):
        """(path, record) pairs for this fixture: specs are (reviewer, arm, findings)."""
        fixture = outside.fixture_by_id(self.FIXTURE)
        out = []
        for reviewer, arm, findings in specs:
            reply = json.dumps({"findings": findings})
            out.append(("x", outside.make_record(reviewer, "m", "Q", fixture, reply)))
            out[-1][1]["metadata"]["arm"] = arm
        return out

    def test_a_record_holds_findings_and_no_outcome(self):
        [(_, rec)] = self.records(("S", "Q", [{"claim": "c", "file": "f", "quote": "q"}]))
        self.assertEqual(rec["metadata"]["mode"], "outside_findings")
        self.assertTrue(rec["outputs"]["usable"])
        self.assertNotIn("outcome", json.dumps(rec))
        with tempfile.TemporaryDirectory() as tmp:
            path = outside.save(rec, Path(tmp))
            self.assertEqual(path.name, f"measurement_{rec['metadata']['id']}.json")

    def test_score_computes_the_registered_measures(self):
        good = {"claim": "num is checked before rc, so an error read delivers a frame",
                "file": "core/src/j2534_loader.cpp", "quote": self.GOOD_QUOTE}
        hedged = dict(good, claim="num may be checked too early")
        invented = {"claim": "the loader leaks handle", "file": "core/src/j2534_loader.cpp",
                    "quote": "free(handle->dll_path);"}
        records = self.records(("S", "Q", [good, invented]), ("S", "Q", [hedged]))
        labels = {"records": {
            records[0][1]["metadata"]["id"]: {"labels": {"#1": ["count_under_error"],
                                                         "#2": ["thread-confusion"]}},
            records[1][1]["metadata"]["id"]: {"labels": {"#1": ["count_under_error"]}}}}
        [m] = outside.score(records, labels)["measures"]
        self.assertEqual((m["findings"], m["P_all"], m["P_kept"]), (3, 0.667, 1.0))
        self.assertEqual((m["K_v"], m["K_f"], m["D"]), (0.5, 0.0, 0.5))
        # count_under_error is this fixture's one known bug, found in both runs, kept in one
        self.assertEqual((m["R_all"], m["R_kept"]), (1.0, 0.5))
        self.assertFalse(m["claim_rule_holds"])  # R_kept below 0.75 x R_all
        self.assertEqual(m["outcomes"], {"valid": {"kept": 1, "hedge": 1},
                                         "false": {"quote": 1}})
        with self.assertRaises(SystemExit):
            outside.score(records, {"records": {}})

    def test_the_line_trigger_counts_line_only_valid_quote_demotions(self):
        row = {"reviewer": "S", "arm": "N", "valid": True, "outcome": "quote",
               "citation": "line"}
        rows = [row] * 10 + [dict(row, citation="neither")] * 10
        self.assertTrue(outside.line_trigger(rows)["fires"])
        self.assertFalse(outside.line_trigger(rows + [dict(row, citation="quote")])["fires"])
        self.assertFalse(outside.line_trigger([row] * 9)["fires"])
        self.assertFalse(outside.line_trigger([dict(row, reviewer="C")] * 20)["fires"])

    def test_the_control_drops_its_bug_field_before_judging(self):
        control = {"fixtures": {self.FIXTURE: {
            "N": "1. core/src/j2534_loader.cpp:540 checks num before rc.",
            "Q": {"findings": [dict(claim="c", file="f", quote="q", bug="count_under_error")]}}}}
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp, "control.json")
            path.write_text(json.dumps(control), encoding="utf-8")
            with mock.patch.object(outside, "CONTROL_PATH", path):
                recs = outside.control_records()
        self.assertEqual([(r["metadata"]["reviewer"], r["metadata"]["arm"]) for r in recs],
                         [("C", "N"), ("C", "Q")])
        self.assertEqual(recs[1]["outputs"]["findings"], [{"claim": "c", "file": "f", "quote": "q"}])
        self.assertNotIn("count_under_error", recs[1]["outputs"]["reply"])
        self.assertTrue(recs[0]["outputs"]["findings"][0]["cites_line"])

    def test_the_chat_call_sends_the_registered_settings_once(self):
        with mock.patch.object(raw_call.requests, "post", side_effect=[
                FakeResp("1. x", thinking="abc", eval_count=5),
                FakeResp('{"findings": []}'),
                requests.exceptions.Timeout()]) as post:
            prose = raw_call.chat("m", "sys", "user", json_mode=False)
            quoted = raw_call.chat("m", "sys", "user", json_mode=True)
            timed_out = raw_call.chat("m", "sys", "user", json_mode=False)
        payloads = [c.kwargs["json"] for c in post.call_args_list]
        self.assertEqual([p["options"] for p in payloads],
                         [{"num_ctx": 24576, "num_predict": 12288, "temperature": 0.7}] * 3)
        self.assertEqual(["format" in p for p in payloads], [False, True, False])
        self.assertEqual({c.kwargs["timeout"] for c in post.call_args_list}, {1800})
        self.assertEqual((prose[0], prose[1]["thinking_chars"], prose[1]["eval_count"]),
                         ("1. x", 3, 5))
        self.assertEqual(quoted[0], '{"findings": []}')
        self.assertEqual(timed_out, ("", timed_out[1]))
        self.assertEqual(timed_out[1]["error"], "timeout after 1800s")


# Runaway repetition (backlog #19)

class RunawayTests(unittest.TestCase):
    def test_a_loop_repeats_and_a_search_does_not(self):
        loop = "Wait, let me re-check the frame counter against the cap. " * 40
        search = " ".join(f"step {i} reads line {i * 7} of the hunk and finds nothing new"
                          for i in range(60))
        p = runaway.repeat_profile(loop)
        self.assertGreater(p["repeat"], 0.9)
        self.assertEqual(p["longest"], 400 - 10)  # all but the first pass
        self.assertLess(p["first"], 0.05)
        q = runaway.repeat_profile(search)
        self.assertEqual((q["repeat"], q["longest"], q["first"]), (0.0, 0, 1.0))
        self.assertEqual(runaway.repeat_profile("too short")["repeat"], 0.0)

    def test_quoted_code_is_counted_apart_from_prose(self):
        hunk = ("```cpp\nif (self->m_currentFrameCount >= FrameListModel::MaxFrames)"
                " { return; }\n```")
        prose = [f"Point {i}: the counter is read on thread {i} and written once." for i in range(4)]
        text = "\n".join(f"{line}\n{hunk}" for line in prose)
        pr = runaway.profile(text)
        self.assertEqual(pr["prose"]["repeat"], 0.0)
        self.assertGreater(pr["code"]["repeat"], 0.5)

    def test_attempts_reads_whole_thinking_and_counts_tails(self):
        rec = {"metadata": {"debate_id": "r1"}, "outputs": {"round_history": [{
            "telemetry": {"reviewer": [
                {"attempt": 0, "eval_count": 12288, "done_reason": "length",
                 "outcome": "reply was not valid JSON", "thinking_tail": "x"},
                {"attempt": 1, "eval_count": 9000, "done_reason": "stop",
                 "outcome": "ok", "thinking": "long but done"}]}}]}}
        rows, tail_only = runaway.attempts([("p", rec)])
        self.assertEqual(tail_only, 1)
        self.assertEqual([(r["record"], r["role"], r["attempt"], r["thinking"]) for r in rows],
                         [("r1", "reviewer", 1, "long but done")])

    def test_corrections_follow_the_recorded_outcomes(self):
        calls = [{"outcome": "timeout after 600s"},
                 {"outcome": "reply was not valid JSON (done_reason=length: ...)"},
                 {"outcome": "schema violation: missing 'nits'"}, {"outcome": "ok"}]
        self.assertEqual(runaway.corrections(calls, 3),
                         [agent_client.JSON_CORRECTION,
                          agent_client.schema_correction("missing 'nits'")])
        self.assertEqual(runaway.corrections(calls, 1), [])

    def test_repro_resends_a_recorded_attempt_byte_for_byte(self):
        # The control's e9c923 ran away on all three attempts (v11.1).
        path = REPO_ROOT / "coach_artifacts/measurement_round1_20261026_191631_e9c923.json"
        if not path.exists():
            self.skipTest("record not present")
        record = json.loads(path.read_text(encoding="utf-8"))
        record["metadata"].update(prompt_version=reviewer_prompt.prompt_version(False),
                                  prompt_fingerprint="f37872e446c5a8f8")
        for call in record["outputs"]["round_history"][0]["telemetry"]["reviewer"]:
            call["prompt_chars"] += REPRO_PROMPT_GROWTH
        loop = "Let me re-read the diff. " * 40
        runaway_reply = FakeResp("", done_reason="length", thinking=loop, eval_count=12288)
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.object(runaway, "Path", side_effect=lambda *a: Path(tmp, *a)
                                  if a == ("coach_artifacts",) else Path(*a)), \
                fake_ollama(runaway_reply) as post, \
                contextlib.redirect_stdout(io.StringIO()):
            current = Path(tmp, "current.json")
            current.write_text(json.dumps(record), encoding="utf-8")
            [out] = runaway.repro(str(current), 1, 1)
            saved = json.loads(out.read_text(encoding="utf-8"))
        sent = post.call_args.kwargs["json"]
        self.assertEqual(sum(len(m["content"]) for m in sent["messages"]), 33335 + REPRO_PROMPT_GROWTH)
        self.assertEqual(sent["messages"][2]["content"], agent_client.JSON_CORRECTION)
        self.assertEqual(sent["options"]["temperature"], 0.05)
        self.assertEqual(saved["metadata"]["source_record"], record["metadata"]["debate_id"])
        self.assertEqual(saved["outputs"]["telemetry"]["reviewer"][0]["thinking"], loop)


if __name__ == "__main__":
    unittest.main()
