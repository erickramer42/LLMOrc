"""Tests of what a split read's part knows of the other parts (ADR-0137): the files it lists as elsewhere, and the findings that say something is missing from the change while another part has it."""

import clean_env  # noqa: F401  # isort: skip
import sys
import unittest
from pathlib import Path

TESTS = Path(__file__).resolve().parent
for p in (TESTS.parent, TESTS):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

import test_board_split as base  # noqa: E402
from tasks import board_split, kinds, pr_review, pr_rules, pr_split_claims, worker_pool  # noqa: E402
from tasks.board import TaskError  # noqa: E402
from tasks.projects import load_project  # noqa: E402

PARTS = [{"part": 1, "files": ["changelog.d/fix-cli-recover-ignition-off.txt", "cli/operation_run.cpp",
                               "cli/operation_words.h", "docs/user-guide.md"]},
         {"part": 2, "files": ["tests/cli_write.py", "cli/cmd_write.cpp", "cli/cmd_write_args.cpp",
                               "cli/commands.h"]},
         {"part": 3, "files": ["cli/usage.cpp", "cli/write_lines.h", "docs/reference/cli.md",
                               "tests/CMakeLists.txt"]}]
DIFF = """\
diff --git a/changelog.d/fix-cli-recover-ignition-off.txt b/changelog.d/fix-cli-recover-ignition-off.txt
--- /dev/null
+++ b/changelog.d/fix-cli-recover-ignition-off.txt
@@ -0,0 +1,2 @@
+- `havne-cli recover` waits for the VIN.
+- `--journal <name>` picks the candidate.
diff --git a/cli/operation_run.cpp b/cli/operation_run.cpp
--- a/cli/operation_run.cpp
+++ b/cli/operation_run.cpp
@@ -10,1 +10,2 @@
+    if (s.phase == ECUIO_OPERATION_PHASE_IGNITION_OFF) {
diff --git a/cli/cmd_write.cpp b/cli/cmd_write.cpp
--- a/cli/cmd_write.cpp
+++ b/cli/cmd_write.cpp
@@ -50,1 +50,3 @@
+        cli::candidate_line(l, rx, k);
+        if (std::strncmp(k.journal, name, sizeof k.journal) == 0) {
diff --git a/cli/cmd_write_args.cpp b/cli/cmd_write_args.cpp
--- a/cli/cmd_write_args.cpp
+++ b/cli/cmd_write_args.cpp
@@ -7,1 +7,2 @@
+        if (arg == "--journal") {
diff --git a/cli/write_lines.h b/cli/write_lines.h
--- a/cli/write_lines.h
+++ b/cli/write_lines.h
@@ -60,1 +60,2 @@
+inline void candidate_line(Line& l, uint32_t rx,
diff --git a/tests/cli_write.py b/tests/cli_write.py
--- a/tests/cli_write.py
+++ b/tests/cli_write.py
@@ -400,1 +400,2 @@
+def keyoff_words_case(c):
"""
CHANGELOG = "changelog.d/fix-cli-recover-ignition-off.txt"
CLAIMS = {
    "changelog": (
        {"file": CHANGELOG, "parts": [1],
         "claim": "The changelog and the user guide's matching new lines describe a `recover` VIN "
                  "wait and a `--journal <name>` option, but this change touches only the "
                  "ignition-off handling in operation_run.cpp and the words header, so this part "
                  "of the stated fix is not in the diff."},
        "the claim says --journal is missing from the change, but part 2's "
        "cli/cmd_write_args.cpp has it"),
    "usage": (
        {"file": "cli/usage.cpp", "parts": [3],
         "claim": "The help and the reference page now advertise a `--journal <name>` option for "
                  "recover and candidate lines, but this change adds no argument parsing or "
                  "recover-command code for `--journal`; check that the recover command takes the "
                  "option rather than rejecting it as unexpected."},
        "the claim says --journal is missing from the change, but part 1's "
        "changelog.d/fix-cli-recover-ignition-off.txt has it"),
    "caller": (
        {"file": "cli/write_lines.h", "parts": [3],
         "claim": "`candidate_line` is added in this change but no caller in the change writes it, "
                  "so the documented candidate lines are not produced unless code outside this diff "
                  "calls it."},
        "the claim says candidate_line is missing from the change, but part 2's "
        "cli/cmd_write.cpp has it"),
    "test file": (
        {"file": "tests/CMakeLists.txt", "parts": [3],
         "claim": "The write test now runs modes `keyoff_words` and `unread`, but `cli_write.py` is "
                  "not part of this change; if the script does not define those modes, "
                  "CliWriteTest.TheWritesRunThroughTheFakeFlash fails on Windows."},
        "the claim says cli_write.py is missing from the change, but part 2's "
        "tests/cli_write.py has it")}


class ElsewhereTests(unittest.TestCase):

    def setUp(self):
        self.added = pr_split_claims.added_lines(DIFF)

    def test_a_claim_of_something_missing_that_another_part_has_is_a_follow_up_with_the_reason(self):
        for name, (item, why) in CLAIMS.items():
            with self.subTest(name):
                self.assertEqual(pr_split_claims.elsewhere(item, PARTS, self.added), why)

    def test_a_claim_stays_when_the_code_is_absent_from_every_other_part_or_is_the_readers_own(self):
        said = "this change adds no argument parsing for"
        cases = [("the symbol is in no part", {"parts": [3], "claim": f"{said} `--dry-run`."}),
                 ("the symbol is in its own part", {"parts": [2], "claim": f"{said} `keyoff_words_case`."}),
                 ("only a plain word is quoted", {"parts": [3], "claim": f"{said} `recover`."}),
                 ("nothing is quoted", {"parts": [3], "claim": f"{said} --journal."}),
                 ("it says nothing is missing", {"parts": [3], "claim": "`--journal` is parsed twice."}),
                 ("the symbol is only in a name", {"parts": [3], "claim": f"{said} `candidate`."}),
                 ("the path is no other part's", {"parts": [3], "claim": "`cli_read.py` is not part of this change."}),
                 ("no part is named", {"claim": f"{said} `--journal`."})]
        for name, item in cases:
            with self.subTest(name):
                self.assertIsNone(pr_split_claims.elsewhere(
                    {"file": "cli/usage.cpp", **item}, PARTS, self.added))

    def test_a_file_that_is_also_in_the_findings_own_part_is_not_another_part_s(self):
        parts = [{"part": 1, "files": ["cli/cmd_write.cpp"]},
                 {"part": 2, "files": ["cli/cmd_write.cpp", "cli/usage.cpp"]}]
        item = {"file": "cli/usage.cpp", "parts": [2],
                "claim": "no caller in the change writes `candidate_line`."}
        self.assertIsNone(pr_split_claims.elsewhere(item, parts, self.added))
        self.assertIn("part 1's cli/cmd_write.cpp", pr_split_claims.elsewhere(
            {**item, "parts": [3]}, parts, self.added))

    def test_the_symbol_is_matched_as_a_whole_token(self):
        item = {"file": "cli/usage.cpp", "parts": [3],
                "claim": "this change adds no argument parsing for `--journal`."}
        added = {"cli/cmd_write.cpp": ["        if (arg == \"--journal-name\") {"]}
        self.assertIsNone(pr_split_claims.elsewhere(item, PARTS, added))
        added["cli/cmd_write.cpp"].append("        if (arg == \"--journal\") {")
        self.assertIn("part 2", pr_split_claims.elsewhere(item, PARTS, added))

    def test_the_named_tokens_are_the_identifiers_and_paths_in_backticks(self):
        got = pr_split_claims.named(
            "`--journal <name>` and `a/b.cpp` and `kInk::run` and `self.pinned` and `cli_write.py` "
            "and `recover` and `snake_case` and `camelCase` and plain_word")
        self.assertEqual(got, ["--journal", "a/b.cpp", "kInk::run", "cli_write.py",
                               "snake_case", "camelCase"])


class PartContextTests(base.SplitTestCase):

    def test_each_part_lists_the_other_parts_files_and_says_so_to_its_reader(self):
        read, first, parts = self.split()
        second = self.board._read(parts[1])
        self.assertEqual([self.board._read(p)["payload"].get("elsewhere") for p in parts],
                         [["core/c.cpp"], ["core/a.cpp", "core/b.cpp"]])
        self.assertEqual(first["elsewhere"], ["core/c.cpp"])
        self.assertEqual(second["payload"]["whole"], ["core/c.cpp"])
        self.assertIn(kinds.ELSEWHERE_PARAGRAPH, first["instructions"])
        prompt = worker_pool.prompt(first, "")
        self.assertIn("=== ALSO CHANGED IN OTHER PARTS (not shown here) ===\nThe change also touches "
                      "these files, which other readers cover;", prompt)
        self.assertIn("core/c.cpp\n=== FILE", prompt)

    def test_a_read_that_is_not_split_names_no_elsewhere_and_its_prompt_has_no_such_section(self):
        bundle = self.board.claim(self.post_read(), "pool-1")
        self.assertNotIn("elsewhere", bundle)
        self.assertNotIn("ALSO CHANGED", worker_pool.prompt(bundle, ""))

    def test_a_split_by_connection_lists_the_other_parts_files_too(self):
        payloads = [{"whole": ["a", "b"]}, {"whole": ["b", "c"]}, {"whole": ["d"]}]
        self.assertEqual([p.get("elsewhere") for p in board_split.with_elsewhere(payloads)],
                         [["c", "d"], ["a", "d"], ["a", "b", "c"]])
        self.assertEqual(board_split.with_elsewhere([{"whole": ["a"]}]), [{"whole": ["a"]}])

    def test_elsewhere_goes_with_whole_and_an_earlier_version_keeps_its_text(self):
        with self.assertRaisesRegex(TaskError, "elsewhere goes with whole"):
            self.post_read(elsewhere=["core/b.cpp"])
        self.assertNotIn("elsewhere", kinds.spec(kinds.LARGE_DIFF_READ, "ld13")["instructions"])
        self.assertEqual(kinds.LARGE_DIFF_READ_VERSION, "ld15")
        self.assertEqual((worker_pool.POOL_PROMPT_VERSION, worker_pool.CACHE_ORDER_PROMPT_VERSION),
                         ("wp10-fence", "wp10-fence-diff-first"))


class SplitClaimReviewTests(base.SplitReviewTests):

    test_the_review_rests_on_every_part_and_checks_a_part_s_blocker_by_its_finder = None

    def split_view(self, claim, file="core/a.cpp", quote="int ticks = 0;"):
        rec = pr_review.submit(self.board, "demo", 5, self.gh)
        read = rec["task_id"]
        self.board.claim(read, "lumo")
        self.board.submit_result(read, "lumo", [base.concern(0, file, quote, claim)],
                                 "Read core/a.cpp (full), core/b.cpp (full).")
        self.board.claim(read, "lumo")
        self.board.submit_result(read, "lumo", [], "Read core/c.cpp (full).")
        return rec, self.board.peek(read)

    def rows(self, claim, **where):
        rec, view = self.split_view(claim, **where)
        proj = load_project("demo", self.projects)
        held, rows = pr_rules.apply(self.board, proj, rec, view, False, set())
        return [f["why"] for f in rows["followups"]], held["result"]["concerns"]

    def test_a_part_s_claim_that_the_change_lacks_what_another_part_adds_is_a_follow_up(self):
        why, held = self.rows("`ticks` is set but `c_limit` is not in this diff, so nothing caps it.")
        self.assertEqual(why, ["the claim says c_limit is missing from the change, but part 2's "
                               "core/c.cpp has it"])
        self.assertEqual(held, [])

    def test_a_blocker_is_held_and_the_reason_is_noted_for_the_hand_check_never_demoted(self):
        claim = "this change adds no test for `c_limit`, which caps `ticks`."
        rec, view = self.split_view(claim)
        result = view["result"]
        view = {**view, "result": {**result, "concerns": [], "blockers": [
            {**c, "severity": "blocker"} for c in result["concerns"]]}}
        proj = load_project("demo", self.projects)
        held, rows = pr_rules.apply(self.board, proj, rec, view, False, set())
        self.assertEqual([b["finding"] for b in held["result"]["blockers"]], [0])
        self.assertEqual(rows["followups"], [])
        self.assertEqual(rows["split_notes"], [{
            "finding": 0, "file": "core/a.cpp", "quote": "int ticks = 0;",
            "why": "the claim says c_limit is missing from the change, but part 2's core/c.cpp has it"}])
        rec["review"] = {}
        pr_rules.keep(self.board, rec, held, rows, [])
        self.assertEqual(rec["review"]["split_notes"], rows["split_notes"])

    def test_a_read_that_is_not_split_applies_no_such_rule(self):
        rec, view = self.split_view("`ticks` is set but `c_limit` is not in this diff.")
        whole = {k: v for k, v in view.items() if k != "parts"}
        proj = load_project("demo", self.projects)
        rows = pr_rules.apply(self.board, proj, rec, whole, False, set())[1]
        self.assertEqual([f["why"] for f in rows["followups"]], [pr_rules.NO_HOLD])

    def test_a_claim_that_names_code_no_part_adds_is_a_follow_up_only_because_no_concern_holds(self):
        why, held = self.rows("`ticks` is set but `d_limit` is not in this diff, so nothing caps it.")
        self.assertEqual(why, [pr_rules.NO_HOLD])
        self.assertEqual(held, [])
        self.assertEqual(pr_rules.REVIEW_RULES, "r22")


if __name__ == "__main__":
    unittest.main()
