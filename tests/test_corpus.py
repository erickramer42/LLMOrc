"""Tests of the repo context pack's indexing, the corpus runner and scorer, and the CLI.

Run from the repo root:
    python -m unittest discover -s tests -v
"""

import contextlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import adjudication  # noqa: E402
import debate  # noqa: E402
import golden_tests  # noqa: E402
import indexer  # noqa: E402
import orchestrator  # noqa: E402
import retrieval  # noqa: E402
from agent_client import failure_result  # noqa: E402
from eval_harness import common, corpus, runaway  # noqa: E402
from support import (ENGINEER_CLEAN, NoSleep, QUOTED_DIFF, REVIEWER_CLEAN, fake_ollama,  # noqa: E402
                     quoted)


# Indexer

QTTUNE_LIKE_HEADER = """
/* Forward-declared opaque handle types */
typedef struct qttune_session qttune_session_t;

/* Frame structure - POD only */
typedef struct qttune_frame {
    uint64_t timestamp_us;    /* Microseconds */
    uint32_t channel_id;      /* Logical channel */
    uint8_t data[64];         /* Max CAN-FD payload size */
    uint8_t data_length;      /* Actual bytes used (0-64) */
} qttune_frame_t;

/* Callback function signature - called from transport thread */
typedef void (*qttune_frame_callback_t)(
    const qttune_frame_t* frame,
    void* user_data
);

typedef enum {
    QT_OK = 0,
    QT_ERR_NULL_ARGUMENT = 1   /* trailing comment */
} qttune_status_t;
"""


class RepoContextTests(unittest.TestCase):
    def types(self, text):
        return {t["name"]: t for t in indexer.harvest_typedefs(text)}

    def test_typedef_kinds_members_and_docs(self):
        t = self.types(QTTUNE_LIKE_HEADER)
        self.assertEqual(t["qttune_session_t"]["kind"], "opaque")
        self.assertEqual(t["qttune_frame_t"]["members"],
                         ["timestamp_us", "channel_id", "data", "data_length"])
        cb = t["qttune_frame_callback_t"]
        self.assertEqual(cb["kind"], "function_pointer")
        self.assertIn("called from transport thread", cb["doc"])
        self.assertEqual(t["qttune_status_t"]["values"],
                         {"QT_OK": "0", "QT_ERR_NULL_ARGUMENT": "1"})

    def test_consecutive_members_are_all_found(self):
        t = self.types("typedef struct { int a; int b; int c; int d; } t;")
        self.assertEqual(t["t"]["members"], ["a", "b", "c", "d"])

    def test_nested_aggregate_keeps_outer_name(self):
        t = self.types("typedef struct { union { int i; float f; } u; int n; } outer_t;")
        self.assertEqual(list(t), ["outer_t"])
        self.assertEqual(t["outer_t"]["members"], ["u", "n"])

    def test_constants_defines_hex_and_no_locals(self):
        src = ("#define MAX_DLC 64\n"
               "static const uint32_t kMask = 0x7FF;\n"
               "static constexpr int MaxFrames = 10000; // cap\n"
               "// constexpr int kDead = 1;\n"
               "void f() {\n    int count = 0;\n}\n")
        got = {c["name"]: c["value"] for c in indexer.harvest_constants(src, "f")}
        self.assertEqual(got, {"MAX_DLC": "64", "kMask": "0x7FF", "MaxFrames": "10000"})

    def test_corrupt_summary_cache_warns_and_starts_empty(self):
        with tempfile.TemporaryDirectory() as tmp:
            for bad in ("{truncated", "[1, 2]"):
                path = Path(tmp) / "cache.json"
                path.write_text(bad, encoding="utf-8")
                stderr = io.StringIO()
                with mock.patch.object(indexer, "CACHE_PATH", path), \
                        contextlib.redirect_stderr(stderr):
                    self.assertEqual(indexer._load_cache(), {}, bad)
                self.assertIn("summary cache", stderr.getvalue())

    def test_a_missing_target_raises_and_only_the_cli_exits(self):
        # Library code raises; orchestrator turns it into the exit.
        missing = str(Path(tempfile.gettempdir()) / "no-such-repo-for-the-indexer")
        with self.assertRaisesRegex(FileNotFoundError, "target repo not found"):
            indexer.build_index(missing, use_llm=False)
        with self.assertRaisesRegex(SystemExit, "ERROR: target repo not found"):
            orchestrator.run_index(missing, use_llm=False)

    def test_llm_failure_yields_no_purpose(self):
        with mock.patch.object(indexer, "call_agent",
                               return_value=failure_result("timeout")):
            self.assertIsNone(indexer.llm_purpose("m", "core/x.h", "int x;"))

    def test_purpose_validator_reads_the_purpose_key(self):
        ok, err = indexer._validate_purpose(
            {"file": "core/include/qttune/core.h", "purpose": "Defines the public C ABI."})
        self.assertEqual(ok["purpose"], "Defines the public C ABI.")
        bad, err = indexer._validate_purpose({"file": "core/include/qttune/core.h"})
        self.assertIsNone(bad)

    def test_checkout_under_a_build_directory_still_indexes(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "build" / "repo"
            (repo / "core").mkdir(parents=True)
            (repo / "core" / "x.h").write_text("#define LIMIT 8\n", encoding="utf-8")
            (repo / "build").mkdir()
            (repo / "build" / "gen.h").write_text("#define GEN 1\n", encoding="utf-8")
            idx = indexer.build_index(str(repo), use_llm=False)
        self.assertEqual([f["path"] for f in idx["files"]], ["core/x.h"])
        self.assertIsNone(idx["source_commit"])  # not a git checkout

    @unittest.skipUnless(shutil.which("git"), "git not installed")
    def test_index_records_the_commit_it_describes(self):
        with tempfile.TemporaryDirectory() as tmp:
            git = ["git", "-C", tmp, "-c", "user.name=t", "-c", "user.email=t@t"]
            subprocess.run(["git", "init", "-q", tmp], check=True)
            Path(tmp, "x.h").write_text("#define LIMIT 8\n", encoding="utf-8")
            subprocess.run(git + ["add", "x.h"], check=True)
            subprocess.run(git + ["commit", "-q", "-m", "c"], check=True)
            head = subprocess.run(git + ["rev-parse", "HEAD"], capture_output=True,
                                  text=True, check=True).stdout.strip()
            committed_blob = subprocess.run(git + ["rev-parse", "HEAD:x.h"],
                                            capture_output=True, text=True,
                                            check=True).stdout.strip()
            clean = indexer.build_index(tmp, use_llm=False)
            Path(tmp, "x.h").write_text("#define LIMIT 9\n", encoding="utf-8")
            dirty = indexer.build_index(tmp, use_llm=False)
        self.assertEqual((clean["source_commit"], clean["source_dirty"]), (head, False))
        self.assertEqual((dirty["source_commit"], dirty["source_dirty"]), (head, True))
        # blob ids are what a diff from the tree names as its base
        self.assertEqual(clean["files"][0]["blob"], committed_blob)
        self.assertNotEqual(dirty["files"][0]["blob"], committed_blob)


class CorpusTests(NoSleep):
    """The real-diff corpus (backlog #7): its manifest, its fixtures and
    the scorer that reads records against the known bugs."""

    def setUp(self):
        super().setUp()
        self._cwd = os.getcwd()
        self._tmp = tempfile.TemporaryDirectory()
        os.chdir(self._tmp.name)  # measurement records land here
        self.manifest = corpus.load_manifest()
        # v1 (reverse diffs of fixes) and v2 (forward diffs of the commits
        # that introduced the bugs) are held to the same checks
        self.manifests = [self.manifest, corpus.load_manifest(corpus.MANIFEST_V2)]

    def tearDown(self):
        os.chdir(self._cwd)
        self._tmp.cleanup()

    def test_manifest_names_existing_fixtures_with_unique_ids(self):
        for fixtures in (m["fixtures"] for m in self.manifests):
            self.assertGreaterEqual(len(fixtures), 5)
            self.assertEqual(len({f["id"] for f in fixtures}), len(fixtures))
        for f in (f for m in self.manifests for f in m["fixtures"]):
            self.assertTrue(f["diff_path"].is_file(), f["id"])
            self.assertTrue(f["index_path"].is_file(), f["id"])
            self.assertIn(f["kind"], ("bug", "clean"))
            self.assertIn(f["direction"], ("reverse", "forward"))
            self.assertTrue(f["proposal"].strip())
            if f["kind"] == "clean":
                self.assertEqual(f["known_bugs"], [])
            else:
                self.assertTrue(f["known_bugs"])
            for bug in f["known_bugs"]:
                self.assertTrue(bug["symbols"], bug["id"])

    def test_every_fixture_is_reviewable_from_its_own_index(self):
        # No model: the input check and the base check run in _prepare.
        for f in (f for m in self.manifests for f in m["fixtures"]):
            row = corpus.describe(f)
            self.assertIsNone(row["refused"], f["id"])
            self.assertIsNone(row["pack_error"], f["id"])
            self.assertEqual(row["base_mismatched"], [], f["id"])
            self.assertGreater(row["pack_chars"], 0, f["id"])
            index = json.loads(f["index_path"].read_text(encoding="utf-8"))
            self.assertTrue(index["source_commit"].startswith(f["base_rev"]), f["id"])
            self.assertFalse(index["source_dirty"], f["id"])

    def test_known_bug_symbols_are_in_the_post_change_lines(self):
        # Recall is measurable only if a blocker about the bug can quote
        # post-change code; every bug has a symbol the reviewer can see.
        for f in (f for m in self.manifests for f in m["fixtures"]):
            diff = f["diff_path"].read_text(encoding="utf-8")
            post = " ".join(line[1:] for line in diff.splitlines()
                            if line[:1] in (" ", "+") and not line.startswith("+++"))
            for bug in f["known_bugs"]:
                self.assertTrue(any(s in post for s in bug["symbols"]),
                                f"{f['id']} {bug['id']}: no symbol in post-change lines")

    def test_select_names_fixtures_or_all(self):
        fixtures = self.manifest["fixtures"]
        self.assertEqual(corpus.select(self.manifest, ["all"]), fixtures)
        self.assertEqual(corpus.select(self.manifest, [fixtures[1]["id"]]), [fixtures[1]])
        with self.assertRaises(SystemExit) as stop:
            corpus.select(self.manifest, ["nope"])
        self.assertIn("nope", str(stop.exception))

    def test_scorer_credits_known_bugs_by_claim_and_lists_the_rest(self):
        fixture = corpus.select(self.manifest, ["backoff_clamp_d1c20c0"])[0]
        diff = fixture["diff_path"].read_text(encoding="utf-8")
        line = "backoff_ms = (backoff_ms < J2534_BACKOFF_CAP_MS)"
        reply = {**REVIEWER_CLEAN, "blockers": [
            quoted("backoff_ms doubles to 6400 past the cap", line,
                   "core/src/j2534_transport.cpp"),
            quoted("Deleting the header breaks consumers", line,
                   "core/src/j2534_transport.cpp"),
            # unverified quote: evidence-demoted, named by the scorer as #e1
            quoted("J2534_BACKOFF_CAP_MS is never applied", "not in the diff at all",
                   "core/src/j2534_transport.cpp")]}
        with fake_ollama(reply):
            res = debate.run_round1_review(fixture["proposal"], diff, "",
                                           index_path=str(fixture["index_path"]))
        with fake_ollama(REVIEWER_CLEAN):
            other = debate.run_round1_review("p", "+++ b/app/x.cpp\n+int y;\n", "")
        records = common.load_records([res["record_path"], other["record_path"]])
        scores = corpus.score_records(records, self.manifest)
        rows = scores["fixtures"]["backoff_clamp_d1c20c0"]["rows"]
        self.assertEqual(len(rows), 1)
        self.assertEqual([b["bugs"] for b in rows[0]["blockers"]],
                         [["backoff_overshoot"], []])
        self.assertEqual([b["bugs"] for b in rows[0]["unquoted"]], [["backoff_overshoot"]])
        self.assertEqual(scores["excluded"], [(other["measurement_id"], "not a corpus diff")])
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            corpus.print_report(scores)
        self.assertRegex(out.getvalue(), r"backoff_overshoot\s+found in 1/1 run\(s\)")
        self.assertIn("1 matching no known bug", out.getvalue())

    def test_labeled_summary_counts_valid_fps_recall_and_unlabeled(self):
        fixture = corpus.select(self.manifest, ["backoff_clamp_d1c20c0"])[0]
        row = {"id": "r1", "fingerprint": "f",
               "blockers": [{"text": "a", "bugs": []}, {"text": "b", "bugs": []}],
               "unquoted": [{"text": "c", "bugs": []}],
               "hedged": [{"text": "d", "bugs": []}]}
        unlabeled_row = {**row, "id": "r2"}
        scores = {"fixtures": {fixture["id"]: {"fixture": fixture,
                                               "rows": [row, unlabeled_row]}}}
        labels = {"valid": ["unlisted"], "records": {"r1": {"labels": {
            "#1": ["other-fp"], "#2": ["unlisted"], "#e1": ["backoff_overshoot"],
            "#h1": ["thread-confusion"], "#h9": ["other-fp"]}}}}
        s = corpus.labeled_summary(scores, labels)
        f = s["fixtures"][fixture["id"]]
        self.assertEqual((f["stored"], f["valid"], f["fp"]), (2, 1, {"other-fp": 1}))
        self.assertEqual((f["evidence"], f["hedge"], f["valid_demoted"]), (1, 1, 1))
        # found only among demoted items: no stored recall, one 'any'
        self.assertEqual(f["recall"]["backoff_overshoot"], {"stored": 0, "any": 1})
        self.assertIn(("r2", "record"), s["unlabeled"])
        self.assertIn(("r1", "#h9 (labeled, no such item)"), s["unlabeled"])

    def test_an_unlabeled_record_is_not_a_run(self):
        # An unlabeled record counted
        # in every denominator, so one labeled run that found the bug
        # read as recall 0.5 beside an unlabeled one
        fixture = corpus.select(self.manifest, ["backoff_clamp_d1c20c0"])[0]
        row = {"id": "r1", "fingerprint": "f",
               "blockers": [{"text": "a", "bugs": ["backoff_overshoot"]}],
               "unquoted": [], "hedged": []}
        scores = {"fixtures": {fixture["id"]: {"fixture": fixture,
                                               "rows": [row, {**row, "id": "r2"}]}}}
        labels = {"valid": [], "records": {"r1": {"labels": {"#1": ["backoff_overshoot"]}}}}
        s = corpus.labeled_summary(scores, labels)
        f = s["fixtures"][fixture["id"]]
        self.assertEqual((f["runs"], s["pooled"]["runs"]), (1, 1))
        self.assertEqual(f["recall"]["backoff_overshoot"], {"stored": 1, "any": 1})
        bugs = len(fixture["known_bugs"])
        self.assertAlmostEqual(s["pooled"]["mean_recall"]["stored"], 1 / bugs)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            corpus.print_labeled(s)
        self.assertIn("WARNING: 1 unlabeled record(s), left out of every rate",
                      out.getvalue())
        # a fixture with no labeled run adds no recall rate
        scores["fixtures"][fixture["id"]]["rows"] = [{**row, "id": "r2"}]
        s = corpus.labeled_summary(scores, labels)
        self.assertEqual((s["pooled"]["mean_recall"]["stored"], s["pooled"]["recall_bugs"]),
                         (None, 0))

    def test_records_of_either_corpus_resolve_to_their_fixture(self):
        # Lookups read corpus v1 only
        for manifest in self.manifests:
            fixture = manifest["fixtures"][0]
            want = debate.text_sha256(common.read_input(str(fixture["diff_path"])))
            self.assertEqual(corpus.fixture_by_hash(want)["id"], fixture["id"])
            diff, index = runaway.fixture_for({"inputs": {"diff_sha256": want}})
            self.assertEqual((debate.text_sha256(diff), index),
                             (want, str(fixture["index_path"])))
            self.assertIn(fixture["id"], golden_tests.judge_fixtures())
        self.assertIsNone(corpus.fixture_by_hash("0" * 64))

    def test_the_engineer_scorer_reads_the_engineer_entry_and_its_own_labels(self):
        # the twenty-third measurement: blockers and hedge demotions need a
        # label, concerns and questions only when they state a known bug
        bug, clean = (corpus.select(self.manifest, [i])[0]
                      for i in ("backoff_clamp_d1c20c0", "init_noops_cf03331"))
        bug_reply = {**ENGINEER_CLEAN,
                     "blockers": ["Deleting the header breaks consumers",
                                  "this might overshoot J2534_BACKOFF_CAP_MS"],
                     "concerns": ["Logging is noisy"],
                     "questions": ["Does backoff_ms pass the cap?"]}
        clean_reply = {**ENGINEER_CLEAN, "blockers": ["Removing the no-op breaks init"]}
        paths = []
        with common.agent_model("auto_engineer", "eng:20b"):
            for fixture, reply in ((bug, bug_reply), (clean, clean_reply)):
                with fake_ollama(reply):
                    paths.append(debate.run_round1_engineer(
                        fixture["proposal"], fixture["diff_path"].read_text(encoding="utf-8"),
                        "", index_path=str(fixture["index_path"]))["record_path"])
        with fake_ollama(REVIEWER_CLEAN):
            reviewer = debate.run_round1_review("p", QUOTED_DIFF, "")
        records = common.load_records(paths)
        scores = corpus.score_records(records, self.manifest, "auto_engineer")
        [row] = scores["fixtures"][bug["id"]]["rows"]
        self.assertEqual(row["model"], "eng:20b")
        self.assertEqual([[i["bugs"] for i in row[k]]
                          for k in ("blockers", "hedged", "concerns", "questions")],
                         [[[]], [["backoff_overshoot"]], [[]], [["backoff_overshoot"]]])
        self.assertEqual(corpus.score_records(
            common.load_records([reviewer["record_path"]]), self.manifest,
            "auto_engineer")["excluded"], [(reviewer["measurement_id"], "not a corpus diff")])
        labels = {"valid": ["unlisted"], "records": {
            row["id"]: {"labels": {"#1": ["removal-objection"], "#h1": ["backoff_overshoot"],
                                   "#q1": ["backoff_overshoot"]}},
            scores["fixtures"][clean["id"]]["rows"][0]["id"]: {
                "labels": {"#1": ["removal-objection"]}}}}
        s = corpus.labeled_summary(scores, labels)
        self.assertEqual(s["unlabeled"], [])  # #c1 needs no label
        f, c = s["fixtures"][bug["id"]], s["fixtures"][clean["id"]]
        self.assertEqual((f["stored"], f["valid"], f["hedge"], f["valid_demoted"]), (1, 0, 1, 1))
        self.assertEqual(f["recall"]["backoff_overshoot"], {"stored": 0, "any": 1})
        self.assertEqual((c["blocked_runs"], c["kind"]), (1, "clean"))
        self.assertEqual(s["pooled"]["mean_recall"], {"stored": 0.0, "any": 1.0})
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            corpus.print_report(scores)
            corpus.print_labeled(s)
        self.assertIn("other items only in 1", out.getvalue())
        self.assertIn("false blockers 1.000 per run; runs with a blocker 2/2, "
                      "on clean fixtures 1/1", out.getvalue())
        costs = common.call_costs(records, "auto_engineer")
        self.assertEqual((costs["accepted_first"], costs["attempts"], costs["at_cap"],
                          costs["failed"]), (2, 2, 0, 0))
        # a second engineer model on the same fixture is another arm
        with fake_ollama(ENGINEER_CLEAN):
            paths.append(debate.run_round1_engineer(
                bug["proposal"], bug["diff_path"].read_text(encoding="utf-8"), "",
                index_path=str(bug["index_path"]))["record_path"])
        out = io.TextIOWrapper(io.BytesIO(), encoding="utf-8")  # main reconfigures stdout
        with contextlib.redirect_stdout(out):
            corpus.main(["score", "--labels", "none", reviewer["record_path"], *paths])
        out.seek(0)
        text = out.read()
        self.assertIn("######## reviewer ########", text)
        self.assertIn("######## auto_engineer ########", text)
        self.assertRegex(text, r"records span 2 auto_engineer models \(eng:20b, gemma4:12b\)")

    def test_committed_labels_cover_the_committed_baseline_records(self):
        # The fourteenth measurement's labels must match its records item
        # for item, so a relabel or a lost record shows up here.
        records = sorted(Path(REPO_ROOT, "coach_artifacts").glob(
            "measurement_round1_20261024_0[12]*.json"))
        if not records:
            self.skipTest("baseline records not present")
        scores = corpus.score_records(common.load_records([str(p) for p in records]),
                                      self.manifest)
        labels = json.loads(corpus.LABELS_PATH.read_text(encoding="utf-8"))
        s = corpus.labeled_summary(scores, labels)
        self.assertEqual(s["unlabeled"], [])
        self.assertEqual(s["pooled"]["runs"], 33)
        self.assertEqual((s["pooled"]["stored"], s["pooled"]["valid"]), (42, 24))
        # the sixteenth measurement's fresh sample, labeled before replay
        fresh = sorted(Path(REPO_ROOT, "coach_artifacts").glob(
            "measurement_round1_20261024_0[34]*.json"))
        if fresh:
            s = corpus.labeled_summary(corpus.score_records(
                common.load_records([str(p) for p in fresh]), self.manifest), labels)
            self.assertEqual(s["unlabeled"], [])
            self.assertEqual(s["pooled"]["runs"], 33)
            self.assertEqual((s["pooled"]["stored"], s["pooled"]["valid"]), (37, 24))
        # the nineteenth measurement's v14 sample, labeled before scoring;
        # the globs leave out its pilot (011519, 011610)
        v14 = sorted(p for g in ("measurement_round1_20261026_01[45]*.json",
                                 "measurement_round1_20261026_0[234]*.json")
                     for p in Path(REPO_ROOT, "coach_artifacts").glob(g))
        if v14:
            s = corpus.labeled_summary(corpus.score_records(
                common.load_records([str(p) for p in v14]), self.manifest), labels)
            self.assertEqual(s["unlabeled"], [])
            self.assertEqual(s["pooled"]["runs"], 69)
            self.assertEqual((s["pooled"]["stored"], s["pooled"]["valid"]), (80, 56))
        # the twentieth measurement's v15 sample, labeled before scoring; the
        # globs leave out its pilot (151439, 151617) and the bridge records
        # (not a corpus diff) are dropped by score_records
        v15 = sorted(p for g in ("measurement_round1_20261026_15[2-9]*.json",
                                 "measurement_round1_20261026_1[67]*.json")
                     for p in Path(REPO_ROOT, "coach_artifacts").glob(g))
        if v15:
            s = corpus.labeled_summary(corpus.score_records(
                common.load_records([str(p) for p in v15]), self.manifest), labels)
            self.assertEqual(s["unlabeled"], [])
            self.assertEqual(s["pooled"]["runs"], 74)
            self.assertEqual((s["pooled"]["stored"], s["pooled"]["valid"]), (103, 61))
        # the twenty-first measurement's v16 sample (three fixtures), labeled
        # before scoring; the globs leave out its pilot (200203, 200452)
        v16 = sorted(p for g in ("measurement_round1_20261026_200[6-9]*.json",
                                 "measurement_round1_20261026_20[1-9]*.json",
                                 "measurement_round1_20261026_21[01]*.json")
                     for p in Path(REPO_ROOT, "coach_artifacts").glob(g))
        if v16:
            s = corpus.labeled_summary(corpus.score_records(
                common.load_records([str(p) for p in v16]), self.manifest), labels)
            self.assertEqual(s["unlabeled"], [])
            self.assertEqual(s["pooled"]["runs"], 38)
            self.assertEqual((s["pooled"]["stored"], s["pooled"]["valid"]), (31, 6))
        # v11.1 poll_override runs from the runaway diagnostic (#19); the
        # retried 17a355 and 6cb4e4 are excluded by score_records
        poll = sorted(p for g in ("measurement_round1_20261026_22[5-9]*.json",
                                  "measurement_round1_20261026_23*.json")
                      for p in Path(REPO_ROOT, "coach_artifacts").glob(g))
        if poll:
            s = corpus.labeled_summary(corpus.score_records(
                common.load_records([str(p) for p in poll]), self.manifest), labels)
            self.assertEqual(s["unlabeled"], [])
            self.assertEqual(s["pooled"]["runs"], 18)
            self.assertEqual((s["pooled"]["stored"], s["pooled"]["valid"]), (28, 7))

    def test_committed_labels_cover_the_bake_off_records(self):
        # Stage 1 of the twenty-second (reviewer) and twenty-third (engineer)
        # bake-offs and of the twenty-fourth (gpt-oss:20b as the reviewer),
        # labeled before scoring, one pin per arm; the globs leave out
        # Stage 0 (03*, 04*, 155605 to 160114), and score_records drops the
        # retried 120882, 8a757b and e6fef5.
        arms = [
            (("measurement_round1_20261027_13*.json",
              "measurement_round1_20261027_14[01]*.json",
              "measurement_round1_20261027_142[0-8]*.json"), "reviewer", (34, 37, 24)),
            (("measurement_round1_20261027_1429*.json",
              "measurement_round1_20261027_143*.json"), "reviewer", (35, 7, 7)),
            (("measurement_engineer_20261027_14[34]*.json",
              "measurement_engineer_20261027_145[0-8]*.json",
              "measurement_engineer_20261027_14590*.json"), "auto_engineer", (35, 6, 5)),
            (("measurement_engineer_20261027_14592*.json",
              "measurement_engineer_20261027_15*.json"), "auto_engineer", (33, 29, 21)),
            (("measurement_round1_20261027_160[4-9]*.json",
              "measurement_round1_20261027_16[1-4]*.json",
              "measurement_round1_20261027_165[0-4]*.json"), "reviewer", (35, 44, 29)),
            (("measurement_round1_20261027_165[5-9]*.json",
              "measurement_round1_20261027_17*.json"), "reviewer", (35, 27, 16)),
        ]
        for globs, role, expected in arms:
            records = sorted(p for g in globs
                             for p in Path(REPO_ROOT, "coach_artifacts").glob(g))
            if not records:
                continue
            path = corpus.LABELS_PATH if role == "reviewer" else corpus.ENGINEER_LABELS_PATH
            labels = json.loads(path.read_text(encoding="utf-8"))
            s = corpus.labeled_summary(corpus.score_records(
                common.load_records([str(p) for p in records]), self.manifest, role), labels)
            self.assertEqual(s["unlabeled"], [], globs)
            self.assertEqual((s["pooled"]["runs"], s["pooled"]["stored"], s["pooled"]["valid"]),
                             expected, globs)

    def test_fingerprint_warning_is_per_fixture(self):
        fixtures = corpus.select(self.manifest, ["all"])[:2]
        def row(i, fp):
            return {"id": i, "fingerprint": fp, "blockers": [],
                    "unquoted": [], "hedged": []}
        scores = {"excluded": [], "fixtures": {
            fixtures[0]["id"]: {"fixture": fixtures[0], "rows": [row("a", "x")]},
            fixtures[1]["id"]: {"fixture": fixtures[1], "rows": [row("b", "y")]}}}
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            corpus.print_report(scores)
        self.assertNotIn("WARNING", out.getvalue())
        scores["fixtures"][fixtures[1]["id"]]["rows"].append(row("c", "z"))
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            corpus.print_report(scores)
        self.assertIn(f"WARNING: {fixtures[1]['id']}'s records span 2", out.getvalue())

    def test_run_passes_each_fixture_to_the_measurement_with_its_index(self):
        calls = []

        def measure(proposal, code_diff, code_context, header_artifact, **kw):
            calls.append((proposal, len(code_diff), kw))
            return {"record_path": "r.json", "blockers": 0, "attempts": 1}

        fixtures = corpus.select(self.manifest, ["all"])[:2]
        with mock.patch.object(corpus, "run_round1_review", measure), \
                contextlib.redirect_stdout(io.StringIO()):
            corpus.main(["run", "--fixture", fixtures[0]["id"],
                         "--fixture", fixtures[1]["id"], "--runs", "1"])
        self.assertEqual(calls, [
            (f["proposal"], len(f["diff_path"].read_text(encoding="utf-8")),
             {"index_path": str(f["index_path"])}) for f in fixtures])


class SaveIndexTests(unittest.TestCase):
    def test_save_index_writes_the_given_path_and_leaves_the_default_alone(self):
        before = retrieval.CONTEXT_PATH.read_bytes()
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "fixture" / "repo_context.json"
            out.parent.mkdir()
            index = {"files": [], "types": [], "constants": [], "callsites": []}
            written = indexer.save_index(index, out)
            self.assertEqual(written, out)
            saved = json.loads(out.read_text(encoding="utf-8"))
        self.assertTrue(saved["index_version"].startswith("idx_"))
        self.assertEqual(retrieval.CONTEXT_PATH.read_bytes(), before)


# CLI

class CliTests(unittest.TestCase):
    def run_cli(self, *args):
        return subprocess.run([sys.executable, "orchestrator.py", *args],
                              cwd=REPO_ROOT, capture_output=True, text=True,
                              timeout=60)

    def test_modes_are_mutually_exclusive(self):
        r = self.run_cli("--golden", "--proposal", "x")
        self.assertEqual(r.returncode, 2)
        self.assertIn("not allowed with", r.stderr)

    def test_diff_requires_proposal(self):
        r = self.run_cli("--golden", "--diff", "x.diff")
        self.assertEqual(r.returncode, 2)

    def test_proposal_requires_code(self):
        r = self.run_cli("--proposal", "x")
        self.assertEqual(r.returncode, 2)
        self.assertIn("no code to review", r.stderr)

    def test_index_options_need_their_mode(self):
        r = self.run_cli("--golden", "--index-out", "x.json")
        self.assertEqual(r.returncode, 2)
        self.assertIn("--index-out applies only to --index", r.stderr)
        r = self.run_cli("--golden", "--index-file", "x.json")
        self.assertEqual(r.returncode, 2)
        self.assertIn("--index-file applies only to --proposal", r.stderr)

    def test_index_out_writes_there_not_to_the_default(self):
        before = retrieval.CONTEXT_PATH.read_bytes()
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "repo"
            src.mkdir()
            (src / "a.h").write_text("// File/layer: a.h | core\n#define A 1\n",
                                     encoding="utf-8")
            out = Path(tmp) / "idx.json"
            r = self.run_cli("--index", str(src), "--no-llm", "--index-out", str(out))
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertIn(str(out), r.stdout)
            self.assertIn("files", json.loads(out.read_text(encoding="utf-8")))
        self.assertEqual(retrieval.CONTEXT_PATH.read_bytes(), before)

    def test_exit_status_follows_the_verdict(self):
        # Every review exited 0
        import orchestrator
        cases = {adjudication.APPROVED_FOR_MERGE: 0,
                 adjudication.APPROVED_WITH_OPEN_QUESTIONS: 0,
                 adjudication.MAX_ROUNDS_VERDICT: 1,
                 adjudication.AGENT_FAILURE_VERDICT: 3,
                 adjudication.NO_INPUT_VERDICT: 3,
                 adjudication.INPUT_TOO_LARGE_VERDICT: 3,
                 "SOMETHING_NEW": 3}  # an unknown verdict is no decision
        for verdict, status in cases.items():
            self.assertEqual(orchestrator.exit_status(verdict), status, verdict)
            with mock.patch.object(orchestrator, "run_debate",
                                   return_value={"final_verdict": verdict}), \
                    contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(orchestrator.main(
                    ["--proposal", "x", "--diff", str(REPO_ROOT / "README.md")]), status)

    def test_golden_exits_1_when_a_test_fails(self):
        import orchestrator
        for failed, status in ((0, 0), (1, 1)):
            with mock.patch.object(orchestrator, "run_golden_tests",
                                   return_value={"failed": failed}), \
                    mock.patch.object(orchestrator, "print_summary"):
                self.assertEqual(orchestrator.main(["--golden"]), status)

    def test_refused_input_exits_3_from_the_command_line(self):
        # end to end, with no model: an empty diff is refused (judge j7)
        with tempfile.TemporaryDirectory() as tmp:
            empty = Path(tmp) / "empty.diff"
            empty.write_text("", encoding="utf-8")
            r = subprocess.run([sys.executable, str(REPO_ROOT / "orchestrator.py"),
                                "--proposal", "x", "--diff", str(empty)],
                               cwd=tmp, capture_output=True, text=True, timeout=60)
        self.assertEqual(r.returncode, 3, r.stderr)
        self.assertEqual(json.loads(r.stdout)["final_verdict"],
                         adjudication.NO_INPUT_VERDICT)

    def test_a_missing_input_file_is_a_usage_error(self):
        r = self.run_cli("--proposal", "x", "--diff", "no/such.diff")
        self.assertEqual(r.returncode, 2)
        self.assertIn("--diff path not found", r.stderr)

    def test_score_needs_repo_and_rev_together(self):
        for module in ("eval_harness.round1", "eval_harness.round2"):
            r = subprocess.run([sys.executable, "-m", module, "score",
                                "--diff", "x.diff", "--repo", "../qttune", "r.json"],
                               cwd=REPO_ROOT, capture_output=True, text=True, timeout=60)
            self.assertEqual(r.returncode, 2, module)
            self.assertIn("--repo and --rev go together", r.stderr)

    def test_a_debate_does_not_load_the_indexer(self):
        # One module held the indexer and retrieval,
        # so every debate loaded the indexer and its summary prompt.
        r = subprocess.run([sys.executable, "-c",
                            "import sys, debate; print('indexer' in sys.modules)"],
                           cwd=REPO_ROOT, capture_output=True, text=True, timeout=60)
        self.assertEqual(r.stdout.strip(), "False", r.stderr)

    def test_the_core_never_loads_the_mcp_server_or_its_sdk(self):
        # ADR-0003: the core runs with requirements.txt alone.
        r = subprocess.run([sys.executable, "-c",
                            "import sys, debate, orchestrator, golden_tests; "
                            "print(sorted(m for m in sys.modules "
                            "if m.split('.')[0] in ('mcp', 'mcp_server', 'mcp_types')))"],
                           cwd=REPO_ROOT, capture_output=True, text=True, timeout=60)
        self.assertEqual(r.stdout.strip(), "[]", r.stderr)

    def test_no_core_module_imports_the_mcp_server_or_its_sdk(self):
        import ast
        core = sorted(REPO_ROOT.glob("*.py")) + sorted(REPO_ROOT.glob("eval_harness/*.py"))
        for path in core:
            tree = ast.parse(path.read_text(encoding="utf-8"))
            for node in ast.walk(tree):
                names = ([a.name for a in node.names] if isinstance(node, ast.Import)
                         else [node.module or ""] if isinstance(node, ast.ImportFrom)
                         else [])
                for name in names:
                    self.assertNotIn(name.split(".")[0], ("mcp", "mcp_server", "mcp_types"),
                                     path.name)


if __name__ == "__main__":
    unittest.main()
