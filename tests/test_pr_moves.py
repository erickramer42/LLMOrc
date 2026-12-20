"""A read of a mostly-moved change over the size cap (ADR-0102): the plan, the cut diff, the board and the review."""

import clean_env  # noqa: F401  # isort: skip
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from dataclasses import replace
from datetime import datetime
from pathlib import Path
from unittest import mock

TESTS = Path(__file__).resolve().parent
for p in (TESTS.parent, TESTS):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from types import SimpleNamespace  # noqa: E402

from tasks import board_moves, kinds, merge_review, pr_full_read, pr_moves, pr_review  # noqa: E402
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
    mid = [row.replace("mid10() { return 10", "mid10() { return 1010") for row in FILLER]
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


def numbering_errors(proj, base, head, shown):
    """Each line of the cut diff's hunks that is not at its stated place in the base or head file."""
    bad = []
    for part in re.split(r"(?m)^diff --git ", shown)[1:]:
        names = re.match(r"a/(.*) b/(.*)", part.split("\n")[0])
        old_p, new_p = names.groups()
        base_lines = proj.show(base, old_p).split("\n") if "new file mode" not in part else []
        head_lines = proj.show(head, new_p).split("\n")
        body = part.split("\n")
        for at, line in enumerate(body):
            m = re.match(r"@@ -(\d+),(\d+) \+(\d+),(\d+) @@$", line)
            if not m:
                continue
            o, oc, n, nc = (int(x) for x in m.groups())
            o, n = o + (oc == 0), n + (nc == 0)
            seen_o = seen_n = 0
            for row in body[at + 1:]:
                if seen_o >= oc and seen_n >= nc:
                    break
                if row[:1] in " -":
                    bad += [row] * (base_lines[o - 1 + seen_o] != row[1:])
                    seen_o += 1
                if row[:1] in " +":
                    bad += [row] * (head_lines[n - 1 + seen_n] != row[1:])
                    seen_n += 1
    return bad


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

    def test_a_cut_drops_the_moved_lines_and_counts_the_rest_alone(self):
        head = self.head()
        raw = self.proj.diff(self.base, head)
        self.assertGreater(raw[2], kinds.MAX_DIFF_LINES)
        got = self.plan(head)
        files = got["payload"]["files"]
        self.assertEqual(got["payload"]["unmatched"], 4)
        self.assertEqual(files, {
            "CMakeLists.txt": {"old": [], "new": [], "header": True},
            "core/alpha.cpp": {"old": [], "new": [[1, 30]], "header": False},
            "core/big.cpp": {"old": [[2, 31], [72, 101]], "new": [], "header": False},
            "core/host.cpp": {"old": [], "new": [[21, 50]], "header": False}})
        self.assertEqual(got["record"]["read_lines"], 4)
        self.assertLessEqual(got["record"]["read_lines"], kinds.MAX_DIFF_LINES)

    def test_every_moved_block_is_recorded_with_where_it_came_from_and_went(self):
        got = self.plan(self.head())
        self.assertEqual(got["payload"]["blocks"], [
            {"from": "core/big.cpp", "to": "core/alpha.cpp", "lines": 30, "blocks": 1},
            {"from": "core/big.cpp", "to": "core/host.cpp", "lines": 30, "blocks": 1}])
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
                         [f"int host{i}" for i in range(10, 30)])
        self.assertEqual(numbering_errors(self.proj, self.base, head, shown), [])

    def test_a_moved_block_with_an_edited_line_keeps_the_edit_and_drops_the_rest(self):
        files = moved_files()
        edited = ALPHA[:7] + ["int alpha7() { return 700; }"] + ALPHA[8:]
        files["core/alpha.cpp"] = text(edited)
        head = self.head(files)
        got = self.plan(head)
        shown = self.window_lines(head, got)
        self.assertEqual(got["payload"]["files"]["core/alpha.cpp"]["new"], [[1, 7], [9, 30]])
        self.assertIn("+int alpha7() { return 700; }", shown)
        self.assertNotIn("alpha6", shown.replace("alpha7", "").replace("core/alpha.cpp", ""))
        self.assertEqual(numbering_errors(self.proj, self.base, head, shown), [])

    def test_an_insertion_among_moved_lines_that_a_removed_line_elsewhere_matches_is_kept(self):
        trivial = "    return 0;"
        at = 1 + len(ALPHA) + 25
        write(self.root, {"core/big.cpp": text(BIG[:at] + [trivial] + BIG[at:])})
        self.base = git(self.root, "rev-parse", "HEAD")
        head = self.head(moved_files([trivial]))
        got = self.plan(head)
        self.assertEqual(got["payload"]["unmatched"], 4)
        self.assertEqual(got["payload"]["files"]["core/alpha.cpp"]["new"], [[1, 15], [17, 31]])
        shown = self.window_lines(head, got)
        self.assertIn("+" + trivial, shown)
        self.assertIn("-" + trivial, shown)
        self.assertEqual(numbering_errors(self.proj, self.base, head, shown), [])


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
        self.assertNotIn("core/alpha.cpp", task["files"])

    def test_the_posted_review_names_each_moved_block_as_checked_unchanged(self):
        rec = pr_review.submit(self.board, "demo", 5, self.gh)
        self.answer(rec["task_id"], [], "Read core/big.cpp (full), core/host.cpp (part), CMakeLists.txt (full).")
        out = pr_review.review(self.board, "demo", 5, self.gh)
        body = self.fake.posted[-1]["body"]
        self.assertIn("Checked: moved unchanged, 60 lines in 2 file pairs", body)
        self.assertIn("- `core/big.cpp` to `core/alpha.cpp` (30 lines)", body)
        self.assertIn("- `core/big.cpp` to `core/host.cpp` (30 lines)", body)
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

    def test_a_safety_or_abi_pull_request_is_cut_as_a_full_read(self):
        for label in ("safety", "abi"):
            with self.subTest(label):
                self.fake.pull["labels"] = [{"name": label}]
                pr_review.record_path(self.board, "owner/demo", 5, self.head2).unlink(
                    missing_ok=True)
                rec = pr_review.submit(self.board, "demo", 5, self.gh)
                self.assertEqual((rec["read"], rec["moves"]["unmatched"]), ("full", 4))
                self.assertEqual(self.record(rec["task_id"])["diff"]["unmatched"], 4)

    def test_a_cut_read_is_never_split_into_parts(self):
        from tasks import board_split
        rec = pr_review.submit(self.board, "demo", 5, self.gh)
        task = self.record(rec["task_id"])
        rule = mock.Mock(splits=mock.Mock(return_value=True))
        proj = mock.Mock(split=rule)
        self.assertFalse(board_split.splits(proj, task, "w", mock.Mock(fullmatch=lambda c: True)))
        task["payload"].pop("moves")
        self.assertTrue(board_split.splits(proj, task, "w", mock.Mock(fullmatch=lambda c: True)))


class RouteTests(BoardCase):
    """Each read that skipped at the raw cap takes the cut as pr-submit does, or skips as before."""

    def merge(self):
        return merge_review.Merge(self.head2, self.base2, "2030-01-01", "move code (#5)", 5)

    def merge_pass(self, dry_run):
        spec = SimpleNamespace(limits=SimpleNamespace(daily_usd=1))
        proj = pr_review.github_project(self.board, "demo")
        return merge_review.review_merge(self.board, proj, spec, self.merge(), "main", dry_run,
                                         None, 1, datetime.now)

    def test_a_merge_over_the_cap_is_read_cut_by_moves_or_recorded_unread(self):
        cases = [("moves on", {}, "would read"), ("moves off", {"moves": False}, "not read")]
        for name, config, status in cases:
            with self.subTest(name):
                self.configure(**config)
                got = self.merge_pass(dry_run=True)
                self.assertEqual(got["status"], status)
                self.assertEqual("after moves" in got.get("why", ""), status == "would read")
        self.configure(moves={})
        with mock.patch.object(merge_review, "read_merge", side_effect=TaskError("x")) as read:
            self.merge_pass(dry_run=False)
        cut = read.call_args.args[-1]
        self.assertEqual(sorted(cut["payload"]["files"]),
                         ["CMakeLists.txt", "core/alpha.cpp", "core/big.cpp", "core/host.cpp"])

    def test_a_merge_digest_names_each_moved_block_as_checked_unchanged(self):
        entry = {"sha": self.head2, "pr": 5, "subject": "move code", "status": "done",
                 "findings": [], "cost_usd": 0.0, "moves": pr_moves.plan(
                     pr_review.github_project(self.board, "demo"), self.base2, self.head2)["record"]}
        lines = merge_review.digest({"project": "demo", "ref": "main", "since": "s", "started": "t",
                                     "spent_usd": 0, "daily_usd": 1, "lines": [],
                                     "merges": [entry]})
        text = "\n".join(lines)
        self.assertIn("Checked: moved unchanged, 60 lines in 2 file pairs", text)
        self.assertIn("- `core/big.cpp` to `core/host.cpp` (30 lines)", text)

    def full_read(self, record, files):
        proj = pr_review.github_project(self.board, "demo")
        path = self.tmp / "record.json"
        record = {"repo": "owner/demo", "pr": 5, "head": self.head2, "base": self.base2, **record}
        pr_full_read._post(self.board, proj, 5, path, record, files)
        return record

    def test_a_full_read_over_the_cap_is_cut_by_moves_or_not_posted_as_before(self):
        every = ["CMakeLists.txt", "core/alpha.cpp", "core/big.cpp", "core/host.cpp"]
        cases = [("a delta read's whole change", {"read": "delta"}, every, True),
                 ("every file read in part", {"read": "full"}, every, True),
                 ("files whose moves come from outside them", {"read": "full"}, ["core/host.cpp"],
                  False)]
        for name, record, files, cut in cases:
            with self.subTest(name), mock.patch.object(kinds, "MAX_DIFF_LINES", 20 if not cut
                                                      else 40):
                got = self.full_read(record, files)
                task = self.record(got["full_read"]["task_id"]) if "full_read" in got else None
                self.assertEqual(bool(task and task["payload"].get("moves")), cut)
                self.assertEqual(task is not None, cut)
                if cut:
                    self.assertEqual(got["full_read"]["moves"]["unmatched"], 4)
                    self.assertIn("Checked: moved unchanged", "\n".join(pr_moves.lines(got)))


class PayloadTests(unittest.TestCase):

    def test_a_malformed_plan_or_one_beside_whole_files_is_refused(self):
        good = {"context": 10, "unmatched": 1, "blocks": [], "files": {
            "a.cpp": {"old": [[1, 2]], "new": [[4, 9]], "header": False}}}
        self.assertEqual(kinds.large_diff_payload({"base": "abc", "moves": good})["moves"], good)
        bad = [dict(good, context=-1), dict(good, files={}), dict(good, blocks="x"),
               dict(good, files={"a.cpp": {"old": [], "new": [[9, 4]], "header": True}}),
               dict(good, files={"a.cpp": {"old": [], "new": [[4]], "header": True}})]
        for plan in bad:
            with self.subTest(plan), self.assertRaises(kinds.PayloadError):
                kinds.large_diff_payload({"base": "abc", "moves": plan})
        with self.assertRaisesRegex(kinds.PayloadError, "send one"):
            kinds.large_diff_payload({"base": "abc", "moves": good, "whole": ["a.cpp"],
                                      "hunks": {"a.cpp": ["-1,2 +1,2"]}})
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
