"""The synced WSL and Linux-host copies of worktrees: removed with their worktree, orphans listed, a copy whose worktree exists kept, an unreadable listing removing nothing."""

import clean_env  # noqa: F401  # isort: skip
import contextlib
import io
import json
import os
import re
import subprocess
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from agent_tools import __main__ as cli  # noqa: E402
from agent_tools import lane_config, prune, tidy, tidy_copies, tidy_schedule  # noqa: E402
from test_agent_prune import NOW, git, pull  # noqa: E402
from test_agent_tidy import LATER, TidyCase  # noqa: E402

NONE = tidy_schedule.Holds([], [], [])
SECTION = {"dir": "$HOME/src", "wsl": ["wsl-fake", "-e", "bash", "-lc"], "host_env": "COPIES_HOST"}


class CopyCase(TidyCase):
    """A project whose copy folders on WSL and the host are two sets of names the fake run lists and removes."""

    def setUp(self):
        super().setUp()
        self.write_lanes(tidy={"out_dirs": [str(self.out)], "keep": ["keep-*"]}, copies=SECTION)
        self.fs = {"WSL": {"proj", "feat-merged", "feat-open", "old-1", "old-2", "keep-me"},
                   "host": {"proj", "feat-merged", "old-1", "keep-me"}}
        self.broken: dict[str, int] = {}
        self.cut: set[str] = set()
        self.worktree_list_fails = False
        self.scripts: list[tuple[str, str]] = []
        patch = mock.patch.dict(os.environ, {"COPIES_HOST": "u@h"})
        patch.start()
        self.addCleanup(patch.stop)

    def fake(self, args, **kwargs):
        if args[0] == "wsl-fake":
            return self.target("WSL", args[-1])
        if args[0] == "ssh":
            self.assertIn("BatchMode=yes", args)
            return self.target("host", args[-1])
        if self.worktree_list_fails and args[:2] == ["git", "--no-optional-locks"] and "worktree" in args:
            return SimpleNamespace(returncode=1, stdout=b"", stderr=b"fatal")
        return self.gh(args, **kwargs)

    def target(self, name: str, script: str):
        self.scripts.append((name, script))
        if self.broken.get(name):
            return SimpleNamespace(returncode=self.broken[name], stdout=b"", stderr=b"boom")
        if "rm -rf" in script:
            folder = re.search(r'd="\$HOME/src/([^"]+)"', script)[1]
            if folder in self.fs[name]:
                self.fs[name].discard(folder)
                return SimpleNamespace(returncode=0, stdout=b"removed\n", stderr=b"")
            return SimpleNamespace(returncode=0, stdout=b"absent\n", stderr=b"")
        text = "".join(f"{n}\n" for n in sorted(self.fs[name])) + ("" if name in self.cut else "::end\n")
        return SimpleNamespace(returncode=0, stdout=text.encode(), stderr=b"")

    def prune_plan(self, **kwargs):
        return prune.plan(self.proj, run=self.fake, now=NOW, scan_copies=True, **kwargs)

    def setup_trees(self):
        merged_dir, head = self.branch("feat/merged")
        self.branch("feat/open")
        self.pulls = [pull(1, "feat/merged", "MERGED", head), pull(2, "feat/open", "OPEN", "1" * 40)]
        return merged_dir


class RemovalTests(CopyCase):
    def test_the_dry_run_names_the_copies_that_go_and_lists_the_orphans_and_changes_nothing(self):
        self.setup_trees()
        before = {k: set(v) for k, v in self.fs.items()}
        text = "\n".join(prune.describe(self.prune_plan()))
        self.assertIn("remove worktree feat/merged", text)
        self.assertIn("its copy $HOME/src/feat-merged on WSL and the host goes with it", text)
        self.assertIn("keep 2 orphan copies on WSL (no worktree names them; --orphans removes them): old-1, old-2", text)
        self.assertIn("keep 1 orphan copies on host (no worktree names them; --orphans removes them): old-1", text)
        self.assertEqual(self.fs, before)
        self.assertFalse([s for _, s in self.scripts if "rm -rf" in s])

    def test_apply_removes_the_removed_worktrees_copy_on_both_and_no_other_copy(self):
        folder = self.setup_trees()
        done, failed = prune.apply(self.prune_plan(), self.fake)
        self.assertEqual(failed, 0)
        self.assertFalse(folder.exists())
        self.assertEqual(self.fs["WSL"], {"proj", "feat-open", "old-1", "old-2", "keep-me"})
        self.assertEqual(self.fs["host"], {"proj", "old-1", "keep-me"})
        self.assertIn("removed copy $HOME/src/feat-merged on WSL", done)
        self.assertIn("removed copy $HOME/src/feat-merged on host", done)

    def test_a_copy_whose_worktree_exists_is_never_removed_even_when_asked(self):
        self.setup_trees()
        done, failed = tidy_copies.remove(tidy_copies.of(self.proj), self.root, ["feat-open", "proj"], self.fake)
        self.assertEqual((failed, done), (0, ["kept copy feat-open: its worktree exists",
                                              "kept copy proj: its worktree exists"]))
        self.assertEqual(len(self.fs["WSL"]), 6)
        self.assertFalse([s for _, s in self.scripts if "rm -rf" in s])

    def test_a_worktree_table_that_cannot_be_read_removes_no_copy(self):
        self.setup_trees()
        answer = self.prune_plan()
        self.worktree_list_fails = True
        got, failed = tidy_copies.remove(answer.copies, self.root, ["feat-merged"], self.fake)
        self.assertEqual(failed, 1)
        self.assertIn("git worktree list failed: no copy is removed", got[0])
        self.assertEqual(len(self.fs["WSL"]), 6)

    def test_a_worktree_added_after_the_plan_keeps_its_copy_at_apply(self):
        self.setup_trees()
        answer = self.prune_plan(purge_copies=True)
        git(self.root, "worktree", "add", "-q", "-b", "feat/old", str(self.dir / "old-1"), "main")
        done, failed = prune.apply(answer, self.fake)
        self.assertEqual(failed, 0)
        self.assertIn("kept copy old-1: its worktree exists", done)
        self.assertIn("old-1", self.fs["WSL"] & self.fs["host"])
        self.assertNotIn("old-2", self.fs["WSL"])

    def test_a_name_that_is_no_plain_folder_name_is_never_sent_to_a_shell(self):
        got, failed = tidy_copies.remove(tidy_copies.of(self.proj), self.root, ["a b", "..", "x;rm", ""], self.fake)
        self.assertEqual(failed, 0)
        self.assertEqual(len(got), 4)
        self.assertTrue(all("not a plain folder name" in g for g in got))
        self.assertEqual(self.scripts, [])

    def test_the_host_unset_or_off_leaves_its_copy_without_a_failure_but_a_failed_rm_is_one(self):
        self.setup_trees()
        answer = self.prune_plan()
        with mock.patch.dict(os.environ, {"COPIES_HOST": ""}):
            done, failed = tidy_copies.remove(answer.copies, self.root, ["old-1"], self.fake)
        self.assertEqual(failed, 0)
        self.assertIn("left copy old-1 on host: COPIES_HOST is not set", done)
        self.assertNotIn("old-1", self.fs["WSL"])
        self.broken["host"] = 255
        done, failed = tidy_copies.remove(answer.copies, self.root, ["old-2"], self.fake)
        self.assertEqual(failed, 0)
        self.assertTrue(any(d.startswith("left copy old-2 on host: host exited 255") for d in done))
        self.broken["host"] = 5
        self.assertEqual(tidy_copies.remove(answer.copies, self.root, ["keep-me"], self.fake, (tidy_copies.HOST,))[1], 1)
        self.assertIn("keep-me", self.fs["host"])

    def test_the_worktrees_removed_by_the_scheduled_pass_take_their_copies_too(self):
        folder = self.setup_trees()
        lines, _ = tidy_schedule.run_pass(self.proj, False, False, self.fake, LATER, self.client, NONE, self.pulls)
        self.assertIn("its copy $HOME/src/feat-merged on WSL and the host goes with it", "\n".join(lines))
        self.assertEqual(self.fs["WSL"] & {"feat-merged"}, {"feat-merged"})
        lines, failed = tidy_schedule.run_pass(self.proj, True, False, self.fake, LATER, self.client, NONE, self.pulls)
        self.assertEqual(failed, 0, lines)
        self.assertFalse(folder.exists())
        self.assertNotIn("feat-merged", self.fs["WSL"] | self.fs["host"])
        self.assertIn("feat-open", self.fs["WSL"])


class OrphanTests(CopyCase):
    def test_orphans_go_only_with_the_flag_and_a_kept_name_a_worktree_and_the_main_checkout_stay(self):
        self.setup_trees()
        listed = prune.apply(self.prune_plan(), self.fake)
        self.assertEqual(listed[1], 0)
        self.assertEqual(self.fs["WSL"], {"proj", "feat-open", "old-1", "old-2", "keep-me"})
        done, failed = prune.apply(self.prune_plan(purge_copies=True), self.fake)
        self.assertEqual(failed, 0)
        self.assertEqual(self.fs["WSL"], {"proj", "feat-open", "keep-me"})
        self.assertEqual(self.fs["host"], {"proj", "keep-me"})
        self.assertIn("removed copy $HOME/src/old-1 on host", done)

    def test_the_orphans_line_says_remove_with_the_flag_and_keep_without(self):
        self.setup_trees()
        text = "\n".join(prune.describe(self.prune_plan(purge_copies=True)))
        self.assertIn("remove 2 orphan copies on WSL (no worktree names them): old-1, old-2", text)
        self.assertNotIn("keep-me", text)

    def test_a_listing_that_fails_ends_early_or_is_missing_lists_nothing_there_and_removes_nothing(self):
        self.setup_trees()
        start = {k: set(v) for k, v in self.fs.items()}
        for how in ("fails", "ends early", "no folder"):
            with self.subTest(how):
                self.broken, self.cut = {}, set()
                self.fs = {k: set(v) for k, v in start.items()}
                if how == "fails":
                    self.broken["WSL"] = 1
                elif how == "ends early":
                    self.cut.add("WSL")
                else:
                    self.broken["WSL"] = 3
                answer = self.prune_plan(purge_copies=True)
                text = "\n".join(prune.describe(answer))
                self.assertIn("copies on WSL: not listed", text)
                self.assertIn("none removed there", text)
                self.assertEqual({o.target for o in answer.orphans}, {"host"})
                before = set(self.fs["WSL"])
                prune.apply(answer, self.fake)
                self.assertEqual(self.fs["WSL"] - {"feat-merged"}, before - {"feat-merged"})
                self.assertEqual(self.fs["WSL"] & {"old-1", "old-2"}, {"old-1", "old-2"})

    def test_no_copies_section_changes_nothing(self):
        self.write_lanes_without_copies()
        self.setup_trees()
        answer = self.prune_plan()
        self.assertEqual((answer.copies, answer.orphans, answer.copy_notes), (None, [], []))
        self.assertNotIn("copy", "\n".join(prune.describe(answer)))
        self.assertEqual(self.scripts, [])

    def write_lanes_without_copies(self):
        path = self.profile / "lanes.json"
        data = json.loads(path.read_text(encoding="utf-8"))
        data.pop("copies", None)
        path.write_text(json.dumps(data), encoding="utf-8")


class ConfigTests(CopyCase):
    def test_a_bad_copies_section_is_refused_naming_the_key(self):
        for label, section, says in (("no wsl", {"dir": "$HOME/src"}, "takes dir and wsl"),
                                     ("a dir outside home", {**SECTION, "dir": "/src"}, "copies.dir is $HOME/<folder>"),
                                     ("a dir that climbs", {**SECTION, "dir": "$HOME/../x"}, "copies.dir is $HOME/<folder>"),
                                     ("a shell in the dir", {**SECTION, "dir": "$HOME/src;x"}, "copies.dir is $HOME/<folder>"),
                                     ("a host written in the file", {**SECTION, "host_env": "u@h"}, "never written in the file")):
            with self.subTest(label):
                self.write_lanes(copies=section)
                with self.assertRaises(lane_config.LaneConfigError) as got:
                    lane_config.copies(self.proj)
                self.assertIn(says, str(got.exception))

    def test_the_havne_profile_names_the_copy_folder_and_the_host_variable(self):
        proj = SimpleNamespace(profile=REPO_ROOT / "profiles" / "havne")
        section = lane_config.copies(proj)
        self.assertEqual((section["dir"], section["host_env"]), ("$HOME/src", "HAVNE_LINUX_HOST"))
        self.assertEqual(tidy_copies.of(proj).path("x"), "$HOME/src/x")


class TidyTests(CopyCase):
    def test_tidy_lists_the_orphans_and_apply_takes_an_idle_worktrees_copy_and_orphans_only_with_the_flag(self):
        self.setup_trees()
        answer = tidy.plan(self.proj, run=self.fake, now=LATER, client_dir=self.client, pulls=self.pulls)
        text = "\n".join(tidy.describe(answer))
        self.assertIn("its copy $HOME/src/feat-merged on WSL and the host goes with it", text)
        self.assertIn("keep 2 orphan copies on WSL", text)
        with mock.patch("agent_tools.tidy.live_session", return_value=None):
            done, failed = tidy.apply(answer, self.fake, LATER, self.client)
        self.assertEqual(failed, 0, done)
        self.assertEqual(self.fs["WSL"], {"proj", "feat-open", "old-1", "old-2", "keep-me"})
        answer = tidy.plan(self.proj, run=self.fake, now=LATER, client_dir=self.client, pulls=self.pulls, purge=True)
        with mock.patch("agent_tools.tidy.live_session", return_value=None):
            done, failed = tidy.apply(answer, self.fake, LATER, self.client)
        self.assertEqual(failed, 0, done)
        self.assertEqual(self.fs["WSL"], {"proj", "feat-open", "keep-me"})


class CommandTests(CopyCase):
    def setUp(self):
        super().setUp()
        (self.dir / "projects.json").write_text(json.dumps({"projects": {"havne": {
            "root": str(self.root), "github": "o/p", "profile": str(self.profile)}}}), encoding="utf-8")
        self.write_lanes(tidy={"out_dirs": [str(self.out)], "keep": ["keep-*"]}, copies=SECTION, prune={"active_hours": 1e-9})
        for patch in (mock.patch.dict(os.environ, {"LLMORCH_PROJECTS_FILE": str(self.dir / "projects.json")}),
                      mock.patch.object(subprocess, "run", self.fake),
                      mock.patch("agent_tools.tidy.live_session", return_value=None)):
            patch.start()
            self.addCleanup(patch.stop)

    def call(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            status = cli.main([*argv, "--project", "havne"])
        return status, out.getvalue()

    def test_prune_and_tidy_take_orphans_only_with_apply_and_the_flag(self):
        self.setup_trees()
        status, out = self.call("prune", "--orphans")
        self.assertEqual(status, 0)
        self.assertIn("remove 2 orphan copies on WSL", out)
        self.assertEqual(len(self.fs["WSL"]), 6)
        status, out = self.call("tidy", "--prune", "--apply")
        self.assertEqual(status, 0, out)
        self.assertEqual(self.fs["WSL"], {"proj", "feat-open", "old-1", "old-2", "keep-me"})
        status, out = self.call("tidy", "--prune", "--apply", "--orphans")
        self.assertEqual(status, 0, out)
        self.assertEqual(self.fs["WSL"], {"proj", "feat-open", "keep-me"})
        self.assertEqual(self.fs["host"], {"proj", "keep-me"})


if __name__ == "__main__":
    unittest.main()
