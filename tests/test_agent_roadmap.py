"""agent_tools roadmap: the open-work list as data, lanes flip only state, the coordinator adds and ranks."""

import clean_env  # noqa: F401  # isort: skip
import contextlib
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import git_template  # noqa: E402
from agent_tools import roadmap  # noqa: E402
from tasks.projects import load_project  # noqa: E402
from tests.test_agent_lanes import call  # noqa: E402

GIT = ["git", "-c", "user.name=t", "-c", "user.email=t@t", "-c", "commit.gpgsign=false"]


def item(key: str, rank: int, **more) -> dict:
    base = {"id": key, "rank": rank, "title": f"Title {key}", "tags": ["A-med"], "size": "S", "state": "open",
            "lane": None, "sha": None, "taken_utc": None, "done_utc": None}
    return base | more


ITEMS = [item("one", 1), item("two", 2, detail="More about two."), item("three", 3),
         item("old", 4, state="done", sha="a" * 40, done_utc="2026-12-01T00:00:00Z")]


def _git(root: Path, *args) -> str:
    return subprocess.run([*GIT, "-C", str(root), *args], capture_output=True, text=True, check=True).stdout.strip()


def _commit(root: Path, name: str) -> str:
    (root / name).write_text(name, encoding="utf-8")
    _git(root, "add", name)
    _git(root, "commit", "-q", "-m", name)
    return _git(root, "rev-parse", "HEAD")


TEMPLATE = {}


def _build_proj(folder: Path):
    root = folder / "proj"
    root.mkdir()
    _git(root, "init", "-q")
    landed = _commit(root, "landed.txt")
    _git(root, "update-ref", "refs/remotes/origin/main", "HEAD")
    return landed, _commit(root, "unlanded.txt")


class RoadmapCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)
        self.root = self.dir / "proj"
        folder, (self.landed, self.unlanded) = git_template.build_once(TEMPLATE, "proj", _build_proj)
        git_template.copy_into(folder, self.dir)
        self.file = self.root / "state" / "roadmap.json"
        self.file.parent.mkdir()
        self.save(ITEMS)
        (self.dir / "projects.json").write_text(json.dumps({"projects": {
            "p": {"root": "proj", "roadmap": {"file": "state/roadmap.json"}},
            "dev": {"root": "proj", "roadmap": {"file": "state/roadmap.json", "trunk": "origin/dev"}},
            "badtrunk": {"root": "proj", "roadmap": {"file": "state/roadmap.json", "trunk": ""}},
            "bare": {"root": "proj"}}}), encoding="utf-8")
        patch = mock.patch.dict(os.environ, {"LLMORCH_PROJECTS_FILE": str(self.dir / "projects.json")})
        patch.start()
        self.addCleanup(patch.stop)
        self.cfg = roadmap.config(load_project("p"))
        self.assertEqual(call("roadmap", "snapshot", "--coordinator", "--project", "p")[0], 0)

    def git(self, *args) -> str:
        return _git(self.root, *args)

    def commit(self, name: str) -> str:
        return _commit(self.root, name)

    def save(self, items: list):
        self.file.write_text(json.dumps({"version": 1, "items": items}), encoding="utf-8")

    def items(self) -> list:
        return json.loads(self.file.read_text(encoding="utf-8"))["items"]

    def by_id(self) -> dict:
        return {i["id"]: i for i in self.items()}

    def run_cmd(self, *argv):
        return call("roadmap", *argv, "--project", "p")


class ListTests(RoadmapCase):
    def test_list_is_ranked_and_filters_by_state(self):
        self.save([item("b", 2), item("a", 1, state="doing", lane="L1"), item("c", 3, state="done", sha="b" * 40)])
        cases = [([], ["a", "b", "c"]), (["--state", "open"], ["b"]), (["--state", "doing"], ["a"]),
                 (["--state", "done"], ["c"]), (["--state", "all"], ["a", "b", "c"])]
        for extra, want in cases:
            with self.subTest(extra):
                status, out, _ = self.run_cmd("list", *extra)
                self.assertEqual(status, 0)
                self.assertEqual([ln.split()[1] for ln in out.splitlines()], want)

    def test_list_json_carries_every_field(self):
        _, out, _ = self.run_cmd("list", "--json")
        got = json.loads(out)["result"]
        self.assertEqual([i["id"] for i in got], ["one", "two", "three", "old"])
        self.assertEqual(got[1]["detail"], "More about two.")


class TakeDoneTests(RoadmapCase):
    def test_take(self):
        before = self.by_id()
        status, out, _ = self.run_cmd("take", "one", "--lane", "L1")
        after = self.by_id()
        self.assertEqual((status, after["one"]["state"], after["one"]["lane"]), (0, "doing", "L1"))
        self.assertRegex(after["one"]["taken_utc"], r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$")
        self.assertIn("one: doing by L1", out)
        self.assertEqual({k: v for k, v in after["one"].items() if k not in roadmap.LANE_FIELDS},
                         {k: v for k, v in before["one"].items() if k not in roadmap.LANE_FIELDS})
        for other in ("two", "three", "old"):
            self.assertEqual(after[other], before[other])

    def test_take_refusals(self):
        self.run_cmd("take", "one", "--lane", "L1")
        cases = [("taken", ["one", "--lane", "L2"], "doing by L1"),
                 ("done", ["old", "--lane", "L2"], "old is done"),
                 ("no such item", ["nope", "--lane", "L2"], "no item 'nope'"),
                 ("no lane", ["two"], "needs --lane"),
                 ("no id", ["--lane", "L2"], "needs an id")]
        for name, argv, want in cases:
            with self.subTest(name):
                snapshot = self.file.read_text(encoding="utf-8")
                status, _, err = self.run_cmd("take", *argv)
                self.assertEqual(status, 1)
                self.assertIn(want, err)
                self.assertEqual(self.file.read_text(encoding="utf-8"), snapshot)

    def test_done_needs_a_sha_the_trunk_holds(self):
        self.run_cmd("take", "one", "--lane", "L1")
        cases = [("not landed", self.unlanded, "not on origin/main"),
                 ("not a commit", "zzzz9999", "is not a commit here"),
                 ("no sha", None, "needs --sha")]
        for name, sha, want in cases:
            with self.subTest(name):
                status, _, err = self.run_cmd("done", "one", *(["--sha", sha] if sha else []))
                self.assertEqual(status, 1)
                self.assertIn(want, err)
                self.assertEqual(self.by_id()["one"]["state"], "doing")
        status, out, _ = self.run_cmd("done", "one", "--sha", self.landed[:9])
        done = self.by_id()["one"]
        self.assertEqual((status, done["state"], done["sha"], done["lane"]), (0, "done", self.landed, "L1"))
        self.assertRegex(done["done_utc"], r"Z$")
        self.assertIn(self.landed[:12], out)

    def test_the_configured_trunk_replaces_the_default(self):
        self.run_cmd("take", "one", "--lane", "L1")
        argv = ["done", "one", "--sha", self.unlanded, "--project", "dev"]
        status, _, err = call("roadmap", *argv)
        self.assertEqual(status, 1)
        self.assertIn("no trunk ref origin/dev", err)
        self.git("update-ref", "refs/remotes/origin/dev", "HEAD")
        status, _, _ = call("roadmap", *argv)
        self.assertEqual((status, self.by_id()["one"]["sha"]), (0, self.unlanded))

    def test_done_refuses_an_item_not_taken_and_a_done_one(self):
        for key in ("two", "old"):
            with self.subTest(key):
                status, _, err = self.run_cmd("done", key, "--sha", self.landed)
                self.assertEqual(status, 1)
                self.assertIn(f"{key} is", err)

    def test_two_lanes_taking_at_once_both_land(self):
        real = roadmap.write

        def slow(path, items):
            time.sleep(0.05)
            real(path, items)

        failures = []

        def worker(key):
            try:
                roadmap.take(self.cfg, key, f"lane-{key}")
            except roadmap.RoadmapError as exc:
                failures.append(str(exc))

        with mock.patch.object(roadmap, "write", slow):
            threads = [threading.Thread(target=worker, args=(k,)) for k in ("one", "two", "three")]
            for t in threads:
                t.start()
            for t in threads:
                t.join()
        self.assertEqual(failures, [])
        self.assertEqual([i["state"] for i in self.items()][:3], ["doing"] * 3)

    def test_a_take_and_a_done_at_once_both_land(self):
        roadmap.take(self.cfg, "two", "lane-two")
        real = roadmap.write

        def slow(path, items):
            time.sleep(0.05)
            real(path, items)

        failures = []

        def worker(act):
            try:
                act()
            except roadmap.RoadmapError as exc:
                failures.append(str(exc))

        acts = [lambda: roadmap.take(self.cfg, "one", "lane-one"),
                lambda: roadmap.done(self.cfg, "two", self.landed)]
        with mock.patch.object(roadmap, "write", slow):
            threads = [threading.Thread(target=worker, args=(a,)) for a in acts]
            for t in threads:
                t.start()
            for t in threads:
                t.join()
        self.assertEqual(failures, [])
        self.assertEqual([i["state"] for i in self.items()][:2], ["doing", "done"])

    def test_a_replace_the_os_refuses_is_retried_then_succeeds_or_names_the_fix(self):
        real = os.replace
        calls = []

        def held(source, target):
            calls.append(source)
            if len(calls) < 3:
                raise PermissionError(13, "in use")
            real(source, target)

        with mock.patch.object(roadmap.os, "replace", held):
            roadmap.take(self.cfg, "one", "L1")
        self.assertGreaterEqual(len(calls), 3)
        self.assertEqual(self.items()[0]["state"], "doing")
        with mock.patch.object(roadmap.os, "replace", side_effect=PermissionError(13, "in use")),                 mock.patch.object(roadmap, "REPLACE_WAIT_S", 0.1):
            status, _, err = self.run_cmd("take", "two", "--lane", "L2")
        self.assertEqual(status, 1)
        self.assertIn("close what holds it, then retry", err)
        self.assertEqual(self.items()[1]["state"], "open")
        self.assertEqual([p.name for p in self.file.parent.iterdir() if p.name.startswith(".")], [])

    def test_a_lock_held_by_a_live_lane_refuses_and_a_dead_one_is_taken_over(self):
        lock = self.file.with_name(self.file.name + ".lock")
        lock.write_text("", encoding="utf-8")
        with mock.patch.object(roadmap, "LOCK_WAIT_S", 0.2):
            status, _, err = self.run_cmd("take", "one", "--lane", "L1")
        self.assertEqual(status, 1)
        self.assertIn("held by another lane", err)
        old = time.time() - roadmap.LOCK_STALE_S - 5
        os.utime(lock, (old, old))
        self.assertEqual(self.run_cmd("take", "one", "--lane", "L1")[0], 0)
        self.assertFalse(lock.exists())


class StaleLockRaceTests(RoadmapCase):
    def test_a_lane_that_took_the_lock_after_the_stale_look_keeps_it(self):
        lock = self.file.with_name(self.file.name + ".lock")
        lock.write_text("", encoding="utf-8")
        old = time.time() - roadmap.LOCK_STALE_S - 5
        os.utime(lock, (old, old))
        real, once = roadmap.Path.stat, []

        def stat_then_rival_takes_the_lock(path, *args, **kw):
            seen = real(path, *args, **kw)
            if path.name.endswith(".lock") and not once:
                once.append(1)
                path.unlink()
                os.close(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY))
            return seen

        entered = []
        with mock.patch.object(roadmap.Path, "stat", stat_then_rival_takes_the_lock), \
                mock.patch.object(roadmap, "LOCK_WAIT_S", 0.2):
            with self.assertRaises(roadmap.RoadmapError):
                with roadmap.locked(self.file):
                    entered.append(1)
        self.assertEqual(entered, [])
        self.assertTrue(lock.exists())


class CheckTests(RoadmapCase):
    def edit(self, fn):
        items = self.items()
        fn(items)
        self.save(items)

    def test_check_names_each_break(self):
        def drop(key):
            return lambda items: items.remove(next(i for i in items if i["id"] == key))

        def setf(key, **more):
            return lambda items: next(i for i in items if i["id"] == key).update(more)

        cases = [
            ("clean", lambda items: None, 0, "OK"),
            ("an open item vanished", drop("two"), 1, "two vanished without done"),
            ("a done item removed", drop("old"), 0, "OK"),
            ("a reworded title", setf("one", title="Other"), 1, "one: title changed"),
            ("a moved rank", setf("three", rank=9), 1, "three: rank changed"),
            ("a changed size", setf("one", size="L"), 1, "one: size changed"),
            ("a dropped detail", lambda items: items[1].pop("detail"), 1, "two: detail changed"),
            ("a done item reopened", setf("old", state="open", sha=None, done_utc=None), 1, "old: a done item changed"),
            ("an item added by hand", lambda items: items.append(item("new", 9)), 1, "new: not in roadmap.snapshot.json"),
            ("a duplicate id", lambda items: items.append(item("one", 9)), 1, "id 'one' is on 2 items"),
            ("a duplicate rank", setf("three", rank=1), 1, "rank 1 is on 2 items"),
            ("a bad state", setf("one", state="wip"), 1, "state is one of open, doing, done"),
            ("a doing item with no lane", setf("one", state="doing"), 1, "a doing item has a lane"),
            ("an open item with a sha", setf("one", sha="abc"), 1, "an open item has sha"),
            ("a done item with no sha", setf("old", sha=None), 1, "a done item has a sha"),
            ("a rank that is not a number", setf("one", rank="1"), 1, "rank is a whole number"),
        ]
        original = self.items()
        for name, fn, code, want in cases:
            with self.subTest(name):
                self.save(original)
                self.edit(fn)
                status, out, _ = self.run_cmd("check")
                self.assertEqual(status, code)
                self.assertIn(want, out)

    def test_every_problem_line_names_the_fix(self):
        self.edit(lambda items: items.pop(1))
        self.assertIn("restore it, or ask the coordinator", self.run_cmd("check")[1])

    def test_no_reference_is_a_failure_with_the_fix(self):
        self.cfg.snapshot.unlink()
        status, out, _ = self.run_cmd("check")
        self.assertEqual(status, 1)
        self.assertIn("roadmap snapshot --coordinator", out)

    def test_a_committed_file_is_compared_with_head(self):
        self.cfg.snapshot.unlink()
        self.git("add", "-f", "state/roadmap.json")
        self.git("commit", "-q", "-m", "roadmap")
        self.assertEqual(self.run_cmd("check")[:2], (0, "OK\n"))
        self.edit(lambda items: items.pop(0))
        status, out, _ = self.run_cmd("check")
        self.assertEqual(status, 1)
        self.assertIn("one vanished without done (state/roadmap.json at HEAD)", out)

    def test_a_lane_move_never_trips_the_check(self):
        self.run_cmd("take", "one", "--lane", "L1")
        self.run_cmd("done", "one", "--sha", self.landed)
        self.assertEqual(self.run_cmd("check")[:2], (0, "OK\n"))

    def test_json(self):
        self.edit(lambda items: items.pop(1))
        status, out, _ = self.run_cmd("check", "--json")
        self.assertEqual(status, 1)
        self.assertEqual(len(json.loads(out)["result"]), 1)

    def test_take_and_done_refuse_a_hand_edited_file(self):
        self.edit(lambda items: items[0].update(title="Reworded"))
        before = self.file.read_text(encoding="utf-8")
        for argv in (["take", "two", "--lane", "L1"], ["done", "two", "--sha", self.landed]):
            with self.subTest(argv[0]):
                status, _, err = self.run_cmd(*argv)
                self.assertEqual(status, 1)
                self.assertIn("one: title changed", err)
                self.assertIn("nothing was changed", err)
                self.assertEqual(self.file.read_text(encoding="utf-8"), before)


class CoordinatorTests(RoadmapCase):
    def test_add_and_rank_need_the_flag(self):
        before = self.file.read_text(encoding="utf-8")
        cases = [("add", ["new", "--title", "T", "--rank", "1", "--size", "S"]), ("rank", ["one", "--rank", "3"]),
                 ("snapshot", [])]
        for action, argv in cases:
            with self.subTest(action):
                status, _, err = self.run_cmd(action, *argv)
                self.assertEqual(status, 1 if action != "snapshot" else 2)
                self.assertIn("ask the coordinator", err)
                self.assertEqual(self.file.read_text(encoding="utf-8"), before)

    def test_add_inserts_at_a_rank_and_shifts_the_rest(self):
        status, out, _ = self.run_cmd("add", "new", "--title", "New work", "--rank", "2", "--size", "M",
                                      "--tags", "A-low,H-high", "--detail", "Why.", "--coordinator")
        self.assertEqual(status, 0)
        self.assertIn("added", out)
        got = {i["id"]: i for i in self.items()}
        self.assertEqual({k: v["rank"] for k, v in got.items()}, {"one": 1, "new": 2, "two": 3, "three": 4, "old": 5})
        self.assertEqual((got["new"]["state"], got["new"]["tags"], got["new"]["detail"]),
                         ("open", ["A-low", "H-high"], "Why."))
        self.assertEqual(self.run_cmd("check")[:2], (0, "OK\n"))

    def test_add_refusals(self):
        cases = [("existing id", ["one", "--title", "T", "--rank", "1", "--size", "S"], "one exists"),
                 ("bad size", ["new", "--title", "T", "--rank", "1", "--size", "XL"], "size is one of"),
                 ("no title", ["new", "--rank", "1", "--size", "S"], "needs --title")]
        for name, argv, want in cases:
            with self.subTest(name):
                before = self.file.read_text(encoding="utf-8")
                status, _, err = self.run_cmd("add", *argv, "--coordinator")
                self.assertEqual(status, 1)
                self.assertIn(want, err)
                self.assertEqual(self.file.read_text(encoding="utf-8"), before)

    def test_intake_makes_an_id_and_goes_last(self):
        status, out, _ = self.run_cmd("intake", "--title", "The cache of a pool's reads", "--size", "S-M",
                                      "--tags", "A-low, H-med", "--coordinator")
        self.assertEqual(status, 0)
        self.assertIn("added", out)
        got = self.by_id()["cache-pools-reads"]
        self.assertEqual((got["rank"], got["state"], got["tags"], got["size"]), (5, "open", ["A-low", "H-med"], "S-M"))
        self.assertEqual(self.run_cmd("check")[:2], (0, "OK\n"))

    def test_intake_takes_an_id_and_a_rank(self):
        status, _, _ = self.run_cmd("intake", "mine", "--title", "Something else", "--size", "S", "--tags", "A-low",
                                    "--rank", "1", "--coordinator")
        self.assertEqual(status, 0)
        self.assertEqual({k: v["rank"] for k, v in self.by_id().items()},
                         {"mine": 1, "one": 2, "two": 3, "three": 4, "old": 5})

    def test_intake_refusals(self):
        self.save([*ITEMS[:3], item("old", 4, state="done", sha="a" * 40, done_utc="2026-12-01T00:00:00Z",
                                    title="10c Havne feature map (measured first)")])
        base = ["--size", "S", "--tags", "A-low", "--coordinator"]
        cases = [("same title", ["--title", "title ONE!", *base], "one already has this title (open)"),
                 ("title of a done item without its number", ["--title", "havne feature map: measured first", *base],
                  "old already has this title (done)"),
                 ("same id", ["one", "--title", "Fresh", *base], "one exists"),
                 ("id from the title", ["--title", "Two", *base], "two exists"),
                 ("no size", ["--title", "Fresh", "--tags", "A-low", "--coordinator"], "needs --size"),
                 ("no tags", ["--title", "Fresh", "--size", "S", "--coordinator"], "needs --tags"),
                 ("no title", base, "needs --title"),
                 ("bad size", ["--title", "Fresh", "--size", "XL", "--tags", "A-low", "--coordinator"], "size is one of"),
                 ("no word for an id", ["--title", "The of", *base], "no word to make an id of"),
                 ("not the coordinator", ["--title", "Fresh", "--size", "S", "--tags", "A-low"], "ask the coordinator")]
        for name, argv, want in cases:
            with self.subTest(name):
                before = self.file.read_text(encoding="utf-8")
                status, _, err = self.run_cmd("intake", *argv)
                self.assertEqual(status, 1)
                self.assertIn(want, err)
                self.assertEqual(self.file.read_text(encoding="utf-8"), before)

    def test_rank_moves_an_item_and_keeps_ranks_unique(self):
        cases = [("one", 3, {"two": 1, "three": 2, "one": 3, "old": 4}),
                 ("three", 1, {"three": 1, "one": 2, "two": 3, "old": 4})]
        for key, rank, want in cases:
            with self.subTest(key):
                self.save(ITEMS)
                status, _, _ = self.run_cmd("rank", key, "--rank", str(rank), "--coordinator")
                self.assertEqual(status, 0)
                self.assertEqual({i["id"]: i["rank"] for i in self.items()}, want)
                self.assertEqual(self.run_cmd("check")[:2], (0, "OK\n"))

    def test_the_coordinator_reranks_a_file_a_lane_would_be_refused_on(self):
        self.save([item("one", 1), item("two", 1)])
        self.assertEqual(self.run_cmd("take", "one", "--lane", "L1")[0], 1)
        self.assertIn("rank 1 is on 2 items", self.run_cmd("check")[1])


class ConfigTests(RoadmapCase):
    def test_a_project_with_no_roadmap_block_or_an_empty_trunk_is_refused_with_the_fix(self):
        for project, want in (("bare", 'needs a roadmap block in projects.json: {"file"'),
                              ("badtrunk", '"trunk": "<optional ref')):
            with self.subTest(project):
                status, _, err = call("roadmap", "list", "--project", project)
                self.assertEqual(status, 2)
                self.assertIn(want, err)

    def test_a_missing_or_broken_file(self):
        cases = [("missing", None, "no roadmap.json"), ("not json", "{", "is not JSON"),
                 ("wrong shape", "[]", '"items": [...]')]
        for name, text, want in cases:
            with self.subTest(name):
                if text is None:
                    self.file.unlink()
                else:
                    self.file.write_text(text, encoding="utf-8")
                status, _, err = self.run_cmd("list")
                self.assertEqual(status, 2)
                self.assertIn(want, err)


class DisabledLockTests(unittest.TestCase):
    def test_locked_is_a_context_manager_that_releases(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "r.json"
            with roadmap.locked(path):
                self.assertTrue(path.with_name("r.json.lock").exists())
            self.assertFalse(path.with_name("r.json.lock").exists())
            with contextlib.suppress(roadmap.RoadmapError), roadmap.locked(path):
                raise roadmap.RoadmapError("inside")
            self.assertFalse(path.with_name("r.json.lock").exists())


if __name__ == "__main__":
    unittest.main()
