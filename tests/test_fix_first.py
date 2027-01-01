"""Fix rounds first: with dispatch.fix_first on, a dispatcher job's fix round takes the machine's next free build slot and test place ahead of waiting new work, after the current release's runs, a run waiting RELEASE_AGE_S at most behind ranked ones, and the wait line says why a place changed."""

import clean_env  # noqa: F401  # isort: skip
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from agent_tools import build_lock, test_lock  # noqa: E402
from tasks import dispatch_config, dispatch_env, dispatch_job, dispatch_state  # noqa: E402
from tasks.dispatch_prepare import prepare  # noqa: E402
from tests.dispatch_fakes import completed, make_config  # noqa: E402

LIVE = 999003
NOW = 100_000.0


def ticket(at_s: float, n: int, mark: str = "") -> str:
    """A ticket name of a run that joined the line at `at_s` (epoch seconds), `mark` `r-` or `f-`."""
    return f"{int(at_s * 1e9)}-{mark}w{LIVE}-{n}"


AGED = ticket(NOW - test_lock.RELEASE_AGE_S - 60, 1)
OLD = ticket(NOW - 120, 2)
FIX = ticket(NOW - 60, 3, "f-")
RELEASE = ticket(NOW - 50, 4, "r-")
LATER_FIX = ticket(NOW - 30, 5, "f-")
YOUNG = ticket(NOW - 5, 6)
AGED_FIX = ticket(NOW - test_lock.RELEASE_AGE_S - 30, 7, "f-")
SHELL = f"{int((NOW - 100) * 1e9)}-4242"
OLDER_VERSION = f"{int((NOW - 90) * 1e9)}-w{LIVE}-8"


class Line(unittest.TestCase):
    def test_the_order_a_line_serves_fix_round_tickets_in(self):
        cases = [("a fix round goes ahead of new work that joined before it", [OLD, YOUNG, FIX], [FIX, OLD, YOUNG]),
                 ("fix rounds by the time each joined", [LATER_FIX, OLD, FIX], [FIX, LATER_FIX, OLD]),
                 ("a release run goes ahead of a fix round that joined before it", [FIX, OLD, RELEASE],
                  [RELEASE, FIX, OLD]),
                 ("new work past the age bound goes ahead of a later fix round and release run", [FIX, RELEASE, AGED],
                  [AGED, RELEASE, FIX]),
                 ("a fix round past the age bound ranks with release runs by the time it joined", [RELEASE, AGED_FIX],
                  [AGED_FIX, RELEASE]),
                 ("a shell script's or an older version's ticket, with no mark, reads as new work",
                  [OLDER_VERSION, SHELL, LATER_FIX], [LATER_FIX, SHELL, OLDER_VERSION])]
        for name, given, want in cases:
            with self.subTest(name):
                self.assertEqual(test_lock.in_line(given, NOW), want)

    def test_the_setting_on_puts_a_fix_rounds_build_and_test_tickets_first_and_off_leaves_arrival_order(self):
        cases = [("on: a fix round", True, "fix", rf"^\d+-f-w{LIVE}-{LIVE}$", True),
                 ("off: a fix round", False, "fix", rf"^\d+-w{LIVE}-{LIVE}$", False),
                 ("on: new work", True, "task", rf"^\d+-w{LIVE}-{LIVE}$", False)]
        for name, on, kind, pattern, first in cases:
            with self.subTest(name), tempfile.TemporaryDirectory() as tmp:
                rec = dispatch_state.new_record("x", kind, "do x", "sonnet", "high", False, None, rnd=1)
                env = dispatch_env.line_env(make_config(Path(tmp), fix_first=on), rec)
                me = test_lock.Who(LIVE, LIVE, "/w/fix", 3600.0)
                tests = test_lock.Queue(Path(tmp), "verify", me, is_alive=lambda pid: True, windows=False,
                                        **test_lock.line_of(env))
                for q in (tests, build_lock.BuildLock.of(tests).q):
                    q.queue.mkdir(parents=True)
                    (q.queue / ticket(time.time() - 120, 2)).write_text("/w/plain\n", encoding="utf-8")
                    q.enter(False)
                    self.assertRegex(q.ticket.name, pattern)
                    self.assertEqual(test_lock.TICKET.match(q.ticket.name).group(3), str(LIVE))
                    self.assertIs(q.first_ticket() == q.ticket, first, q.name)

    def test_the_wait_line_says_why_a_place_changed(self):
        cases = [("new work passed by a later fix round", [OLD, FIX], OLD,
                  "place 2: 1 fix round that joined later goes first"),
                 ("the fix round that passed it", [OLD, FIX], FIX, "place 1: ahead of 1 earlier run as a fix round"),
                 ("a fix round passed by a later release run", [OLD, FIX, RELEASE], FIX,
                  "place 2: 1 release run that joined later goes first; ahead of 1 earlier run as a fix round"),
                 ("new work passed by both kinds", [OLD, FIX, RELEASE, LATER_FIX], OLD,
                  "place 4: 1 release run and 2 fix rounds that joined later go first"),
                 ("new work the age bound kept in place", [AGED, FIX], AGED,
                  "place 1: waited 30 minutes, so the later runs ranked ahead of its kind no longer go first"),
                 ("no ranked ticket in line", [OLD, YOUNG], YOUNG, ""),
                 ("a place that did not change", [FIX, YOUNG], FIX, "")]
        for name, names, mine, want in cases:
            with self.subTest(name):
                self.assertEqual(test_lock.place_why(names, mine, NOW), want)
        with tempfile.TemporaryDirectory() as tmp:
            q = test_lock.Queue(Path(tmp), "verify", test_lock.Who(2, 2, "/w/plain", 3600.0), clock=lambda: NOW)
            q.queue.mkdir(parents=True)
            for name in (OLD, FIX):
                (q.queue / name).write_text("/w/x\n", encoding="utf-8")
            q.ticket = q.queue / OLD
            self.assertEqual(q.waiting_text(False), "2 in line, held by nobody; place 2: 1 fix round that joined later goes first")


class Dispatch(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def test_the_config_switch_is_off_by_default(self):
        proj = mock.Mock(github="o/r", coordination=None, owner=None)
        proj.name = "demo"
        base = {"client": "agent", "settings_flag": "--settings", "worktree_root": "trees"}
        for extra, want in (({}, False), ({"fix_first": True}, True), ({"fix_first": False}, False)):
            with self.subTest(extra=extra):
                self.assertIs(dispatch_config.parse({**base, **extra}, proj, self.root, self.root).fix_first, want)
        with self.assertRaisesRegex(dispatch_config.DispatchError, "dispatch.fix_first takes"):
            dispatch_config.parse({**base, "fix_first": "yes"}, proj, self.root, self.root)

    def test_a_fix_rounds_job_and_prepare_environments_carry_the_fix_variable(self):
        fix = {**dispatch_state.new_record("x", "fix", "fix x", "sonnet", "high", False, None, rnd=2), "branch": "dispatch/x"}
        task = {**fix, "kind": "task", "round": 0}
        files = dispatch_env.Files(self.root / "s.json", None, self.root / "d.json")
        prep = dispatch_config.Prepare(("bash", "seed.sh"), ("build",), 5)
        tree = self.root / "tree"
        tree.mkdir()
        cases = [("on: a fix round", True, "", fix, "2", False),
                 ("off: a fix round", False, "", fix, None, False),
                 ("on: new work", True, "", task, None, False),
                 ("on: a fix round of the current release runs as a release run", True, "1.4", {**fix, "release": "1.4"}, "2", True)]
        inherited = {test_lock.FIX_ENV: "9", test_lock.RELEASE_ENV: "0.9"}
        for index, (name, on, release, rec, want, as_release) in enumerate(cases):
            cfg = make_config(self.root, fix_first=on, release=release, prepare=prep)
            with self.subTest(name):
                env = dispatch_job.env(cfg, "dispatch1", files, inherited, release=dispatch_env.release_of(cfg, rec),
                                       fix_round=dispatch_env.line_env(cfg, rec).get(test_lock.FIX_ENV, ""))
                with mock.patch.dict("os.environ", inherited), \
                        mock.patch("tasks.dispatch_prepare.turn.project_build_lock", return_value=None) as lock:
                    prepare(cfg, mock.Mock(), rec, tree, lambda *a, **k: completed(""))
                for side, environ in enumerate((env, lock.call_args.kwargs["environ"])):
                    self.assertEqual(environ.get(test_lock.FIX_ENV), want)
                    q = test_lock.Queue(self.root / f"line{index}-{side}", "verify", test_lock.Who(LIVE, LIVE, "/w", 1.0),
                                        **test_lock.line_of(environ))
                    q.enter(False)
                    mark = "r-" if as_release else "f-" if want else ""
                    self.assertRegex(q.ticket.name, rf"^\d+-{mark}w{LIVE}-{LIVE}$")


if __name__ == "__main__":
    unittest.main()
