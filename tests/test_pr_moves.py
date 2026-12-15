"""A read of a mostly-moved change over the size cap (ADR-0102): the plan, the cut diff, the board and the review."""

import json
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest import mock

TESTS = Path(__file__).resolve().parent
for p in (TESTS.parent, TESTS):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from tasks import board_moves, kinds, pr_moves, pr_review  # noqa: E402
from tasks.board import TaskError  # noqa: E402
from tasks.projects import MovesRule, Project, ProjectError  # noqa: E402
from test_pr_review import PullTestCase  # noqa: E402


def git(root: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(root), "-c", "user.name=t", "-c",
                           "user.email=t@example.invalid", "-c", "core.autocrlf=false", *args],
                          capture_output=True, check=True).stdout.decode().strip()


def block(name: str, n: int = 30):
    return [f"int {name}{i}() {{ return {i} * 31 + 7; }}" for i in range(n)]


def text(lines):
    return "\n".join(lines) + "\n"


ALPHA, BETA = block("alpha"), block("beta")
FILLER = block("mid", 40)
HOST = block("host", 40)
BIG = ["#include <core>"] + ALPHA + FILLER + BETA + ["int tail() { return 1; }"]
CMAKE = "add_library(core core/big.cpp core/host.cpp)\n"


def base_files():
    return {"core/big.cpp": text(BIG), "core/host.cpp": text(HOST), "CMakeLists.txt": CMAKE}


def moved_files(extra_alpha=()):
    """Alpha moves to a new file, beta into the middle of host.cpp, one mid line changes."""
    mid = [l.replace("mid10() { return 10", "mid10() { return 1010") for l in FILLER]
    return {"core/big.cpp": text(["#include <core>"] + mid + ["int tail() { return 1; }"]),
            "core/alpha.cpp": text(ALPHA[:15] + list(extra_alpha) + ALPHA[15:]),
            "core/host.cpp": text(HOST[:20] + BETA + HOST[20:]),
            "CMakeLists.txt": "add_library(core core/big.cpp core/host.cpp core/alpha.cpp)\n"}


def write(root: Path, files: dict, gone=()) -> str:
    for path, body in files.items():
        (root / path).parent.mkdir(parents=True, exist_ok=True)
        (root / path).write_text(body, encoding="utf-8", newline="")
    for path in gone:
        (root / path).unlink()
    git(root, "add", "-A")
    git(root, "commit", "-qm", "c")
    return git(root, "rev-parse", "HEAD")


class PlanCase(unittest.TestCase):

    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)
        git(self.root, "init", "-q", "-b", "main")
        self.base = write(self.root, base_files())
        self.proj = Project(name="t", root=self.root)
        self.cap = mock.patch.object(kinds, "MAX_DIFF_LINES", 40)
        self.cap.start()
        self.addCleanup(self.cap.stop)

    def head(self, files=None, gone=()):
        return write(self.root, files or moved_files(), gone)

    def plan(self, head, proj=None):
        return pr_moves.plan(proj or self.proj, self.base, head)

    def window_lines(self, head, got):
        shown = board_moves.reduce(self.proj.diff(self.base, head)[0], got["payload"],
                                   lambda p: self.proj.show(head, p))
        return shown


class PlanTests(PlanCase):

    def test_a_cut_keeps_the_unmatched_hunks_and_the_build_file_and_counts_them_alone(self):
        head = self.head()
        raw = self.proj.diff(self.base, head)
        self.assertGreater(raw[2], kinds.MAX_DIFF_LINES)
        got = self.plan(head)
        files = got["payload"]["files"]
        self.assertEqual(got["payload"]["unmatched"], 4)
        self.assertEqual(sorted(files), ["CMakeLists.txt", "core/alpha.cpp", "core/big.cpp",
                                         "core/host.cpp"])
        self.assertEqual(files["core/alpha.cpp"], {"keep": [], "landed": [[1, 30]], "header": False})
        self.assertEqual((len(files["core/big.cpp"]["keep"]), files["core/big.cpp"]["landed"]),
                         (1, []))
        self.assertEqual((files["core/host.cpp"]["keep"], files["core/host.cpp"]["landed"]),
                         ([], [[21, 50]]))
        self.assertTrue(files["CMakeLists.txt"]["header"])
        self.assertLessEqual(got["record"]["read_lines"], kinds.MAX_DIFF_LINES)

    def test_every_moved_block_is_recorded_with_where_it_came_from_and_went(self):
        got = self.plan(self.head())
        self.assertEqual([(b["from"], b["to"], b["lines"]) for b in got["payload"]["blocks"]], [
            ("core/big.cpp:2-31", "core/alpha.cpp:1-30", 30),
            ("core/big.cpp:72-101", "core/host.cpp:21-50", 30)])
        self.assertEqual(got["record"]["blocks"], got["payload"]["blocks"])

    def test_the_cut_diff_has_the_edit_the_build_file_and_context_around_where_code_landed(self):
        head = self.head()
        shown = self.window_lines(head, self.plan(head))
        self.assertIn("+int mid10() { return 1010 * 31 + 7; }", shown)
        self.assertIn("+add_library(core core/big.cpp core/host.cpp core/alpha.cpp)", shown)
        self.assertNotIn("alpha", shown.replace("core/alpha.cpp", ""))
        self.assertNotIn("beta", shown)
        host = shown[shown.index("diff --git a/core/host.cpp"):]
        self.assertEqual(re.findall(r"^@@ .* @@$", host, re.M),
                         ["@@ -11,10 +11,10 @@", "@@ -21,10 +51,10 @@"])
        self.assertEqual(re.findall(r"^ (int host\d+)", host, re.M),
                         [f"int host{i}" for i in list(range(10, 20)) + list(range(20, 30))])
        for header in re.finditer(r"^@@ -(\d+),(\d+) \+(\d+),\d+ @@\n((?: .*\n)+)", host, re.M):
            old, count, new = (int(header.group(i)) for i in (1, 2, 3))
            context = [l[1:] for l in header.group(4).splitlines()]
            self.assertEqual(text(context), text(HOST[old - 1:old - 1 + count]))
            self.assertEqual(text(context), text((HOST[:20] + BETA + HOST[20:])[new - 1:new - 1 + count]))

    def test_an_insertion_among_moved_lines_that_a_removed_line_elsewhere_matches_is_kept(self):
        trivial = "    return 0;"
        at = 1 + len(ALPHA) + 25
        write(self.root, {"core/big.cpp": text(BIG[:at] + [trivial] + BIG[at:])})
        self.base = git(self.root, "rev-parse", "HEAD")
        head = self.head(moved_files([trivial]))
        got = self.plan(head)
        self.assertEqual(got["payload"]["unmatched"], 4)
        self.assertEqual(len(got["payload"]["files"]["core/alpha.cpp"]["keep"]), 1)
        self.assertEqual(len(got["payload"]["files"]["core/big.cpp"]["keep"]), 2)
        shown = self.window_lines(head, got)
        self.assertIn("+" + trivial, shown)
        self.assertIn("-" + trivial, shown)


class FallbackTests(PlanCase):

    def test_each_case_that_cannot_be_cut_reads_as_before(self):
        head = self.head()
        edits = {"core/big.cpp": text(BIG[:5] + ["int changed() { return 99; }"] + BIG[6:])}
        cases = [
            ("moves off", dict(proj=replace(self.proj, moves=None)), None),
            ("unmatched over the cap", dict(patch=1), None),
            ("what remains over the cap", dict(patch=3), None),
            ("no block long enough", dict(
                proj=replace(self.proj, moves=MovesRule(context=10, min_block=10_000))), None)]
        for why, spec, _ in cases:
            with self.subTest(why), mock.patch.object(
                    kinds, "MAX_DIFF_LINES", spec.get("patch", 40)):
                self.assertIsNone(self.plan(head, spec.get("proj")))
        with self.subTest("an edit with no moved block"):
            git(self.root, "checkout", "-q", "-b", "plain", self.base)
            self.assertIsNone(self.plan(write(self.root, edits)))
        with self.subTest("a range git cannot read"):
            self.assertIsNone(pr_moves.plan(self.proj, "0" * 40, head))

    def test_a_change_with_no_moved_hunk_left_after_the_check_is_not_cut(self):
        with mock.patch.object(board_moves, "reduce", side_effect=ProjectError("x")):
            self.assertIsNone(self.plan(self.head()))


class BoardCase(PullTestCase):

    def setUp(self):
        super().setUp()
        self.configure(worktrees="trees")
        root = self.tmp / "proj"
        git(root, "checkout", "-q", "main")
        self.base2 = write(root, base_files())
        git(root, "checkout", "-q", "-b", "mv")
        self.head2 = write(root, moved_files())
        self.fake.pull["head"]["sha"] = self.head2
        self.fake.pull["base"]["sha"] = self.base2
        cap = mock.patch.object(kinds, "MAX_DIFF_LINES", 40)
        cap.start()
        self.addCleanup(cap.stop)


class SubmitTests(BoardCase):

    def test_a_mostly_moved_change_over_the_cap_is_read_and_its_moves_are_recorded(self):
        rec = pr_review.submit(self.board, "demo", 5, self.gh)
        task = self.record(rec["task_id"])
        self.assertEqual(self.fake.posted, [])
        self.assertLessEqual(task["diff"]["changed_lines"], kinds.MAX_DIFF_LINES)
        self.assertEqual(task["diff"]["unmatched"], 4)
        self.assertEqual(rec["moves"]["unmatched"], 4)
        self.assertEqual(len(task["diff"]["moved"]), 2)
        shown = (self.board.dir / task["diff"]["path"]).read_text(encoding="utf-8")
        self.assertNotIn("beta", shown)
        self.assertIn("core/host.cpp", task["files"])

    def test_the_posted_review_names_each_moved_block_as_checked_unchanged(self):
        rec = pr_review.submit(self.board, "demo", 5, self.gh)
        self.answer(rec["task_id"], [], "Read core/big.cpp (full), core/host.cpp (part), CMakeLists.txt (full).")
        out = pr_review.review(self.board, "demo", 5, self.gh)
        body = self.fake.posted[-1]["body"]
        self.assertIn("Checked: moved unchanged, 2 blocks, 60 lines", body)
        self.assertIn("- `core/big.cpp:2-31` to `core/alpha.cpp:1-30` (30 lines)", body)
        self.assertIn("- `core/big.cpp:72-101` to `core/host.cpp:21-50` (30 lines)", body)
        self.assertEqual(out["review"]["event"], "APPROVE")
        self.assertEqual(self.record(rec["task_id"])["result"]["moved"], rec["moves"]["blocks"])

    def test_a_change_the_cut_cannot_bring_under_the_cap_is_still_skipped(self):
        cases = [("moves off", {"moves": False}, 40), ("over the cap after the cut", {}, 3)]
        for why, config, cap in cases:
            with self.subTest(why), mock.patch.object(kinds, "MAX_DIFF_LINES", cap):
                self.configure(**config)
                self.fake.posted.clear()
                pr_review.record_path(self.board, "owner/demo", 5, self.head2).unlink(
                    missing_ok=True)
                rec = pr_review.submit(self.board, "demo", 5, self.gh)
                self.assertIsNone(rec["task_id"])
                self.assertIn("over the review cap", self.fake.posted[0]["body"])
                self.assertNotIn("moves", rec)

    def test_a_cut_read_is_never_split_into_parts(self):
        from tasks import board_split
        rec = pr_review.submit(self.board, "demo", 5, self.gh)
        task = self.record(rec["task_id"])
        rule = mock.Mock(splits=mock.Mock(return_value=True))
        proj = mock.Mock(split=rule)
        self.assertFalse(board_split.splits(proj, task, "w", mock.Mock(fullmatch=lambda c: True)))
        task["payload"].pop("moves")
        self.assertTrue(board_split.splits(proj, task, "w", mock.Mock(fullmatch=lambda c: True)))


class PayloadTests(unittest.TestCase):

    def test_a_malformed_plan_or_one_beside_whole_files_is_refused(self):
        good = {"context": 10, "unmatched": 1, "blocks": [], "files": {
            "a.cpp": {"keep": ["-1,2 +1,3"], "landed": [[4, 9]], "header": False}}}
        self.assertEqual(kinds.large_diff_payload({"base": "abc", "moves": good})["moves"], good)
        bad = [dict(good, context=-1), dict(good, files={}), dict(good, blocks="x"),
               dict(good, files={"a.cpp": {"keep": ["1-2"], "landed": [], "header": True}}),
               dict(good, files={"a.cpp": {"keep": [], "landed": [[4]], "header": True}})]
        for plan in bad:
            with self.subTest(plan), self.assertRaises(kinds.PayloadError):
                kinds.large_diff_payload({"base": "abc", "moves": plan})
        with self.assertRaisesRegex(kinds.PayloadError, "send one"):
            kinds.large_diff_payload({"base": "abc", "moves": good, "whole": ["a.cpp"]})

    def test_projects_json_sets_the_cut_or_turns_it_off(self):
        from tasks import projects
        self.assertEqual(projects._moves_rule({}, "p"), MovesRule())
        self.assertIsNone(projects._moves_rule(False, "p"))
        self.assertEqual(projects._moves_rule({"context": 4, "build_files": ["*.mk"]}, "p"),
                         MovesRule(("*.mk",), 4, 4))
        self.assertTrue(MovesRule().is_build("core/CMakeLists.txt"))
        self.assertTrue(MovesRule().is_build("cmake/Tools.cmake"))
        self.assertFalse(MovesRule().is_build("core/a.cpp"))
        for bad in ({"context": -1}, {"nope": 1}, {"min_block": 0}, True, []):
            with self.subTest(bad), self.assertRaises(ProjectError):
                projects._moves_rule(bad, "p")


if __name__ == "__main__":
    unittest.main()
