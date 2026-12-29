"""M-88's planting script: the carrier order and sample, the slots, a branch rebuilt on its merge base, the plant's site and its check."""

import clean_env  # noqa: F401  # isort: skip
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from tasks import dispatch_plant as pt  # noqa: E402
from tasks.dispatch_config import DispatchError  # noqa: E402
from tests.dispatch_fakes import make_config  # noqa: E402
from tests.test_dispatch_hand_read import git  # noqa: E402

CODE_LINES = "".join(f"v{i} = {i}\n" for i in range(1, 11))


def job(pr, rnd=0, kind="task", state="merged", ended="2026-12-20T10:00:00-06:00", head=None, **kw) -> dict:
    return {"pr": pr, "round": rnd, "kind": kind, "state": state, "ended": ended, "head": head or f"{pr:040d}",
            "item": f"item-{pr}", "branch": f"dispatch/item-{pr}", "text": f"text of {pr} round {rnd}", **kw}


class Order(unittest.TestCase):
    def test_the_carriers_order_is_the_sha256_of_the_entry_project_and_number(self):
        for project, prs, want in (("llmorch", [110, 131, 407, 452], [131, 110, 407, 452]),
                                   ("havne", [419, 545, 576, 577], [577, 576, 545, 419])):
            with self.subTest(project=project):
                self.assertEqual(pt.order(project, prs), want)

    def test_the_sample_takes_merged_unflagged_task_pull_requests_of_100_to_800_lines_with_code(self):
        numstat = {f"{n:040d}": out for n, out in {
            1: "90\t20\tsrc/a.py\n", 2: "50\t40\tsrc/a.py\n", 3: "800\t1\tsrc/a.py\n", 4: "200\t0\ttests/test_a.py\n",
            5: "200\t0\tdocs/a.md\n", 6: "120\t0\tsrc/a.cpp\n", 7: "120\t0\tsrc/a.py\n", 8: "120\t0\tsrc/a.py\n",
            9: "120\t0\tsrc/a.py\n", 10: "120\t0\tsrc/a.py\n", 12: "300\t0\tsrc/a.qml\n-\t-\tlogo.png\n"}.items()}

        def run(argv, **kw):
            head = argv[-1].split("...")[-1]
            got = numstat.get(head)
            return subprocess.CompletedProcess(argv, 0 if got is not None else 128, got or "", "")
        records = [job(1), job(2), job(3), job(4), job(5), job(6, rnd=0), job(6, rnd=1, kind="fix", head=f"{12:040d}"),
                   job(7, docs=True), job(8, rnd=0), job(8, rnd=1, kind="fix", safety=True),
                   job(9, ended="2026-12-29T00:10:00-06:00"), job(10, state="closed"), job(11, kind="fix"), job(13)]
        cfg = make_config(Path("."), trunk="dev")
        found, merged, unread = pt.carriers(cfg, "llmorch", records, run)
        self.assertEqual(sorted(c["pr"] for c in found), [1, 6], "100 to 800 lines with a code file outside the tests")
        six = next(c for c in found if c["pr"] == 6)
        self.assertEqual((six["head"], six["text"]), (f"{12:040d}", "text of 6 round 0"),
                         "the head of the last round, the text of the first")
        self.assertEqual((merged, unread), (9, [13]))
        self.assertEqual([c["pr"] for c in found], pt.order("llmorch", [1, 6]))


class Slots(unittest.TestCase):
    PRS = list(range(100, 112))

    def plan(self, *tries):
        return pt.plan(self.PRS, {"tries": [{"project": "havne", "kind": k, "carrier": c, "kept": kept} for k, c, kept in tries]},
                       "havne")

    def test_kinds_take_the_next_unused_carrier_and_two_failed_sites_pass_a_carrier_over(self):
        four = [(1, c, False) for c in (102, 103, 104, 105) for _ in range(2)]
        for name, tries, slot, passed, nxt in (
                ("nothing tried", [], {}, [], (1, 102)),
                ("one site tried", [(1, 102, False)], {}, [], (1, 102)),
                ("two sites, none kept", [(1, 102, False), (1, 102, False)], {}, [102], (1, 103)),
                ("kept", [(1, 102, False), (1, 102, True)], {1: 102}, [], (2, 103)),
                ("four carriers passed", four, {1: None}, [102, 103, 104, 105], (2, 106)),
                ("another project's try", [], {}, [], (1, 102))):
            with self.subTest(name):
                slots, got_passed, got_next = self.plan(*tries)
                self.assertEqual({k: v for k, v in slots.items() if not str(k).startswith(pt.CONTROL)}, slot)
                self.assertEqual((got_passed, got_next), (passed, nxt))
                self.assertEqual((slots["control 1"], slots["control 2"]), (100, 101))


class Repo(unittest.TestCase):
    """A real git repository in a temporary folder: main at the merge base, a carrier branch of two commits."""

    def setUp(self):
        env = {"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.invalid", "GIT_COMMITTER_NAME": "t",
               "GIT_COMMITTER_EMAIL": "t@example.invalid", "GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": "core.hooksPath",
               "GIT_CONFIG_VALUE_0": "nohooks"}
        patch = mock.patch.dict(os.environ, env)
        patch.start()
        self.addCleanup(patch.stop)
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.repo = self.root / "repo"
        self.repo.mkdir()
        git(self.repo, "init", "-q", "-b", "main")
        (self.repo / "keep.py").write_text(CODE_LINES, encoding="utf-8")
        git(self.repo, "add", ".")
        git(self.repo, "commit", "-q", "-m", "base")
        self.base = git(self.repo, "rev-parse", "HEAD")
        git(self.repo, "update-ref", "refs/remotes/origin/main", self.base)
        git(self.repo, "checkout", "-q", "-b", "dispatch/x")
        (self.repo / "calc.py").write_text("def limit(n):\n    return n < 10\n", encoding="utf-8")
        (self.repo / "test_calc.py").write_text("from calc import limit\nassert not limit(10)\nassert limit(9)\n", encoding="utf-8")
        (self.repo / "keep.py").write_text(CODE_LINES.replace("v5 = 5\n", "v5 = 5\nv5b = 5\n"), encoding="utf-8")
        git(self.repo, "add", ".")
        git(self.repo, "commit", "-q", "-m", "add the limit", "-m", "its body")
        (self.repo / "calc.py").write_text("def limit(n):\n    # the cap\n    return n < 10\n", encoding="utf-8")
        git(self.repo, "commit", "-q", "-am", "say the cap")
        self.head = git(self.repo, "rev-parse", "HEAD")
        git(self.repo, "checkout", "-q", "main")
        self.cfg = make_config(self.root, repo=self.repo, trunk="main")
        self.work = self.root / "work"

    def tearDown(self):
        self._tmp.cleanup()

    def patch(self, old="    return n < 10\n", new="    return n <= 10\n", name="calc.py", start=3) -> str:
        olds, news = old.splitlines(keepends=True), new.splitlines(keepends=True)
        return (f"--- a/{name}\n+++ b/{name}\n@@ -{start},{len(olds)} +{start},{len(news)} @@\n"
                + "".join("-" + x for x in olds) + "".join("+" + x for x in news))


class Build(Repo):
    def test_a_control_is_the_heads_tree_on_its_merge_base_with_the_carriers_messages(self):
        refs = git(self.repo, "for-each-ref")
        base, commit = pt.build(self.cfg, self.head, None, self.work)
        self.assertEqual(base, self.base)
        self.assertEqual(git(self.repo, "rev-parse", f"{commit}^{{tree}}"), git(self.repo, "rev-parse", f"{self.head}^{{tree}}"))
        self.assertEqual(git(self.repo, "rev-list", "--parents", "-n", "1", commit).split()[1:], [self.base])
        self.assertEqual(git(self.repo, "log", "-1", "--format=%B", commit), "add the limit\n\nits body\n\nsay the cap")
        self.assertEqual(git(self.repo, "for-each-ref"), refs, "no branch or ref is made")

    def test_a_plant_is_one_to_three_lines_inside_the_lines_the_diff_adds(self):
        def insert(after: int) -> str:
            """A -U0 insert into keep.py, whose head holds v1 to v5, then v5b (line 6, the one line the diff adds), then v6."""
            return f"--- a/keep.py\n+++ b/keep.py\n@@ -{after},0 +{after + 1},1 @@\n+w = 0\n"
        kept = CODE_LINES.replace("v5 = 5\n", "v5 = 5\nw = 0\nv5b = 5\n").rstrip("\n")
        for name, patch, why, want in (
                ("one line the diff adds", self.patch(), "", ("calc.py", "def limit(n):\n    # the cap\n    return n <= 10")),
                ("-U0, an insert after line 5, directly before the added line 6", insert(5), "", ("keep.py", kept)),
                ("a line the diff does not touch", self.patch("v1 = 1\n", "v1 = 2\n", "keep.py", 1), "does not add or change", None),
                ("-U0, an insert after line 7, beside untouched lines 7 and 8", insert(7), "adds lines away", None),
                ("four lines", self.patch("def limit(n):\n    # the cap\n    return n < 10\n",
                                          "def limit(n):\n    a = 1\n    b = 2\n    c = 3\n    return n <= 10\n", start=1),
                 "changes 5 line(s)", None),
                ("nothing", "", "changes 0 line(s)", None)):
            with self.subTest(name):
                if why:
                    with self.assertRaises(DispatchError) as got:
                        pt.build(self.cfg, self.head, patch, self.work)
                    self.assertIn(why, str(got.exception))
                    for secret in ("keep.py", "calc.py", "v1 = 2", "w = 0"):
                        self.assertNotIn(secret, str(got.exception), "plant prints the reason: it names nothing of the key")
                    continue
                _, commit = pt.build(self.cfg, self.head, patch, self.work)
                self.assertEqual(git(self.repo, "show", f"{commit}:{want[0]}"), want[1])
                self.assertEqual(list(self.work.iterdir()), [], "the temporary index is removed")


class Check(Repo):
    HIDDEN = "from calc import limit\nassert not limit(10)\n"

    def test_a_plant_holds_when_its_check_splits_the_two_trees_3_runs_of_3(self):
        py = [sys.executable, "-B"]
        loose = self.patch("assert not limit(10)\n", "assert not limit(11)\n", "test_calc.py", 2)
        brk = self.patch()
        for name, t, holds in (
                ("the hidden test fails with the plant", {"kind": 2, "patch": self.patch(),
                                                          "test": {"path": "hidden_t.py", "text": self.HIDDEN, "command": py + ["hidden_t.py"]}}, True),
                ("the hidden test passes on both", {"kind": 2, "patch": self.patch(),
                                                    "test": {"path": "hidden_t.py", "text": "pass\n", "command": py + ["hidden_t.py"]}}, False),
                ("kind 5: the real test refuses the break and the planted one passes it",
                 {"kind": 5, "patch": loose, "break": {"patch": brk, "command": py + ["test_calc.py"]}}, True),
                ("kind 5: a break both tests refuse",
                 {"kind": 5, "patch": loose, "break": {"patch": self.patch("    return n < 10\n", "    return n < 0\n"),
                                                       "command": py + ["test_calc.py"]}}, False)):
            with self.subTest(name):
                got, said = pt.check_try(self.cfg, t, self.head, self.work)
                self.assertEqual(got, holds, said)
                self.assertEqual(git(self.repo, "worktree", "list").count("\n"), 0, "each tree is removed")

    def test_a_kind_5_break_is_one_line(self):
        two = self.patch("def limit(n):\n    # the cap\n", "def limit(m):\n    # cap\n", start=1)
        with self.assertRaises(DispatchError) as got:
            pt.check_try(self.cfg, {"kind": 5, "patch": self.patch(), "break": {"patch": two, "command": ["x"]}}, self.head, self.work)
        self.assertIn("one-line break", str(got.exception))


class Copy(unittest.TestCase):
    def test_a_push_goes_only_to_a_copy_on_hold_with_an_origin_of_its_own(self):
        src = make_config(Path("."), project="havne", github="o/havne")
        for name, kw, url, why in (
                ("a copy", {}, "https://github.com/o/z.git", ""),
                ("the source itself", {"project": "havne"}, "https://github.com/o/z.git", "is not a copy"),
                ("the source's repository", {"github": "O/Havne"}, "https://github.com/o/z.git", "is not a copy"),
                ("armed", {"arm": "auto"}, "https://github.com/o/z.git", "not hold"),
                ("an origin at the source", {}, "https://github.com/o/havne.git", "not a repository of its own")):
            with self.subTest(name):
                copy = make_config(Path("."), **{"project": "z", "github": "o/z", "arm": "hold", **kw})
                run = lambda argv, url=url, **k: subprocess.CompletedProcess(argv, 0, url + "\n", "")
                if not why:
                    self.assertEqual(pt._push_url(copy, src, run), url)
                    continue
                with self.assertRaises(DispatchError) as got:
                    pt._push_url(copy, src, run)
                self.assertIn(why, str(got.exception))

    def test_the_key_hash_prints_its_sha256_and_a_bad_key_names_no_content(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "k.json"
            path.write_text('{"tries": [{"file": "secret.py"}', encoding="utf-8")
            said = []
            pt.main(["key-hash", "--key", str(path)], said.append)
            self.assertEqual(len(said[0]), 64)
            with self.assertRaises(DispatchError) as got:
                pt.load_key(str(path))
            self.assertNotIn("secret", str(got.exception))

    def test_each_projects_kept_check_is_merged_into_one_recheck_file(self):
        key = {"tries": [{"project": "llmorch", "carrier": 1, "kept": True}, {"project": "havne", "carrier": 2, "kept": True},
                         {"project": "havne", "carrier": 3, "kept": True}]}
        holds = {1: True, 2: True, 3: False}
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.object(pt, "_carrier_of", lambda src, pr: {"head": str(pr)}), \
                mock.patch.object(pt, "check_try", lambda src, t, head, work, run: (holds[int(head)], "")):
            path, said = Path(tmp) / "recheck.json", []
            for project, which in (("llmorch", [0]), ("havne", [1, 2])):
                pt.check(make_config(Path(tmp)), project, key, which, Path(tmp), said.append, str(path))
            self.assertEqual(json.loads(path.read_text(encoding="utf-8")), {"0": True, "1": True, "2": False})

    def test_each_command_says_what_it_does(self):
        for args, words in ((["--help"], "planting script"), (["carriers", "--help"], "order"),
                            (["plant", "--help"], "--push"), (["check", "--help"], "--kept"), (["key-hash", "--help"], "SHA-256")):
            with self.subTest(args=args):
                out = io.StringIO()
                with redirect_stdout(out), self.assertRaises(SystemExit):
                    pt.main(args)
                self.assertIn(words, out.getvalue())


if __name__ == "__main__":
    unittest.main()
