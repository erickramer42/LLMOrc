"""The large_diff_read kind (ADR-0006, amendment of 2026-12-01): the diff
written at submit, its cap, the changed files listed, the checks on a
worker's findings and the answer with nothing found. Same temporary
repository as test_tasks. No model, no network.
"""

import contextlib
import io
import json
import os
import sys
import unittest
from pathlib import Path
from unittest import mock

TESTS = Path(__file__).resolve().parent
for p in (TESTS.parent, TESTS):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from tasks import __main__ as cli  # noqa: E402
from tasks import kinds  # noqa: E402
from tasks.board import TaskError  # noqa: E402
from test_tasks import BoardTestCase, _git  # noqa: E402

LD = kinds.LARGE_DIFF_READ
NEW_LINE = "void tick() { if (count < 10) count++; }"


def finding(**kw):
    out = {"finding": 0, "severity": "blocker", "file": "core/a.cpp", "quote": NEW_LINE,
           "claim": "tick() stops at 10 and nothing reports the dropped ticks."}
    out.update(kw)
    return out


class LargeDiffTestCase(BoardTestCase):

    def post_diff(self, **payload):
        return self.board.submit(LD, "demo", self.head, {"base": self.base, **payload})

    def claimed(self):
        task_id = self.post_diff()["task_id"]
        return task_id, self.board.claim(task_id, "lumo")


class SubmitTests(LargeDiffTestCase):

    def test_submit_writes_the_diff_and_lists_the_changed_files_and_their_rules(self):
        out = self.post_diff()
        self.assertEqual(out["files"], ["core/a.cpp", "README.md", "rules/core.md"])
        self.assertEqual(out["diff"], {"base": self.base, "changed_lines": 2,
                                       "changed_files": 1})
        rec = self.record(out["task_id"])
        text = (self.board.dir / rec["diff"]["path"]).read_bytes().decode("utf-8")
        self.assertIn("+" + NEW_LINE, text)
        self.assertEqual(rec["cost"]["diff_chars"], len(text))
        self.assertEqual(rec["kind_version"], kinds.LARGE_DIFF_READ_VERSION)
        self.assertEqual(self.board.list()[0]["changed_lines"], 2)

    def test_deleted_files_are_not_listed_and_never_listed_paths_stay_out_of_the_diff(self):
        (self.work / "core" / "b.cpp").write_text("int b = 1;\n", encoding="utf-8")
        (self.work / "local").mkdir()
        (self.work / "local" / "secret.txt").write_text("zanzibar\n", encoding="utf-8")
        _git(self.work, "add", "-f", "core/b.cpp", "local/secret.txt")
        _git(self.work, "rm", "-q", "README.md")
        _git(self.work, "commit", "-q", "-m", "more")
        self.head = _git(self.work, "rev-parse", "HEAD")
        out = self.post_diff()
        self.assertEqual(out["files"][:2], ["core/a.cpp", "core/b.cpp"])
        self.assertEqual(out["diff"]["changed_files"], 3)
        text = (self.board.dir / self.record(out["task_id"])["diff"]["path"]).read_text(
            encoding="utf-8")
        self.assertIn("README.md", text)
        self.assertNotIn("secret", text)

    def test_a_diff_over_the_cap_or_empty_is_refused(self):
        with mock.patch.object(kinds, "MAX_DIFF_LINES", 1), \
                self.assertRaisesRegex(TaskError, "2 changed lines in 1 files, over the cap"):
            self.post_diff()
        with mock.patch.object(kinds, "MAX_DIFF_FILES", 0), \
                self.assertRaisesRegex(TaskError, "over the cap"):
            self.post_diff()
        with self.assertRaisesRegex(TaskError, "no change from"):
            self.board.submit(LD, "demo", self.head, {"base": self.head})
        with self.assertRaisesRegex(TaskError, "base must be non-empty text"):
            self.board.submit(LD, "demo", self.head, {})
        self.assertEqual(self.board.list(), [])

    def test_the_claim_gives_the_diff_path_and_no_findings(self):
        task_id, bundle = self.claimed()
        self.assertTrue(Path(bundle["diff"]["read_from"]).is_file())
        self.assertEqual(bundle["diff"]["base"], self.base)
        self.assertNotIn("findings", bundle)
        self.assertEqual(bundle["instructions"], kinds.LARGE_DIFF_READ_INSTRUCTIONS)
        self.assertEqual([f["path"] for f in bundle["files"]][0], "core/a.cpp")


class AnswerTests(LargeDiffTestCase):

    def test_checked_findings_come_back_by_severity(self):
        task_id, _ = self.claimed()
        out = self.board.submit_result(task_id, "lumo", [
            finding(),
            finding(finding=1, severity="concern", quote="int count = 0;",
                    claim="count might need a reset between drives.")])
        self.assertEqual(out["state"], "done")
        self.assertEqual([f["finding"] for f in out["result"]["blockers"]], [0])
        self.assertEqual([f["finding"] for f in out["result"]["concerns"]], [1])
        self.assertEqual(out["result"]["unverified"], [])
        self.assertEqual(out["diff"]["changed_lines"], 2)

    def test_a_hedged_blocker_and_a_removed_line_come_back_then_are_unverified(self):
        task_id, _ = self.claimed()
        hedged = finding(claim="tick() might drop ticks past 10.")
        removed = finding(finding=1, severity="concern", quote="void tick() { count++; }")
        retry = self.board.submit_result(task_id, "lumo", [hedged, removed])
        self.assertEqual(retry["status"], "retry")
        self.assertEqual([r["why"] for r in retry["rejected"]],
                         ["the claim hedges", "the quote is not in core/a.cpp at "
                          + self.head[:12]])
        out = self.board.submit_result(task_id, "lumo", [dict(hedged, severity="concern")])
        self.assertEqual([f["finding"] for f in out["result"]["concerns"]], [0])
        self.assertEqual([u["finding"] for u in out["result"]["unverified"]], [1])

    def test_a_finding_needs_its_severity_file_quote_and_claim(self):
        task_id, _ = self.claimed()
        retry = self.board.submit_result(task_id, "lumo", [
            finding(severity="nit"), finding(finding=1, claim=""), {"finding": 2}])
        self.assertEqual([r["why"][:12] for r in retry["rejected"]],
                         ["severity mus", "a finding ne", "severity mus"])

    def test_nothing_found_needs_a_note(self):
        task_id, _ = self.claimed()
        retry = self.board.submit_result(task_id, "lumo", [])
        self.assertIn("no items and a note", retry["rejected"][0]["why"])
        out = self.board.submit_result(task_id, "lumo", [], note="Read the whole diff; nothing.")
        self.assertEqual(out["state"], "done")
        self.assertEqual(out["result"], {"blockers": [], "concerns": [], "unverified": [],
                                         "note": "Read the whole diff; nothing."})

    def test_no_items_and_no_note_twice_fails_the_task(self):
        task_id, _ = self.claimed()
        self.board.submit_result(task_id, "lumo", [], note="  ")
        self.assertEqual(self.board.submit_result(task_id, "lumo", [])["state"], "failed")

    def test_a_second_read_takes_no_note_in_place_of_items(self):
        task_id = self.post()
        self.board.claim(task_id, "lumo")
        retry = self.board.submit_result(task_id, "lumo", [], note="nothing")
        self.assertEqual(retry["status"], "retry")
        self.assertNotIn("note", retry["rejected"][0]["why"])

    def test_a_note_over_its_limit_is_refused(self):
        task_id, _ = self.claimed()
        with self.assertRaisesRegex(TaskError, "the note must be text"):
            self.board.submit_result(task_id, "lumo", [], note="x" * (kinds.MAX_NOTE + 1))


class LargeDiffCliTests(LargeDiffTestCase):

    def run_cli(self, *argv):
        env = {"LLMORCH_RECORDS_DIR": str(self.tmp / "records"),
               "LLMORCH_PROJECTS_FILE": str(self.projects)}
        out = io.StringIO()
        with mock.patch.dict(os.environ, env), contextlib.redirect_stdout(out):
            code = cli.main(list(argv))
        return code, json.loads(out.getvalue())

    def test_a_large_diff_read_runs_end_to_end_through_the_cli(self):
        empty = self.tmp / "items.json"
        empty.write_text("[]", encoding="utf-8")
        code, sub = self.run_cli("submit", "--project", "demo", "--kind", LD,
                                 "--commit", self.head, "--base", self.base)
        self.assertEqual((code, sub["diff"]["changed_files"]), (0, 1))
        tid = sub["task_id"]
        self.assertEqual(self.run_cli("claim", tid, "--worker", "w")[0], 0)
        code, out = self.run_cli("submit-result", tid, str(empty), "--worker", "w",
                                 "--note", "Read it all; nothing found.")
        self.assertEqual((code, out["state"]), (0, "done"))

    def test_a_second_read_without_findings_is_refused(self):
        code, out = self.run_cli("submit", "--project", "demo", "--commit", self.head)
        self.assertEqual(code, 1)
        self.assertIn("findings must be a non-empty list", out["error"])


if __name__ == "__main__":
    unittest.main()
