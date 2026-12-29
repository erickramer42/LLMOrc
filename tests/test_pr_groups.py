"""Reads of a renamed-file change over the cap: path rewrites counted as moved, and what remains read in groups of files (ADR-0013)."""

import clean_env  # noqa: F401  # isort: skip
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

TESTS = Path(__file__).resolve().parent
for p in (TESTS.parent, TESTS):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from tasks import board_moves, kinds, pr_groups, pr_moves, pr_reapprove, pr_review, pr_watch  # noqa: E402
from tasks.projects import Project  # noqa: E402
from test_pr_moves import BoardCase, git, text, write  # noqa: E402

LIB = [f"int lib{i}() {{ return {i} * 17 + 3; }}" for i in range(30)]
USERS = 7


def user(n: int, include: str, edit: str = "1") -> str:
    body = [f"int user{n}_{i}() {{ return {i}; }}" for i in range(12)]
    body[11] = f"int user{n}_edit() {{ return {edit}; }}"
    return text([f'#include "{include}"'] + body)


def before():
    files = {"old/lib.h": text(LIB)}
    files.update({f"src/m{n}.cpp": user(n, "old/lib.h") for n in range(USERS)})
    return files


def after(stale=None):
    files = {f"src/m{n}.cpp": user(n, "new/lib.h", "2") for n in range(USERS)}
    if stale is not None:
        files[f"src/m{stale}.cpp"] = user(stale, "wrong/lib.h", "2")
    files["new/lib.h"] = text(LIB[:10] + ["int lib_changed() { return 0; }"] + LIB[11:])
    return files


class GroupCase(unittest.TestCase):

    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)
        git(self.root, "init", "-q", "-b", "main")
        self.base = write(self.root, before())
        self.proj = Project(name="t", root=self.root)

    def head(self, files=None):
        return write(self.root, files or after(), gone=["old/lib.h"])

    def shown(self, head, got):
        return board_moves.reduce(self.proj.diff(self.base, head)[0], got["payload"],
                                  lambda p: self.proj.show(head, p))


class RewriteTests(GroupCase):

    def test_a_line_that_only_names_a_renamed_file_by_its_new_path_is_moved(self):
        head = self.head()
        got = pr_moves.plan(self.proj, self.base, head)
        self.assertEqual(got["payload"]["unmatched"], USERS * 2 + 2)
        rewrites = [b for b in got["payload"]["blocks"] if b.get("rewrite")]
        self.assertEqual([(b["from"], b["lines"]) for b in rewrites],
                         [(f"src/m{n}.cpp", 1) for n in range(USERS)])
        said = " ".join(pr_moves.lines({"moves": got["record"]}))
        self.assertIn("Checked: 7 lines in 7 files only name a renamed file by its new path", said)
        shown = self.shown(head, got)
        self.assertNotIn("include", shown)
        self.assertNotIn("user0_0()", shown)
        self.assertIn("user0_edit() { return 2; }", shown)

    def test_a_rewrite_to_a_path_that_is_not_the_renamed_file_is_read(self):
        head = self.head(after(stale=3))
        got = pr_moves.plan(self.proj, self.base, head)
        self.assertEqual(got["payload"]["unmatched"], USERS * 2 + 4)
        shown = self.shown(head, got)
        self.assertIn('#include "wrong/lib.h"', shown)
        self.assertEqual(shown.count("#include"), 2)

    def test_a_rewrite_of_a_build_file_is_dropped_and_its_other_lines_stay(self):
        write(self.root, {"CMakeLists.txt": "add_library(core old/lib.h)\nadd_x(a)\n"})
        base = git(self.root, "rev-parse", "HEAD")
        head = write(self.root, {**after(), "CMakeLists.txt": "add_library(core new/lib.h)\nadd_y(b)\n"},
                     gone=["old/lib.h"])
        got = pr_moves.plan(self.proj, base, head)
        shown = board_moves.reduce(self.proj.diff(base, head)[0], got["payload"],
                                   lambda p: self.proj.show(head, p))
        self.assertIn("+add_y(b)", shown)
        self.assertNotIn("add_library", shown)


class MovedIncluderTests(unittest.TestCase):
    """A file that moves one folder down keeps its include target: only the written path changes."""

    def mover(self, n: int, old: str, new: str) -> tuple:
        body = [f"int mover{n}_{i}() {{ return {i}; }}" for i in range(12)]
        body[11] = f"int mover{n}_edit() {{ return {n}; }}"
        edited = body[:11] + [f"int mover{n}_edit() {{ return {n + 1}; }}"]
        return text([old] + body), text([new] + edited)

    def run_case(self, cases):
        root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, root, ignore_errors=True)
        git(root, "init", "-q", "-b", "main")
        proj = Project(name="t", root=root)
        before_files = {"tests/x.h": "#pragma once\n", "tests/y.cpp": text(LIB)}
        after_files = {"tests/x.h": "#pragma once\n", "tests/app/y.cpp": text(LIB)}
        for n, (old, new) in enumerate(cases):
            before_files[f"tests/m{n}.cpp"], after_files[f"tests/app/m{n}.cpp"] = self.mover(
                n, old, new)
        base = write(root, before_files)
        head = write(root, after_files, gone=[p for p in before_files if p not in after_files])
        got = pr_moves.plan(proj, base, head)
        return board_moves.reduce(proj.diff(base, head)[0], got["payload"],
                                  lambda p: proj.show(head, p))

    def test_only_a_target_the_move_leaves_in_place_counts_as_the_same_line(self):
        shown = self.run_case([
            ('#include "x.h"', '#include "../x.h"'),
            ('#include "x.h"', '#include "../w.h"'),
            ('#include "x.h" // keep', '#include "../x.h" // drop'),
            ("// see tests/y.cpp.", "// see tests/app/y.cpp."),
            ("// see tests/y.cpp.", "// see tests/app/z.cpp."),
        ])
        self.assertNotIn('+#include "../x.h"\n', shown)
        self.assertNotIn("+// see tests/app/y.cpp.\n", shown)
        self.assertIn('+#include "../w.h"\n', shown)
        self.assertIn('+#include "../x.h" // drop\n', shown)
        self.assertIn("+// see tests/app/z.cpp.\n", shown)


class GroupPlanTests(GroupCase):

    def setUp(self):
        super().setUp()
        cap = mock.patch.object(kinds, "MAX_DIFF_FILES", 3)
        cap.start()
        self.addCleanup(cap.stop)

    def test_what_remains_over_the_file_cap_is_read_in_groups_of_files(self):
        head = self.head()
        self.assertIsNone(pr_moves.plan(self.proj, self.base, head))
        got = pr_groups.plan(self.proj, self.base, head)
        sizes = [len(g["whole"]) for g in got["groups"]]
        self.assertEqual((sizes, got["record"]["groups"]), ([1, 3, 3, 1], 4))
        self.assertEqual([p for g in got["groups"] for p in g["whole"]],
                         ["new/lib.h"] + [f"src/m{n}.cpp" for n in range(USERS)])
        self.assertEqual(got["groups"][0]["deleted"], ["old/lib.h"])
        self.assertEqual(got["record"]["read_files"], USERS + 1)

    def test_a_change_over_the_line_cap_or_that_fits_is_not_grouped(self):
        head = self.head()
        with mock.patch.object(kinds, "MAX_DIFF_LINES", 5):
            self.assertIsNone(pr_groups.plan(self.proj, self.base, head))
        with mock.patch.object(kinds, "MAX_DIFF_FILES", 100):
            self.assertIsNone(pr_groups.plan(self.proj, self.base, head))
        self.assertIsNone(pr_groups.plan(replace_moves_off(self.proj), self.base, head))

    def test_a_group_whose_diff_differs_from_the_cut_is_not_read(self):
        head = self.head()
        real, calls = pr_groups._sections, []

        def altered(text):
            calls.append(1)
            got = real(text)
            return got if len(calls) != 2 else {p: ("not the cut's header", hunks) for p, (_, hunks) in got.items()}
        with mock.patch.object(pr_groups, "_sections", side_effect=altered):
            self.assertIsNone(pr_groups.plan(self.proj, self.base, head))
        self.assertGreaterEqual(len(calls), 2)
        with mock.patch.object(pr_groups, "_sections", side_effect=real):
            self.assertIsNotNone(pr_groups.plan(self.proj, self.base, head))


def replace_moves_off(proj):
    from dataclasses import replace
    return replace(proj, moves=None)


class GroupBoardTests(BoardCase):

    def setUp(self):
        super().setUp()
        root = self.tmp / "proj"
        git(root, "checkout", "-q", "main")
        self.base3 = write(root, before())
        git(root, "checkout", "-q", "-b", "rename")
        self.head3 = write(root, after(), gone=["old/lib.h"])
        self.fake.pull["head"]["sha"] = self.head3
        self.fake.pull["base"]["sha"] = self.base3
        cap = mock.patch.object(kinds, "MAX_DIFF_FILES", 3)
        cap.start()
        self.addCleanup(cap.stop)
        loose = mock.patch.object(kinds, "MAX_DIFF_LINES", 6000)
        loose.start()
        self.addCleanup(loose.stop)

    def reply(self, task_id, worker, items=()):
        self.board.claim(task_id, worker)
        note = "Read " + ", ".join(f"{p} (full)" for p in self.record(task_id)["files"]) + "."
        out = self.board.submit_result(task_id, worker, list(items), note)
        self.assertEqual(out["state"], "done", out)

    def test_a_change_over_the_file_cap_posts_one_task_per_group_and_no_comment(self):
        rec = pr_review.submit(self.board, "demo", 5, self.gh)
        self.assertEqual(self.fake.posted, [])
        self.assertEqual(len(rec["group_tasks"]), 3)
        self.assertEqual(rec["moves"]["groups"], 4)
        first = self.record(rec["task_id"])
        self.assertEqual(first["payload"]["whole"], ["new/lib.h"])
        self.assertEqual(first["payload"]["deleted"], ["old/lib.h"])
        self.assertEqual(len(first["payload"]["elsewhere"]), kinds.MAX_DIFF_FILES)
        second = self.record(rec["group_tasks"][0])
        self.assertEqual(second["payload"]["whole"], [f"src/m{n}.cpp" for n in range(3)])
        self.assertNotIn("deleted", second["payload"])

    def test_a_push_withdraws_the_open_groups_after_the_first_is_done(self):
        rec = pr_review.submit(self.board, "demo", 5, self.gh)
        ids = [rec["task_id"], *rec["group_tasks"]]
        self.reply(ids[0], "lumo")
        proj = pr_review.github_project(self.board, "demo")
        out = pr_watch._withdraw_superseded(self.board, proj, 5, "f" * 40)
        self.assertEqual(sorted(out), sorted(ids[1:]))
        self.assertEqual([self.board.peek(t)["state"] for t in ids],
                         ["done", "withdrawn", "withdrawn", "withdrawn"])

    def test_a_carried_re_approval_withdraws_every_open_task_of_the_replaced_read(self):
        rec = pr_review.submit(self.board, "demo", 5, self.gh)
        ids = [rec["task_id"], *rec["group_tasks"]]
        self.reply(ids[0], "lumo")
        pr_reapprove._retire(self.board, rec, 5, "f" * 40)
        self.assertEqual([self.board.peek(t)["state"] for t in ids],
                         ["done", "withdrawn", "withdrawn", "withdrawn"])

    def test_the_view_is_done_once_every_group_has_answered(self):
        rec = pr_review.submit(self.board, "demo", 5, self.gh)
        ids = [rec["task_id"], *rec["group_tasks"]]
        self.reply(ids[0], "lumo")
        self.assertEqual(pr_review.pr_pair.state(self.board, rec), "claimed")
        self.reply(ids[1], "lumo2")
        self.reply(ids[2], "lumo3")
        self.reply(ids[3], "lumo4")
        view = pr_review.pr_pair.view(self.board, pr_review.github_project(self.board, "demo"), rec)
        self.assertEqual((view["state"], len(view["groups"])), ("done", 4))

    def test_a_group_that_failed_never_approves(self):
        rec = pr_review.submit(self.board, "demo", 5, self.gh)
        ids = [rec["task_id"], *rec["group_tasks"]]
        for task_id, worker in zip(ids[:3], ("lumo", "lumo2", "lumo3")):
            self.reply(task_id, worker)
        self.board.withdraw(ids[3], "worker gone")
        self.assertEqual(pr_review.pr_pair.state(self.board, rec), "withdrawn")
        out = pr_review.review(self.board, "demo", 5, self.gh)
        self.assertNotEqual((out.get("review") or {}).get("event"), "APPROVE")

    def test_an_oversize_head_with_earlier_findings_gets_group_reads_that_carry_them(self):
        held = {"severity": "blocker", "file": "src/m4.cpp", "quote": "x", "claim": "held"}
        loose = {"severity": "blocker", "file": "docs/elsewhere.md", "quote": "y", "claim": "loose"}
        plan = {"read": "full", "round": 2, "earlier_findings": [held, loose]}
        with mock.patch.object(pr_review.pr_rules, "plan", return_value=plan):
            rec = pr_review.submit(self.board, "demo", 5, self.gh)
        self.assertEqual(self.fake.posted, [])
        self.assertNotIn("over_cap", rec)
        ids = [rec["task_id"], *rec.get("group_tasks", [])]
        self.assertEqual([[f["claim"] for f in self.record(t)["payload"]["earlier"]] for t in ids],
                         [["loose"], ["loose"], ["held", "loose"], ["loose"]])
        self.assertEqual(rec["group_earlier"], [[1], [1], [0, 1], [1]])


class EarlierTests(unittest.TestCase):

    @staticmethod
    def result(*said):
        out = {v: [] for v in kinds.EARLIER_VERDICTS}
        for j, verdict in said:
            out[verdict].append({"earlier": j, "finding": kinds.MAX_FINDINGS + j, "verdict": verdict,
                                 "file": "f", "quote": "q", "reason": f"{verdict} {j}"})
        return {"earlier": out}

    def test_a_carried_finding_passes_only_when_every_group_that_carried_it_passed_it(self):
        found = [{"severity": "blocker", "file": "f", "quote": "q", "claim": "c"}] * 4
        record = {"earlier_findings": found, "group_earlier": [[1, 2, 3], [0, 1, 2, 3]]}
        out = pr_groups.earlier(record, [
            self.result((0, "fixed"), (1, "fixed"), (2, "fixed")),
            self.result((0, "fixed"), (1, "stands"), (2, "refuted"))])
        self.assertEqual([(i["earlier"], i["finding"]) for i in out["fixed"]],
                         [(0, kinds.MAX_FINDINGS)])
        self.assertEqual([i["earlier"] for i in out["stands"]], [1])
        self.assertEqual([(i["earlier"], i["reason"]) for i in out["refuted"]], [(2, "refuted 2")])
        self.assertNotIn(3, [i["earlier"] for v in out.values() for i in v])

    def test_without_a_share_map_every_earlier_finding_stands(self):
        found = [{"severity": "blocker", "file": "f", "quote": "q", "claim": "c"}]
        done = [self.result((0, "fixed"))]
        self.assertEqual(pr_groups.earlier({"earlier_findings": found}, done),
                         {v: [] for v in kinds.EARLIER_VERDICTS})
        self.assertIsNone(pr_groups.earlier({}, done))


class UnionTests(unittest.TestCase):

    def test_groups_findings_keep_their_group_and_their_files_in_part_join(self):
        from tasks import pr_pair, pr_rules
        item = {"finding": 0, "severity": "blocker", "file": "a.cpp", "quote": "x", "claim": "c"}
        results = [("G0", {"blockers": [item], "concerns": [], "unverified": [], "note": "n0",
                           "partial": ["a.cpp"], "unread": []}, "t0"),
                   ("G1", {"blockers": [{**item, "file": "b.cpp"}], "concerns": [],
                           "unverified": [], "note": "n1", "partial": ["b.cpp"],
                           "unread": ["c.cpp"]}, "t1")]
        out = pr_pair.union(results, lambda p: None, lambda t, n: None, disjoint=True)
        self.assertEqual([b["finding"] for b in out["blockers"]],
                         [0, pr_groups.shift(1)])
        self.assertEqual(pr_groups.source_index(out["blockers"][1]["finding"]), 1)
        self.assertEqual(pr_groups.source_index(pr_rules.SCOPED), None)
        self.assertEqual((out["partial"], out["unread"]), (["a.cpp", "b.cpp"], ["c.cpp"]))
        self.assertTrue(out["note"].startswith("Group 1: n0"))


if __name__ == "__main__":
    unittest.main()
