"""build_home: a worktree's build trees as links into one project root with the compiler cache beside them, made as a build takes its slot, and tidy's removal of a gone worktree's folder."""

import clean_env  # noqa: F401  # isort: skip
import json
import os
import re
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from agent_tools import build_home, lane_config, tidy, tidy_builds, tree_links, turn  # noqa: E402
from test_agent_build_lock import BuildCase, _Proj  # noqa: E402
from test_agent_lanes import LANES, ProjectCase, call  # noqa: E402
from test_agent_prune import git  # noqa: E402
from test_agent_tidy import LATER, TidyCase, age  # noqa: E402
from test_dispatch_prepare import Prepare_, Slot  # noqa: E402


def write(path: Path, text: str = "x") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def project(folder: Path, section) -> SimpleNamespace:
    profile = folder / "profile"
    profile.mkdir(exist_ok=True)
    config = {} if section is None else {"build_home": section}
    (profile / "lanes.json").write_text(json.dumps(config), encoding="utf-8")
    return SimpleNamespace(name="demo", profile=profile, root=folder / "proj")


class ConfigTests(unittest.TestCase):
    def test_the_section_is_empty_when_absent_and_each_malformed_one_names_its_fix(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            self.assertEqual(lane_config.build_home(project(folder, None)), {})
            good = {"root": "/b", "trees": ["build", "build-win32"]}
            self.assertEqual(lane_config.build_home(project(folder, good)), good)
            for what, section, want in (("no root", {"trees": ["build"]}, "takes root and trees"),
                                        ("no trees", {"root": "/b"}, "takes root and trees"),
                                        ("empty trees", {"root": "/b", "trees": []}, "list of non-empty strings"),
                                        ("a nested name", {"root": "/b", "trees": ["a/b"]}, "one folder name"),
                                        ("a backslash name", {"root": "/b", "trees": ["a" + chr(92) + "b"]}, "one folder name"),
                                        ("a parent name", {"root": "/b", "trees": [".."]}, "one folder name"),
                                        ("an unknown key", {"root": "/b", "trees": ["build"], "cache": "x"}, "has cache"),
                                        ("empty old roots", {"root": "/b", "trees": ["build"], "old_roots": []}, "list of non-empty strings"),
                                        ("a zero idle", {"root": "/b", "trees": ["build"], "idle_days": 0}, "number above 0")):
                with self.subTest(what), self.assertRaisesRegex(lane_config.LaneConfigError, want):
                    lane_config.build_home(project(folder, section))
            old = dict(good, old_roots=["/a", "/c"], idle_days=3)
            self.assertEqual(lane_config.build_home(project(folder, old)), old)
            home = build_home.of(project(folder, old))
            self.assertEqual((home.old_roots, home.idle_days), ((Path("/a"), Path("/c")), 3.0))
            self.assertEqual((build_home.of(project(folder, good)).old_roots, build_home.of(project(folder, good)).idle_days), ((), 1.0))

    def test_old_roots_env_names_a_variable_and_a_folder_is_never_written_there(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            good = {"root": "/b", "trees": ["build"], "old_roots": ["/a"], "old_roots_env": "DEMO_OLD_BUILD_ROOTS"}
            self.assertEqual(lane_config.build_home(project(folder, good)), good)
            for text in ("d:/x", "lower_case", "1ABC"):
                with self.subTest(text), self.assertRaisesRegex(lane_config.LaneConfigError, "name of a variable"):
                    lane_config.build_home(project(folder, dict(good, old_roots_env=text)))
            proj = project(folder, good)
            self.assertEqual(build_home.of(proj, {}).old_roots, (Path("/a"),))
            self.assertEqual(build_home.of(proj, {"DEMO_OLD_BUILD_ROOTS": ""}).old_roots, (Path("/a"),))
            both = os.pathsep.join(["/c", " ", "/d"])
            self.assertEqual(build_home.of(proj, {"DEMO_OLD_BUILD_ROOTS": both}).old_roots, (Path("/a"), Path("/c"), Path("/d")))
            only = project(folder, {"root": "/b", "trees": ["build"], "old_roots_env": "DEMO_OLD_BUILD_ROOTS"})
            self.assertEqual(build_home.of(only, {}).old_roots, ())

    def test_the_root_and_trees_make_the_home_and_a_project_without_one_has_none(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            self.assertIsNone(build_home.of(project(folder, None)))
            home = build_home.of(project(folder, {"root": str(folder / "bh"), "trees": ["build"]}))
            self.assertEqual(home.trees, ("build",))
            self.assertEqual(home.env(), {"SCCACHE_DIR": (folder / "bh" / "sccache").as_posix()})
            one, other = folder / "w" / "a", folder / "v" / "a"
            self.assertNotEqual(home.folder(one), home.folder(other))
            self.assertEqual(home.folder(one), home.folder(one))
            self.assertTrue(home.folder(one).name.startswith("a-"))


class LinkTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name).resolve()

    def test_a_link_reads_as_a_link_unlinks_without_its_target_and_a_tree_removal_never_follows_one(self):
        outside = self.dir / "outside"
        keep = write(outside / "keep.txt")
        link = self.dir / "link"
        tree_links.make_link(link, outside)
        self.assertTrue(tree_links.is_link(link))
        self.assertTrue(tree_links.points_to(link, outside))
        self.assertFalse(tree_links.is_link(outside))
        tree_links.unlink_link(link)
        self.assertFalse(os.path.lexists(link))
        self.assertTrue(keep.is_file())
        folder = self.dir / "folder"
        write(folder / "deep" / "f.txt")
        tree_links.make_link(folder / "inside", outside)
        tree_links.remove_tree(folder)
        self.assertFalse(folder.exists())
        self.assertTrue(keep.is_file())

    def test_posix_makes_a_directory_symlink_and_windows_a_junction_with_mklink_as_the_fallback(self):
        target, link = self.dir / "t", self.dir / "l"
        symlink = mock.Mock()
        with mock.patch.object(tree_links, "os", SimpleNamespace(name="posix", symlink=symlink)):
            tree_links.make_link(link, target)
        symlink.assert_called_once_with(target, link, target_is_directory=True)
        junction = mock.Mock()
        with mock.patch.object(tree_links, "os", SimpleNamespace(name="nt")), \
                mock.patch.dict(sys.modules, {"_winapi": SimpleNamespace(CreateJunction=junction)}):
            tree_links.make_link(link, target)
        junction.assert_called_once_with(str(target), str(link))
        broken = mock.Mock(side_effect=OSError("denied"))
        for what, code, ok in (("mklink works", 0, True), ("mklink fails", 1, False)):
            with self.subTest(what), mock.patch.object(tree_links, "os", SimpleNamespace(name="nt")), \
                    mock.patch.dict(sys.modules, {"_winapi": SimpleNamespace(CreateJunction=broken)}), \
                    mock.patch.object(tree_links.subprocess, "run",
                                      return_value=SimpleNamespace(returncode=code, stdout=b"no rights")) as run:
                if ok:
                    tree_links.make_link(link, target)
                else:
                    with self.assertRaisesRegex(OSError, "mklink /J failed: no rights"):
                        tree_links.make_link(link, target)
                self.assertEqual(run.call_args.args[0], ["cmd", "/c", "mklink", "/J", str(link), str(target)])


class EnsureTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name).resolve()
        self.tree = self.dir / "wt"
        self.tree.mkdir()
        self.home = build_home.Home(self.dir / "bh", ("build", "build-win32"))
        self.folder = self.home.folder(self.tree)

    def test_a_missing_link_is_made_with_the_marker_and_a_second_call_changes_nothing(self):
        said = build_home.ensure(self.home, self.tree, True)
        self.assertEqual(len(said), 2)
        for name in ("build", "build-win32"):
            self.assertTrue(tree_links.points_to(self.tree / name, self.folder / name))
        self.assertEqual((self.folder / build_home.MARKER).read_text(encoding="utf-8").strip(), str(self.tree))
        self.assertEqual(build_home.ensure(self.home, self.tree, True), [])

    def test_a_link_to_another_folder_is_replaced_and_its_old_target_is_left_alone(self):
        old = self.dir / "old-builds"
        keep = write(old / "keep.txt")
        tree_links.make_link(self.tree / "build", old)
        build_home.ensure(self.home, self.tree, False)
        self.assertTrue(tree_links.points_to(self.tree / "build", self.folder / "build"))
        self.assertTrue(keep.is_file())

    def test_a_real_build_folder_is_swapped_only_while_the_slot_is_held_and_nothing_uses_it(self):
        for what, held, busy, swapped, want in (("slot not held", False, False, False, "the build slot is not held"),
                                                ("held and idle", True, False, True, "moved"),
                                                ("held and in use", True, True, False, "a process uses it"),
                                                ("held and cannot tell", True, None, False, "cannot tell whether a process uses it")):
            with self.subTest(what):
                tree = self.dir / f"wt-{held}-{busy}"
                tree.mkdir()
                old = write(tree / "build" / "obj.o")
                said = build_home.ensure(self.home, tree, held, lambda path, flag=busy: flag)
                self.assertTrue(any(want in line for line in said), said)
                self.assertEqual(tree_links.is_link(tree / "build"), swapped)
                self.assertEqual(old.exists(), not swapped)
                self.assertEqual([p.name for p in tree.iterdir() if "moving" in p.name], [])

    def test_a_plain_file_named_like_a_tree_and_an_unwritable_root_are_left_and_said(self):
        write(self.tree / "build", "a file")
        said = build_home.ensure(self.home, self.tree, True)
        self.assertTrue(any("not a folder" in line for line in said))
        self.assertTrue((self.tree / "build").is_file())
        blocked = build_home.Home(write(self.dir / "afile"), ("build",))
        self.assertRegex(build_home.ensure(blocked, self.tree, True)[0], "cannot be written")

    def test_the_busy_reader_sees_a_process_working_inside_the_folder_only_where_proc_exists(self):
        folder = self.dir / "busy"
        folder.mkdir()
        with mock.patch.object(build_home.Path, "is_dir", return_value=False):
            self.assertFalse(build_home._users(folder))
        if Path("/proc/self/cwd").exists():
            cwd = os.getcwd()
            os.chdir(folder)
            self.addCleanup(os.chdir, cwd)
            self.assertTrue(build_home._users(folder))


class AttachTests(BuildCase):
    def setUp(self):
        super().setUp()
        patch = mock.patch.dict(os.environ, {})
        patch.start()
        self.addCleanup(patch.stop)
        self.tree = self.root / "wt"
        self.tree.mkdir()
        self.proj = project(self.root, {"root": str(self.root / "bh"), "trees": ["build"]})

    def test_the_links_are_made_as_the_place_is_claimed_and_the_cache_reaches_the_build_and_this_process(self):
        slot = self.build(str(self.tree))
        build_home.attach(slot, self.proj, self.tree, self.said.append)
        self.assertFalse((self.tree / "build").exists())
        want = (self.root / "bh" / "sccache").as_posix()
        with slot.held(False, "cmake --build build", self.said.append):
            self.assertTrue(tree_links.is_link(self.tree / "build"))
            self.assertEqual(slot.child_env({"A": "1"})["SCCACHE_DIR"], want)
            self.assertEqual(slot.child_env({"A": "1"})["A"], "1")
            self.assertEqual(os.environ["SCCACHE_DIR"], want)
        self.assertTrue(any(line.startswith("build-home: linked ") for line in self.said))

    def test_a_project_without_a_setting_and_a_missing_lock_change_nothing(self):
        slot = self.build(str(self.tree))
        build_home.attach(slot, project(self.root, None), self.tree, self.said.append)
        build_home.attach(None, self.proj, self.tree, self.said.append)
        with slot.held(False, "cmake --build build", self.said.append):
            self.assertFalse((self.tree / "build").exists())
        self.assertEqual((slot.env_extra, slot.prepare, self.said, "SCCACHE_DIR" in os.environ), ({}, None, [], False))


class ProjectLockTests(ProjectCase):
    def test_every_project_build_lock_carries_the_cache_and_the_link_step_only_with_a_setting(self):
        self.track()
        turn_section = {"turn": {"queues": {"verify": {"test": ["t"]}}}, "status": {"verify_dir": str(self.dir / "state-dir")}}
        proj = _Proj(self.dir)
        for what, extra, cache in (("no setting", {}, False),
                                   ("a setting", {"build_home": {"root": str(self.dir / "bh"), "trees": ["build"]}}, True)):
            with self.subTest(what):
                self.write_lanes(LANES | turn_section | extra)
                slot = turn.project_build_lock(proj, str(self.root), branch="feat/x", environ={})
                self.assertEqual(slot.env_extra.get("SCCACHE_DIR"), (self.dir / "bh" / "sccache").as_posix() if cache else None)
                self.assertEqual(slot.prepare is not None, cache)

    def test_the_turn_command_gives_its_slot_the_home_before_its_build_runs(self):
        self.track()
        self.write_lanes(LANES | {"turn": {"queues": {"verify": {"test": ["t"]}}}, "status": {"verify_dir": str(self.dir / "state-dir")},
                                  "build_home": {"root": str(self.dir / "bh"), "trees": ["build"]}})
        seen = []
        with mock.patch.object(build_home, "attach", side_effect=lambda lock, proj, tree, say: seen.append(str(tree))), \
                mock.patch.object(turn, "turn", return_value=turn.Run("build")):
            try:
                call("turn", "--repo", str(self.root), "--build-only")
            except SystemExit:
                pass
        self.assertEqual(len(seen), 1)


class DispatchEnvTests(Prepare_):
    def test_the_slots_cache_variable_reaches_the_prepare_command_and_a_slot_without_one_adds_nothing(self):
        for what, extra, want in (("a home", {"SCCACHE_DIR": "/bh/sccache"}, "/bh/sccache"), ("none", {}, None)):
            with self.subTest(what):
                slot = Slot(self.order)
                slot.env_extra = extra
                with mock.patch("tasks.dispatch_prepare.turn.project_build_lock", return_value=slot):
                    _, calls = self.go(self.cfg())
                (_, kw), = calls
                self.assertEqual(kw["env"].get("SCCACHE_DIR"), want)


class TidyBuildTests(TidyCase):
    def setUp(self):
        super().setUp()
        self.bh = self.dir / "bh"
        self.write_lanes(build_home={"root": str(self.bh), "trees": ["build"]})

    def keyed(self, name: str, where: Path | str | None) -> Path:
        folder = self.bh / "trees" / name
        write(folder / "build" / "obj.o")
        if where is not None:
            write(folder / build_home.MARKER, f"{where}\n")
        return folder

    def test_a_folder_is_marked_when_its_worktree_is_gone_and_kept_with_a_reason_otherwise(self):
        alive = self.dir / "alive"
        alive.mkdir()
        self.keyed("gone-1", self.dir / "nowhere")
        self.keyed("alive-1", alive)
        self.keyed("bare-1", None)
        answer = self.plan()
        self.assertEqual(list(self.acts(answer)), ["gone-1"])
        self.assertIn("is gone", self.acts(answer)["gone-1"])
        kept = self.kept(answer)
        self.assertIn("stays", kept["alive-1"])
        self.assertEqual(kept["bare-1"], "no worktree marker in it")
        self.assertIn("1 build folders", tidy.describe(answer)[0])

    def test_without_a_setting_no_build_folder_is_listed_and_a_plan_names_none(self):
        self.keyed("gone-1", self.dir / "nowhere")
        self.write_lanes(tidy={"out_dirs": [str(self.out)]})
        answer = self.plan()
        self.assertEqual([i for i in answer.items if i.kind == "build"], [])
        self.assertIn("0 build folders", tidy.describe(answer)[0])

    def test_a_worktree_removed_in_the_same_pass_takes_its_folder_and_a_link_inside_is_never_followed(self):
        folder, _ = self.branch("feat/idle")
        self.pulls = []
        outside = write(self.dir / "outside" / "keep.txt")
        mine = self.keyed("idle-1", folder)
        tree_links.make_link(mine / "link", outside.parent)
        answer = self.plan()
        self.assertIn("is removed in this pass", self.acts(answer)["idle-1"])
        done, failed = tidy.apply(answer, self.gh, LATER, self.client)
        self.assertEqual(failed, 0)
        self.assertFalse(folder.exists())
        self.assertFalse(mine.exists())
        self.assertTrue(outside.is_file())
        self.assertIn(f"removed build folder {mine}", done)

    def test_apply_leaves_a_folder_whose_worktree_exists_by_then_or_that_became_a_link(self):
        gone = self.keyed("gone-1", self.dir / "later")
        answer = self.plan()
        (self.dir / "later").mkdir()
        self.assertIn("its worktree", tidy_builds.remove(str(gone)))
        self.assertTrue(gone.is_dir())
        self.assertIn("skipped", tidy_builds.remove(str(gone)))
        other = self.dir / "other"
        write(other / "keep.txt")
        (self.dir / "later").rmdir()
        gone_link = self.bh / "trees" / "linked"
        tree_links.make_link(gone_link, other)
        self.assertIn("not a build folder now", tidy_builds.remove(str(gone_link)))
        self.assertTrue((other / "keep.txt").is_file())
        self.assertEqual(tidy.apply_builds(answer)[1], 0)
        self.assertFalse(gone.exists())


class TidyOldRootTests(TidyCase):
    def setUp(self):
        super().setUp()
        self.bh, self.old = self.dir / "bh", self.dir / "old"
        self.old.mkdir()
        self.lanes(self.old)

    def lanes(self, *roots, **more):
        section = {"root": str(self.bh), "trees": ["build"], "old_roots": [str(r) for r in roots]} | more
        self.write_lanes(build_home=section, tidy={"out_dirs": [str(self.out)], "days": 100})

    def folder(self, name: str, days: float) -> Path:
        """An old folder holding a build subfolder and a file, every write `days` before the plan's clock."""
        base = self.old / name
        write(base / "build" / "obj.o")
        for path in (base / "build" / "obj.o", base / "build", base):
            age(path, days)
        return base

    def test_each_folder_under_an_old_root_is_listed_with_its_last_write_and_the_idle_rule_decides(self):
        self.folder("stale", 5)
        self.folder("fresh", 0.2)
        write(self.old / "note.txt")
        answer = self.plan()
        self.assertEqual(list(self.acts(answer)), ["stale"])
        self.assertRegex(self.acts(answer)["stale"], r"last written \d{4}-\d\d-\d\d \d\d:\d\d \(5 days ago\)")
        self.assertRegex(self.kept(answer)["fresh"], r"last written \d{4}-\d\d-\d\d .* under 1$")
        self.assertNotIn("note.txt", {i.name for i in answer.items})
        self.assertIn("1 build folders", tidy.describe(answer)[0])
        self.assertTrue(any(f"({self.old / 'stale'})" in line for line in tidy.describe(answer)))
        self.lanes(self.old, idle_days=10)
        self.assertEqual(self.acts(self.plan()), {})
        self.lanes(self.old, idle_days=2)
        self.assertEqual(list(self.acts(self.plan())), ["stale"])

    def test_an_old_root_named_by_a_variable_is_listed_when_set_and_nothing_when_unset(self):
        self.folder("stale", 5)
        section = {"root": str(self.bh), "trees": ["build"], "old_roots_env": "DEMO_OLD_BUILD_ROOTS"}
        self.write_lanes(build_home=section, tidy={"out_dirs": [str(self.out)], "days": 100})
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("DEMO_OLD_BUILD_ROOTS", None)
            self.assertEqual([i for i in self.plan().items if i.kind == "build"], [])
        with mock.patch.dict(os.environ, {"DEMO_OLD_BUILD_ROOTS": str(self.old)}):
            self.assertEqual(list(self.acts(self.plan())), ["stale"])

    def test_a_missing_old_root_lists_nothing_and_a_root_that_holds_the_live_one_is_refused(self):
        self.lanes(self.dir / "nowhere")
        self.assertEqual([i for i in self.plan().items if i.kind == "build"], [])
        self.lanes(self.dir)
        with self.assertRaisesRegex(tidy.TidyError, "is or holds the root"):
            self.plan()

    def test_an_old_root_that_is_or_holds_the_repository_or_a_listed_worktree_is_refused(self):
        live, _ = self.branch("feat/live")
        write(live / "build" / "obj.o")
        age(live / "build", 30)
        for name, old, want in (("the repository", self.root, "is or holds the repository"),
                                ("a worktree", live, "is or holds the worktree")):
            with self.subTest(name):
                self.lanes(old)
                with self.assertRaisesRegex(tidy.TidyError, want):
                    self.plan()
        self.lanes(live)
        said = tidy_builds.remove_old(str(live / "build"), build_home.of(self.proj), self.root, LATER, self.gh)
        self.assertIn("is or holds the worktree", said)
        self.assertTrue((live / "build" / "obj.o").is_file())

    def test_a_listed_worktree_missing_and_not_prunable_keeps_every_old_folder_and_a_prunable_one_does_not(self):
        live, _ = self.branch("feat/live")
        stale = self.folder("stale", 30)
        git(self.root, "worktree", "lock", str(live))
        shutil.rmtree(live)
        answer = self.plan()
        self.assertEqual(self.acts(answer), {})
        self.assertRegex(self.kept(answer)["stale"], f"worktree \\S*{re.escape(live.name)} is missing and git does not mark it prunable")
        self.assertIn("skipped", tidy_builds.remove_old(str(stale), build_home.of(self.proj), self.root, LATER, self.gh))
        self.assertTrue(stale.is_dir())
        git(self.root, "worktree", "unlock", str(live))
        self.assertEqual(list(self.acts(self.plan())), ["stale"])

    def test_a_folder_a_live_worktrees_link_points_into_is_kept_and_a_link_in_the_old_root_is_never_followed(self):
        live, _ = self.branch("feat/live")
        held = self.folder("held", 30)
        tree_links.make_link(live / "build", held / "build")
        write(self.dir / "elsewhere" / "keep.txt")
        age(self.dir / "elsewhere" / "keep.txt", 30)
        tree_links.make_link(self.old / "jump", self.dir / "elsewhere")
        self.folder("stale", 30)
        answer = self.plan()
        self.assertEqual(list(self.acts(answer)), ["stale"])
        self.assertIn("a live worktree's build link points to", self.kept(answer)["held"])
        self.assertEqual(self.kept(answer)["jump"], "a link, never followed")
        done, failed = tidy.apply(answer, self.gh, LATER, self.client)
        self.assertEqual(failed, 0)
        self.assertTrue((held / "build" / "obj.o").is_file())
        self.assertFalse((self.old / "stale").exists())
        self.assertTrue((self.dir / "elsewhere" / "keep.txt").is_file())
        self.assertIn(f"removed old build folder {self.old / 'stale'}", done)

    def test_an_unreadable_link_or_worktree_list_keeps_every_old_folder(self):
        live, _ = self.branch("feat/live")
        elsewhere = self.dir / "elsewhere"
        elsewhere.mkdir()
        tree_links.make_link(live / "build", elsewhere)
        gone = self.folder("stale", 30)
        with mock.patch.object(tidy_builds.os, "readlink", side_effect=OSError("denied")):
            answer = self.plan()
            self.assertEqual(self.acts(answer), {})
            self.assertIn("cannot be read", self.kept(answer)["stale"])
        failed = SimpleNamespace(returncode=1, stdout=b"", stderr=b"")
        rows = tidy_builds.old_rows(build_home.of(self.proj), self.root, LATER, lambda *a, **kw: failed)
        self.assertEqual([r[2] for r in rows], [False])
        self.assertIn("git worktree list failed: no old folder is removed", rows[0][3])
        self.assertTrue(gone.is_dir())

    def test_a_link_inside_an_old_folder_is_unlinked_not_followed_and_apply_reads_the_rules_again(self):
        outside = write(self.dir / "outside" / "keep.txt")
        mine = self.folder("stale", 30)
        tree_links.make_link(mine / "build" / "jump", outside.parent)
        late = self.folder("late", 30)
        live, _ = self.branch("feat/live")
        answer = self.plan()
        self.assertEqual(sorted(self.acts(answer)), ["late", "stale"])
        tree_links.make_link(live / "build", late / "build")
        done, failed = tidy.apply(answer, self.gh, LATER, self.client)
        self.assertEqual(failed, 0)
        self.assertFalse(mine.exists())
        self.assertTrue(outside.is_file())
        self.assertTrue(late.is_dir())
        self.assertTrue(any(line.startswith(f"skipped {late}: last written") and "link points" in line for line in done))
        self.assertIn("not directly in an old root", tidy_builds.remove_old(
            str(self.dir), build_home.of(self.proj), self.root, LATER, self.gh))


if __name__ == "__main__":
    unittest.main()
