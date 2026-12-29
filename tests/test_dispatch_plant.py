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
from datetime import datetime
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


def job(pr, rnd=0, kind="task", state="merged", ended="2026-12-20T10:00:00-06:00", head=None,
        started="2026-12-20T09:00:00-06:00", **kw) -> dict:
    return {"pr": pr, "round": rnd, "kind": kind, "state": state, "started": started, "ended": ended,
            "head": head or f"{pr:040d}", "item": f"item-{pr}", "branch": f"dispatch/item-{pr}", "text": f"text of {pr} round {rnd}",
            **kw}


def listed(root: Path, project: str, prs, head=None) -> Path:
    """A carrier list file in `root` holding the project's carriers in the given order."""
    path = root / "carriers.json"
    got = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {"projects": {}}
    got["projects"][project] = {"list": [{"pr": n, "head": head or f"{n:040d}", "item": f"item-{n}", "branch": f"dispatch/item-{n}"}
                                         for n in prs]}
    path.write_text(json.dumps(got), encoding="utf-8")
    return path


def sources_at(root: Path, **github) -> mock._patch:
    """The projects file the push guard reads each source's repository from: havne at o/havne and llmorch at o/llmorch,
    or as given (None leaves the entry out)."""
    repos = {"havne": "o/havne", "llmorch": "o/llmorch", **github}
    path = root / "projects.json"
    path.write_text(json.dumps({"projects": {n: {"root": ".", "github": g} for n, g in repos.items() if g is not None}}),
                    encoding="utf-8")
    return mock.patch.dict(os.environ, {"LLMORCH_PROJECTS_FILE": str(path)})


def numstat_git(numstat: dict, log: str = ""):
    """git as the count calls it: `diff --numstat` of a head from the table (unknown heads fail) and the trunk's log."""
    def run(argv, **kw):
        if argv[3] == "log":
            return subprocess.CompletedProcess(argv, 0, log.encode(), b"")
        got = numstat.get(argv[-1].split("...")[-1])
        return subprocess.CompletedProcess(argv, 0 if got is not None else 128, (got or "").encode(), b"")
    return run


class Sample(unittest.TestCase):
    def test_the_committed_list_is_the_registered_count_in_the_entrys_order(self):
        for project, first in (("llmorch", [131, 110, 407, 452]), ("havne", [577, 576, 545, 419])):
            with self.subTest(project=project):
                entry = pt._frozen_entry(project)
                prs = [c["pr"] for c in entry["list"]]
                self.assertEqual((len(prs), entry["merged"]), pt.REGISTERED[project])
                self.assertEqual(prs[:4], first)
                self.assertEqual(prs, pt.order(project, prs), "the SHA-256 order of M-88:<project>:<number>")

    def test_the_count_takes_task_rounds_merged_unflagged_in_the_window_at_100_to_800_lines_with_code(self):
        numstat = {f"{n:040d}": out for n, out in {
            1: "90\t20\tsrc/a.py\n", 2: "50\t40\tsrc/a.py\n", 3: "800\t1\tsrc/a.py\n", 4: "200\t0\ttests/test_a.py\n",
            5: "200\t0\tdocs/a.md\n", 6: "120\t0\tsrc/a.cpp\n", 7: "120\t0\tsrc/a.py\n", 9: "120\t0\tsrc/a.py\n",
            10: "120\t0\tsrc/a.py\n", 12: "300\t0\tsrc/a.qml\n-\t-\tlogo.png\n", 14: "120\t0\tsrc/a.py\n",
            15: "120\t0\tsrc/a.py\n", 17: "200\t0\tsrc/Test_a.py\n"}.items()}
        records = [job(1), job(2), job(3), job(4), job(5), job(6, rnd=0),
                   job(6, rnd=1, kind="fix", head=f"{12:040d}", ended="2026-12-20T11:00:00-06:00"),
                   job(7, docs=True), job(9, ended="2026-12-29T00:10:00-06:00"), job(10, state="closed"), job(11, kind="fix"),
                   job(13), job(14, rnd=0), job(14, rnd=1, kind="fix", head=f"{15:040d}", ended="2026-12-20T12:00:00-06:00"),
                   job(14, rnd=2, kind="fix", head=f"{16:040d}", ended="2026-12-20T11:00:00-06:00"), job(17)]
        found, merged, unread = pt.count(make_config(Path("."), trunk="dev"), "llmorch", records, numstat_git(numstat))
        self.assertEqual(sorted(c["pr"] for c in found), [1, 6, 14],
                         "100 to 800 lines with a code file outside the tests (`Test` too)")
        self.assertEqual({c["pr"]: c["head"] for c in found if c["pr"] in (6, 14)}, {6: f"{12:040d}", 14: f"{15:040d}"},
                         "the head of the round that ended last, not of the highest round")
        self.assertEqual((merged, unread), (9, [13]), "the unflagged task rounds merged in the window")
        self.assertEqual([c["pr"] for c in found], pt.order("llmorch", [1, 6, 14]))

    def test_the_records_are_read_as_they_stood_with_each_merge_time_from_the_trunk(self):
        log = ("2026-12-20T10:20:00-06:00\tfix: one (#1)\n2026-12-20T17:00:00Z\tfeat: two (#2)\n"
               "2026-12-20T09:00:00-06:00\tMerge branch 'x'\n")
        merged = pt.merge_times(make_config(Path("."), trunk="dev"), numstat_git({}, log))
        self.assertEqual(merged, {1: datetime.fromisoformat("2026-12-20T10:20:00-06:00"),
                                  2: datetime.fromisoformat("2026-12-20T11:00:00-06:00")})
        got = pt.as_of([job(1), job(2), job(3, started="2026-12-20T10:40:00-06:00"), job(4, ended="2026-12-20T10:45:00-06:00")],
                       merged, datetime.fromisoformat("2026-12-20T10:30:00-06:00"))
        self.assertEqual([(r["pr"], r.get("state"), r["ended"]) for r in got],
                         [(1, "merged", job(1)["ended"]), (2, None, job(2)["ended"]), (4, None, None)],
                         "merged later, not yet merged; started later, left out; ended later, still running")

    def test_the_list_is_written_once_at_the_registered_count_and_plan_plant_and_check_refuse_without_it(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg = make_config(root, trunk="dev")
            (cfg.state_dir / "jobs").mkdir(parents=True)
            late = job(3, started="2026-12-20T13:00:00-06:00", ended="2026-12-20T14:00:00-06:00")
            for n, rec in enumerate((job(1), job(2), late)):
                (cfg.state_dir / "jobs" / f"{n}.json").write_text(json.dumps(rec), encoding="utf-8")
            log = "".join(f"2026-12-20T{t}:00-06:00\tx (#{n})\n" for n, t in ((3, "14:10"), (2, "10:12"), (1, "10:11")))
            run = numstat_git({f"{n:040d}": "120\t0\tsrc/a.py\n" for n in (1, 2, 3)}, log)
            path, said, cut = root / "list.json", [], datetime.fromisoformat("2026-12-20T12:00:00-06:00")
            with self.assertRaises(DispatchError) as wrong:
                pt.freeze(cfg, "llmorch", cut, said.append, path, (3, 3), run)
            self.assertIn("not the registered 3 of 3", str(wrong.exception))
            self.assertFalse(path.exists(), "nothing is written")
            copy = make_config(root, project="z", github="o/z", arm="hold")
            for name, call in (("plan", lambda: pt.plan({}, "llmorch", path)),
                               ("plant", lambda: pt.plant(cfg, copy, "llmorch", {}, None, 1, root, False, said.append, run, path)),
                               ("check", lambda: pt.check(cfg, "llmorch", {"tries": []}, [], root, said.append, path=path))):
                with self.subTest(name), self.assertRaises(DispatchError) as none:
                    call()
                self.assertIn("no carrier list", str(none.exception))
            self.assertEqual(pt.freeze(cfg, "llmorch", cut, said.append, path, (2, 2), run), 0)
            self.assertEqual([c["pr"] for c in pt.frozen("llmorch", path)], pt.order("llmorch", [1, 2]))
            with self.assertRaises(DispatchError) as twice:
                pt.freeze(cfg, "llmorch", datetime.fromisoformat("2026-12-21T12:00:00-06:00"), said.append, path, (3, 3), run)
            self.assertIn("written once", str(twice.exception))


class Slots(unittest.TestCase):
    PRS = list(range(100, 112))

    def plan(self, *tries):
        with tempfile.TemporaryDirectory() as tmp:
            return pt.plan({"tries": [{"project": "havne", "kind": k, "carrier": c, "kept": kept} for k, c, kept in tries]},
                           "havne", listed(Path(tmp), "havne", self.PRS))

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


class Diff(unittest.TestCase):
    def test_a_hunks_lines_are_counted_by_its_header_so_a_removed_line_starting_two_dashes_is_one(self):
        patch = ("--- a/q.sql\n+++ b/q.sql\n@@ -4,2 +4,2 @@\n--- the cap\n-limit 10\n+-- the cap\n+limit 11\n"
                 "--- a/r.py\n+++ b/r.py\n@@ -1 +1 @@\n-x = 1\n+x = 2\n\\ No newline at end of file\n")
        self.assertEqual(pt._diff_lines(patch), [("q.sql", [4, 5], [5, 5], 2), ("r.py", [1], [1], 1)],
                         "every added line is placed, after a removal too")
        self.assertEqual(pt.changed(patch), 3)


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
                ("a hunk with context changing the added line 6 and adding a line after untouched line 8",
                 "--- a/keep.py\n+++ b/keep.py\n@@ -6,3 +6,4 @@\n-v5b = 5\n+v5b = 6\n v6 = 6\n v7 = 7\n+w = 0\n",
                 "adds lines away", None),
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


class Push(Repo):
    def test_a_plants_two_refs_go_together_or_not_at_all_and_a_refusal_says_the_branchs_tip_on_the_copy(self):
        bare, clone = self.root / "o" / "z.git", self.root / "copy"
        bare.mkdir(parents=True)
        clone.mkdir()
        git(bare, "init", "-q", "--bare")
        git(clone, "init", "-q")
        git(clone, "remote", "add", "origin", bare.as_posix())
        other = git(self.repo, "commit-tree", f"{self.base}^{{tree}}", "-m", "another try")
        git(self.repo, "push", "-q", bare.as_posix(), f"{other}:refs/heads/dispatch/item-7")
        copy, said = make_config(self.root, project="z", github="o/z", arm="hold", repo=clone), []
        carriers = listed(self.root, "llmorch", [7, 8], self.head)
        with sources_at(self.root), mock.patch.object(pt.stop_writes, "check"):
            with self.assertRaises(DispatchError) as got:
                pt.plant(self.cfg, copy, "llmorch", {}, None, 7, self.work, True, said.append, path=carriers)
            self.assertIn(f"dispatch/item-7 on the copy is at {other[:12]}", str(got.exception))
            self.assertEqual(git(bare, "for-each-ref", "--format=%(refname)"), "refs/heads/dispatch/item-7",
                             "the base branch is not pushed when the branch is refused")
            git(bare, "update-ref", "-d", "refs/heads/dispatch/item-7")
            self.assertEqual(pt.plant(self.cfg, copy, "llmorch", {}, None, 7, self.work, True, said.append, path=carriers), 0)
        self.assertEqual(git(bare, "rev-parse", "dispatch/batch-item-7"), self.base)
        self.assertEqual(git(bare, "rev-parse", "dispatch/item-7^"), self.base)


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

    def test_a_relative_work_folder_is_the_current_folders_for_git_and_python_alike(self):
        key = self.root / "key.json"
        key.write_text(json.dumps({"tries": [{"project": "llmorch", "kind": 2, "carrier": 7, "patch": self.patch(), "test": {
            "path": "hidden_t.py", "text": self.HIDDEN, "command": [sys.executable, "-B", "hidden_t.py"]}}]}), encoding="utf-8")
        here, said, old = self.root / "here", [], os.getcwd()
        here.mkdir()
        os.chdir(here)
        try:
            with mock.patch.object(pt, "CARRIERS_FILE", listed(self.root, "llmorch", [7], self.head)), \
                    mock.patch("tasks.dispatch_config.load", return_value=self.cfg):
                code = pt.main(["check", "--project", "llmorch", "--key", str(key), "--work", "work", "--try", "0"], said.append)
        finally:
            os.chdir(old)
        self.assertEqual((code, said[-1][:15]), (0, "try 0: holds (p"), said)
        self.assertFalse((self.repo / "work").exists(), "nothing is left in the source clone")

    def test_a_kind_5_break_is_one_line(self):
        two = self.patch("def limit(n):\n    # the cap\n", "def limit(m):\n    # cap\n", start=1)
        with self.assertRaises(DispatchError) as got:
            pt.check_try(self.cfg, {"kind": 5, "patch": self.patch(), "break": {"patch": two, "command": ["x"]}}, self.head, self.work)
        self.assertIn("one-line break", str(got.exception))


class Copy(unittest.TestCase):
    def test_a_push_goes_only_to_a_copy_on_hold_whose_origin_is_its_own_repository(self):
        src = make_config(Path("."), project="havne", github="o/havne")
        for name, kw, url, sources, why in (
                ("a copy", {}, "https://github.com/o/z.git", {}, ""),
                ("a copy over ssh, no .git", {}, "git@github.com:o/z", {}, ""),
                ("a copy whose name starts with the source's", {"github": "o/havne-copy"}, "ssh://git@github.com/O/havne-copy.git/",
                 {}, ""),
                ("the source itself", {"project": "havne"}, "https://github.com/o/z.git", {}, "is not a copy"),
                ("the source's repository", {"github": "O/Havne"}, "https://github.com/o/z.git", {}, "is not a copy"),
                ("the other source's repository", {"github": "o/llmorch"}, "https://github.com/o/llmorch", {}, "is not a copy"),
                ("armed", {"arm": "auto"}, "https://github.com/o/z.git", {}, "not hold"),
                ("an origin at the source", {}, "git@github.com:o/havne.git", {}, "not a repository of its own"),
                ("an origin at the other source", {}, "https://github.com/O/LLMOrch.git", {}, "not a repository of its own"),
                ("an origin at another repository", {}, "https://github.com/o/y", {}, "is o/y, not its own repository o/z"),
                ("no origin", {}, "", {}, "not a repository of its own"),
                ("a source with no entry", {}, "https://github.com/o/z.git", {"llmorch": None}, "llmorch's project entry cannot be read"),
                ("a source naming no repository", {}, "https://github.com/o/z.git", {"llmorch": ""}, "names no github repository")):
            with self.subTest(name), tempfile.TemporaryDirectory() as tmp, sources_at(Path(tmp), **sources):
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
                mock.patch.object(pt, "check_try", lambda src, t, head, work, run: (holds[int(head[-1])], "")):
            path, said = Path(tmp) / "recheck.json", []
            listed(Path(tmp), "llmorch", [1])
            carriers = listed(Path(tmp), "havne", [2, 3])
            for project, which in (("llmorch", [0]), ("havne", [1, 2])):
                pt.check(make_config(Path(tmp)), project, key, which, Path(tmp), said.append, str(path), path=carriers)
            self.assertEqual(json.loads(path.read_text(encoding="utf-8")), {"0": True, "1": True, "2": False})

    def test_the_recheck_is_written_after_each_try_and_a_try_not_checked_or_no_kept_try_ends_1(self):
        key = {"tries": [{"project": "havne", "carrier": c, "kept": True} for c in (2, 3, 4)]
               + [{"project": "llmorch", "carrier": 1, "kept": False}, {"project": "havne", "kept": True},
                  {"project": "havne", "carrier": "two", "kept": True}]}
        wrong = DispatchError("the plant does not apply to abc1234")
        no_carrier = "the check could not be made (its carrier is missing or not a number); left out of the file"
        for name, project, outcomes, before, want, code, line in (
                ("a kept try with no carrier or one that is no number", "havne", {2: True, 3: True, 4: True}, {},
                 {"0": True, "1": True, "2": True}, 1, f"try 4: {no_carrier}\ntry 5: {no_carrier}"),
                ("a try not checked", "havne", {2: True, 3: wrong, 4: True}, {"1": True, "9": False},
                 {"0": True, "2": True, "9": False}, 1, "try 1: the check could not be made (the plant does not apply"),
                ("a try not checked by an OS error", "havne", {2: True, 3: OSError("x/hidden_t.py"), 4: True}, {},
                 {"0": True, "2": True}, 1, "try 1: the check could not be made (OSError)"),
                ("a stop at a later try", "havne", {2: True, 3: KeyboardInterrupt(), 4: True}, {}, {"0": True},
                 KeyboardInterrupt, None),
                ("no kept try of the project", "llmorch", {}, None, None, 1, "error: the key holds no kept try of llmorch")):
            with self.subTest(name), tempfile.TemporaryDirectory() as tmp:
                root, said = Path(tmp), []

                def check_try(src, t, head, work, run, outcomes=outcomes):
                    got = outcomes[int(head)]
                    if isinstance(got, BaseException):
                        raise got
                    return got, "passes"
                listed(root, "llmorch", [1])
                carriers, recheck, keyfile = listed(root, "havne", [2, 3, 4]), root / "recheck.json", root / "key.json"
                keyfile.write_text(json.dumps(key), encoding="utf-8")
                if before is not None:
                    recheck.write_text(json.dumps(before), encoding="utf-8")
                args = ["check", "--project", project, "--key", str(keyfile), "--work", str(root), "--kept", "--write", str(recheck)]
                with mock.patch.object(pt, "CARRIERS_FILE", carriers), mock.patch.object(pt, "check_try", check_try), \
                        mock.patch("tasks.dispatch_config.load", return_value=make_config(root)):
                    if isinstance(code, type):
                        with self.assertRaises(code):
                            pt.main(args, said.append)
                    else:
                        self.assertEqual(pt.main(args, said.append), code, said)
                self.assertEqual(json.loads(recheck.read_text(encoding="utf-8")) if recheck.exists() else None, want)
                if line:
                    self.assertIn(line, "\n".join(said))
                self.assertEqual(sorted(p.name for p in root.glob("*.tmp")), [], "no temporary file is left")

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
