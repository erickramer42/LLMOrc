"""The current release first: a job of the release dispatch.release names, from a roadmap item tagged release:<name>, takes the machine's next free build slot and test place ahead of later work, and a plain run waits behind release runs for RELEASE_AGE_S at most."""

import clean_env  # noqa: F401  # isort: skip
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from agent_tools import build_lock, lane_status, test_lock  # noqa: E402
from tasks import dispatch, dispatch_config, dispatch_env, dispatch_job, dispatch_source, dispatch_state  # noqa: E402
from tasks.dispatch_prepare import prepare  # noqa: E402
from tests.dispatch_fakes import completed, make_config  # noqa: E402

LIVE = 999002
NOW = 100_000.0


def ticket(at_s: float, n: int, release: bool = False, priority: bool = False) -> str:
    """A ticket name of a run that joined the line at `at_s` (epoch seconds)."""
    return f"{'0' if priority else ''}{int(at_s * 1e9)}-{'r-' if release else ''}w{LIVE}-{n}"


AGED = ticket(NOW - test_lock.RELEASE_AGE_S - 60, 1)
OLD = ticket(NOW - 120, 2)
RELEASE = ticket(NOW - 60, 3, release=True)
LATER_RELEASE = ticket(NOW - 30, 4, release=True)
PRIORITY = ticket(NOW - 10, 5, priority=True)
YOUNG = ticket(NOW - 5, 6)


class Line(unittest.TestCase):
    def test_the_order_a_line_serves_its_tickets_in(self):
        cases = [("no release ticket: by name, as before", [YOUNG, AGED, OLD, "junk"], [AGED, OLD, YOUNG, "junk"]),
                 ("a release ticket goes ahead of plain ones that joined before it", [OLD, YOUNG, RELEASE],
                  [RELEASE, OLD, YOUNG]),
                 ("release tickets by the time each joined", [LATER_RELEASE, RELEASE, OLD], [RELEASE, LATER_RELEASE, OLD]),
                 ("a plain ticket past the age bound goes ahead of a later release ticket", [RELEASE, OLD, AGED],
                  [AGED, RELEASE, OLD]),
                 ("a priority ticket stays first, a name that does not parse last", ["junk", RELEASE, PRIORITY, OLD],
                  [PRIORITY, RELEASE, OLD, "junk"])]
        for name, given, want in cases:
            with self.subTest(name):
                self.assertEqual(test_lock.in_line(given, NOW), want)

    def test_a_release_run_writes_a_marked_ticket_in_the_build_and_test_lines_and_is_first_in_each(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            me = test_lock.Who(LIVE, LIVE, "/w/release", 3600.0)
            tests = test_lock.Queue(root, "verify", me, is_alive=lambda pid: True, clock=lambda: NOW, windows=False,
                                    for_release=True)
            slot = build_lock.BuildLock.of(tests)
            for q in (tests, slot.q):
                with self.subTest(q.name):
                    q.queue.mkdir(parents=True)
                    (q.queue / OLD).write_text("/w/plain\n", encoding="utf-8")
                    q.enter(False)
                    self.assertRegex(q.ticket.name, rf"^\d+-r-w{LIVE}-{LIVE}$")
                    self.assertEqual(test_lock.TICKET.match(q.ticket.name).group(3), str(LIVE))
                    self.assertEqual(q.first_ticket(), q.ticket)

    def test_the_reported_line_and_a_trees_place_follow_the_order_the_line_is_served_in(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "verify.queue").mkdir()
            for name, tree in ((OLD, "/w/plain"), (RELEASE, "/w/release")):
                (root / "verify.queue" / name).write_text(f"{tree}\n", encoding="utf-8")
            with mock.patch.object(lane_status.time, "time", return_value=NOW):
                self.assertEqual(lane_status.waiting(root, lambda pid: True), [lane_status.native(t) for t in ("/w/release", "/w/plain")])
                self.assertEqual([lane_status.place(root, t, lambda pid: True) for t in ("/w/release", "/w/plain")], [1, 2])

    def test_the_release_variable_marks_a_run_when_it_names_a_release(self):
        for env, want in (({}, False), ({test_lock.RELEASE_ENV: " "}, False), ({test_lock.RELEASE_ENV: "1.4"}, True)):
            with self.subTest(env=env):
                self.assertIs(test_lock.release_of(env), want)


class Dispatch(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def test_the_config_takes_the_current_release_by_name_and_an_absent_key_names_none(self):
        proj = mock.Mock(github="o/r", coordination=None, owner=None)
        proj.name = "demo"
        base = {"client": "agent", "settings_flag": "--settings", "worktree_root": "trees"}
        for extra, want in (({}, ""), ({"release": "1.4"}, "1.4"), ({"release": "havne-2026_12"}, "havne-2026_12")):
            with self.subTest(extra=extra):
                self.assertEqual(dispatch_config.parse({**base, **extra}, proj, self.root, self.root).release, want)
        for bad in ("", "1 4", "-x", 1.4, ["1.4"]):
            with self.subTest(bad=bad), self.assertRaisesRegex(dispatch_config.DispatchError, "dispatch.release takes"):
                dispatch_config.parse({**base, "release": bad}, proj, self.root, self.root)

    def test_a_roadmap_items_release_tag(self):
        cases = [(["dispatch", "release:1.4"], "1.4"), (["release:1.4", "release:2.0"], "1.4"), (["release:"], None),
                 (["dispatch"], None), (None, None)]
        for tags, want in cases:
            with self.subTest(tags=tags):
                self.assertEqual(dispatch_source.release_of({"tags": tags}), want)

    def test_the_release_tag_rides_from_the_item_to_each_round_and_into_the_job_environment(self):
        row = {"id": "fix-a", "rank": 1, "title": "Fix a", "tags": ["release:1.4"], "size": "S", "detail": "",
               "state": "open", "ready": "sonnet low"}
        with mock.patch.object(dispatch_source.followups, "roadmap_rows", return_value=[row]):
            item = dispatch_source.read("demo").items[0]
        cfg = make_config(self.root, release="1.4")
        first = dispatch._new(cfg, item, [])
        later = dispatch_state.carry(dispatch_state.new_record("fix-a", "task", "t", "sonnet", "low", False, None), first)
        files = dispatch_env.Files(self.root / "s.json", None, self.root / "d.json")
        inherited = {test_lock.RELEASE_ENV: "0.9"}
        cases = [("the current release's job", cfg, later, "1.4"),
                 ("another release's job", cfg, {**later, "release": "1.3"}, None),
                 ("no release named", cfg._replace(release=""), later, None),
                 ("an untagged job", cfg, {k: v for k, v in later.items() if k != "release"}, None)]
        for name, conf, rec, want in cases:
            with self.subTest(name):
                env = dispatch_job.env(conf, "dispatch1", files, inherited, release=dispatch_env.release_of(conf, rec))
                self.assertEqual(env.get(test_lock.RELEASE_ENV), want)

    def test_a_release_jobs_prepare_takes_the_build_slot_as_a_release_run(self):
        cfg = make_config(self.root, release="1.4", prepare=dispatch_config.Prepare(("bash", "seed.sh"), ("build",), 5))
        tree = self.root / "tree"
        tree.mkdir()
        rec = {**dispatch_state.new_record("x", "task", "do x", "sonnet", "high", False, None), "branch": "dispatch/x"}
        cases = [("the current release's job", {"release": "1.4"}, "1.4"), ("another release's job", {"release": "1.3"}, None),
                 ("an untagged job", {}, None)]
        for name, extra, want in cases:
            with self.subTest(name), mock.patch.dict("os.environ", {test_lock.RELEASE_ENV: "0.9"}), \
                    mock.patch("tasks.dispatch_prepare.turn.project_build_lock", return_value=None) as lock:
                prepare(cfg, mock.Mock(), {**rec, **extra}, tree, lambda *a, **k: completed(""))
                environ = lock.call_args.kwargs["environ"]
                self.assertEqual(environ.get(test_lock.RELEASE_ENV), want)
                self.assertIs(test_lock.release_of(environ), want is not None)


if __name__ == "__main__":
    unittest.main()
