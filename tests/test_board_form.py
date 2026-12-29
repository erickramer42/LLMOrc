"""Tests of a large_diff_read answer's form (ld16, b33): board-given finding numbers, the prefilled note, facts_workers."""

import clean_env  # noqa: F401  # isort: skip
import json
import sys
from pathlib import Path
from unittest import mock

TESTS = Path(__file__).resolve().parent
for p in (TESTS.parent, TESTS):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from llmorch import pack_facts  # noqa: E402
from tasks import kinds, worker_pool  # noqa: E402
from tasks.board import FACTS_FILE  # noqa: E402
from test_tasks_large_diff import READ, LargeDiffTestCase, finding  # noqa: E402

CONCERN = finding(severity="concern", quote="int count = 0;", claim="count never resets between drives.")
REMOVED = finding(finding=1, quote="void tick() { count++; }")
MISSING = dict(CONCERN, quote="int count = 2;")


def bare(item):
    return {k: v for k, v in item.items() if k != "finding"}


UNNUMBERED = bare(CONCERN)


class NumberTests(LargeDiffTestCase):

    def outcomes(self, task_id):
        return [[(o["finding"], o["outcome"], o.get("numbered", False)) for o in a["outcomes"]]
                for a in self.record(task_id)["attempts"]]

    def test_a_number_never_refuses_a_finding_and_a_resent_passed_item_stands_as_it_was(self):
        cases = {
            "no number": ([[UNNUMBERED]], [[(0, "passed", True)]], [], [0], []),
            "no number beside a given 0": ([[finding(), UNNUMBERED]],
                                           [[(0, "passed", False), (1, "passed", True)]], [0], [1], []),
            "two findings under one number": ([[finding(), CONCERN]],
                                              [[(0, "passed", False), (1, "passed", True)]], [0], [1], []),
            "a passed item resent": ([[finding(), REMOVED], [finding()]],
                                     [[(0, "passed", False), (1, "rejected", False)], [(0, "passed", False)]],
                                     [0], [], [1]),
            "a passed item resent with no number": (
                [[finding(), REMOVED], [bare(finding())]],
                [[(0, "passed", False), (1, "rejected", False)], [(0, "passed", True)]], [0], [], [1]),
            "an item and its copy with no number in one answer": (
                [[finding(), bare(finding())]], [[(0, "passed", False), (0, "passed", True)]], [0], [], []),
            "another finding under a passed number": (
                [[finding(), REMOVED], [CONCERN]],
                [[(0, "passed", False), (1, "rejected", False)], [(2, "passed", True)]], [0], [2], [1]),
            "a numbered item's fix under the number first sent": (
                [[finding(), MISSING], [CONCERN]],
                [[(0, "passed", False), (1, "rejected", True)], [(1, "passed", True)]], [0], [1], []),
            "a numbered item's fix with no number": (
                [[finding(), bare(MISSING)], [UNNUMBERED]],
                [[(0, "passed", False), (1, "rejected", True)], [(1, "passed", True)]], [0], [1], []),
            "an item of the wrong shape with no number takes none": (
                [[dict(UNNUMBERED, severity="minor"), UNNUMBERED], []],
                [[(None, "rejected", False), (0, "passed", True)], []], [], [0], []),
            "an item whose number is a list, then its retry": (
                [[finding(finding=[0])], [finding()]],
                [[([0], "rejected", False)], [(0, "passed", False)]], [0], [], []),
            "an item whose number is an object, then its retry": (
                [[finding(finding={"n": 0})], [finding()]],
                [[({"n": 0}, "rejected", False)], [(0, "passed", False)]], [0], [], []),
        }
        for name, (answers, outcomes, blockers, concerns, unverified) in cases.items():
            with self.subTest(name):
                task_id, _ = self.claimed()
                for items in answers:
                    out = self.board.submit_result(task_id, "lumo", items, note=READ)
                self.assertEqual(self.outcomes(task_id), outcomes)
                self.assertEqual(out["state"], "done")
                self.assertEqual(tuple([f["finding"] for f in out["result"][k]]
                                       for k in ("blockers", "concerns", "unverified")),
                                 (blockers, concerns, unverified))

    def test_a_numbered_item_is_checked_as_any_and_comes_back_under_the_number_it_was_given(self):
        task_id, _ = self.claimed()
        hedged = dict(CONCERN, severity="blocker", claim="tick() might drop ticks past 10.")
        retry = self.board.submit_result(task_id, "lumo", [finding(), hedged, MISSING], note=READ)
        self.assertEqual([(r["finding"], r["why"]) for r in retry["rejected"]],
                         [(1, "the claim hedges"), (2, "the quote is not in core/a.cpp at " + self.head[:12])])
        again = self.board.claim(task_id, "lumo")
        self.assertEqual([r["item"] for r in again["rejected"]],
                         [dict(hedged, finding=1), dict(MISSING, finding=2)])
        out = self.board.submit_result(task_id, "lumo", [dict(hedged, finding=1, severity="concern")])
        self.assertEqual(([c["finding"] for c in out["result"]["concerns"]],
                          [u["finding"] for u in out["result"]["unverified"]]), ([1], [2]))

    def test_a_reused_index_in_a_second_read_or_an_earlier_finding_is_still_refused(self):
        task_id = self.post()
        self.board.claim(task_id, "lumo")
        unclear = {"finding": 0, "verdict": "unclear", "reason": "The files leave the caller open."}
        retry = self.board.submit_result(task_id, "lumo", [unclear, dict(unclear, reason="Still open.")])
        self.assertEqual([r["why"] for r in retry["rejected"]], ["finding 0 already has an item"])
        earlier = [{"severity": "concern", "file": "core/a.cpp", "quote": "int count = 0;", "claim": "x."}]
        task_id = self.post_diff(earlier=earlier)["task_id"]
        self.board.claim(task_id, "other")
        stands = {"earlier": 0, "verdict": "stands", "reason": "Nothing changed it."}
        retry = self.board.submit_result(task_id, "other", [stands, dict(stands, reason="Again.")], note=READ)
        self.assertEqual([(r["finding"], r["why"]) for r in retry["rejected"]],
                         [(kinds.MAX_FINDINGS, f"finding {kinds.MAX_FINDINGS} already has an item")])


class NoteTests(LargeDiffTestCase):

    def test_the_claim_lists_the_changed_files_to_mark_and_the_list_unmarked_is_still_refused(self):
        task_id, bundle = self.claimed()
        self.assertEqual(bundle["note"], "core/a.cpp (full or part)")
        self.assertIn(kinds.PREFILL_LINES, bundle["instructions"])
        self.assertIn("The task's note: core/a.cpp (full or part)\n", worker_pool.prompt(bundle, ""))
        retry = self.board.submit_result(task_id, "lumo", [finding()], note=bundle["note"])
        self.assertEqual([r["why"] for r in retry["rejected"]],
                         ["the note names these changed files with neither (full) nor (part): core/a.cpp; "
                          "mark each file you name"])
        out = self.board.submit_result(task_id, "lumo", [], note="core/a.cpp (full)")
        self.assertEqual((out["state"], out["result"]["partial"]), ("done", []))

    def test_a_task_posted_under_ld15_reads_its_own_text_with_no_note(self):
        task_id = self.post_diff()["task_id"]
        self.board._write({**self.record(task_id), "kind_version": "ld15"})
        bundle = self.board.claim(task_id, "lumo")
        self.assertEqual(bundle["instructions"], kinds.LD15_INSTRUCTIONS)
        self.assertNotIn("note", bundle)
        self.assertEqual(kinds.LARGE_DIFF_READ_INSTRUCTIONS.replace(kinds.PREFILL_LINES, ""),
                         kinds.LD15_INSTRUCTIONS)


class FactsTests(LargeDiffTestCase):

    def facts_for(self, patterns):
        data = json.loads(self.projects.read_text(encoding="utf-8"))
        data["projects"]["demo"]["facts_workers"] = patterns
        self.projects.write_text(json.dumps(data), encoding="utf-8")

    def test_the_facts_file_goes_only_to_a_worker_the_project_names_and_is_off_by_default(self):
        fact = ["core/a.cpp: tick() compares count with 10."]
        for patterns, worker, facts, given in (([], "lumo", fact, False), (["stdio*"], "lumo", fact, False),
                                               (["stdio*"], "stdio-1", fact, True),
                                               (["stdio*"], "stdio-2", [], False)):
            with self.subTest(patterns=patterns, worker=worker, facts=facts), \
                    mock.patch.object(pack_facts, "diff_facts", return_value=facts):
                self.facts_for(patterns)
                task_id = self.post_diff()["task_id"]
                bundle = self.board.claim(task_id, worker)
                self.assertEqual("facts" in bundle, given)
                self.assertEqual((self.board.dir / self.record(task_id)["diff"]["path"]).with_name(
                    FACTS_FILE).is_file(), given)
                self.assertEqual(bundle["instructions"].endswith(kinds.FACTS_PARAGRAPH), given)
                if given:
                    text = Path(bundle["facts"]["read_from"]).read_text(encoding="utf-8")
                    self.assertEqual((text.splitlines(), bundle["facts"]["lines"]),
                                     ([pack_facts.SECTION_TITLE, *fact], 1))
                    self.assertIn("=== FACTS ===", worker_pool.prompt(bundle, ""))
                self.board.submit_result(task_id, worker, [], note=READ)

    def test_a_task_posted_under_ld15_gets_no_facts(self):
        self.facts_for(["lumo"])
        task_id = self.post_diff()["task_id"]
        self.board._write({**self.record(task_id), "kind_version": "ld15"})
        with mock.patch.object(pack_facts, "diff_facts", return_value=["core/a.cpp: a fact."]):
            self.assertNotIn("facts", self.board.claim(task_id, "lumo"))
