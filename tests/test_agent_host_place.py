"""Placement of a step on the registry's hosts, and a second machine added by config alone (ADR-0242 step 2)."""

import clean_env  # noqa: F401  # isort: skip
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from agent_tools import build_slots, host_place, hosts, test_lock, turn, turn_host, turn_overflow  # noqa: E402
from agent_tools.host_place import Outcome, Placement, Step, Target  # noqa: E402
from tests.test_agent_build_lock import _Proj  # noqa: E402
from tests.test_agent_build_slots import SlotCase  # noqa: E402
from tests.test_agent_lanes import LANES, ProjectCase  # noqa: E402
from tests.test_agent_turn import LIVE  # noqa: E402
from tests.test_agent_turn_host import REMOTE, SECTION  # noqa: E402
from tests.test_agent_turn_overflow import ENV, QUEUES  # noqa: E402

IMPLIED = build_slots.Rule("remote", 1, None, 6, {"SYNC_LOCK": "$HOME/havne-turn.lock"}, None, "ssh", "LINUX_HOST", "wsl",
                           "$HOME/src/havne", 10, lock_env="SYNC_LOCK")
LINUX = {"transport": "ssh", "os": "linux", "roles": ["build", "test", "mutation"], "tools": ["qt6"],
         "src": "$HOME/src/{project}", "lock": "$HOME/{project}-turn.lock"}


def filed(**entries) -> dict:
    return {"hosts": entries}


class Files(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        patch = mock.patch.dict(os.environ, {"LLMORCH_PROJECTS_FILE": str(self.dir / "projects.json")})
        patch.start()
        self.addCleanup(patch.stop)
        self.said = []

    def plan(self, steps=None, registry=None):
        (self.dir / "lanes.json").write_text(json.dumps({} if steps is None else {"hosts": {"steps": steps}}), encoding="utf-8")
        if registry is not None:
            (self.dir / "hosts.json").write_text(registry if isinstance(registry, str) else json.dumps(registry),
                                                 encoding="utf-8")
        return SimpleNamespace(source=self.dir / "lanes.json")


class Steps(unittest.TestCase):
    def test_each_bad_steps_block_is_refused_naming_its_key(self):
        cases = [("not an object", ["x"], "hosts is an object with steps"),
                 ("a key beside steps", {"steps": {}, "hosts": {}}, "hosts is an object with steps"),
                 ("steps not an object", {"steps": []}, "hosts.steps is an object keyed by step"),
                 ("no such step", {"steps": {"deploy": {"role": "build"}}}, "has 'deploy', which is no step"),
                 ("an entry not an object", {"steps": {"parity": "build"}}, "steps.parity is an object with role"),
                 ("an unknown key", {"steps": {"parity": {"role": "build", "host": "linux1"}}}, "parity has host"),
                 ("no role", {"steps": {"parity": {"os": ["linux"]}}}, "parity.role is one of build"),
                 ("an unknown os", {"steps": {"parity": {"role": "build", "os": ["bsd"]}}}, "parity.os is a list of windows"),
                 ("a bad tool", {"steps": {"parity": {"role": "build", "tools": ["Qt 6"]}}}, "a tool is a lowercase name"),
                 ("a bad prefer", {"steps": {"parity": {"role": "build", "prefer": "fast"}}}, "parity.prefer is remote")]
        for label, block, says in cases:
            with self.subTest(label), self.assertRaises(hosts.HostsError) as got:
                host_place.steps(block)
            self.assertIn(says, str(got.exception))

    def test_a_step_reads_its_needs_and_prefer_defaults_to_how_the_step_runs_today(self):
        got = host_place.steps({"steps": {"parity": {"role": "build", "os": ["linux"], "tools": ["qt6", "qt6"]},
                                          "verify": {"role": "test"}, "overflow": {"role": "test", "prefer": "remote"},
                                          "tidy": {"role": "tidy"}}})
        self.assertEqual(got, {"parity": Step("build", ("linux",), ("qt6",)), "verify": Step("test", prefer="local"),
                               "overflow": Step("test", prefer="remote"), "tidy": Step("tidy")})
        self.assertEqual(host_place.steps(None), {})


class Targets(Files):
    REGISTRY = filed(desk={"transport": "local", "os": "windows", "roles": ["build"]},
                     linux2={**LINUX, "address_env": "LINUX2_HOST", "connect_timeout_s": 5, "limits": {"max_jobs": 2}},
                     off1={**LINUX, "address_env": "OFF1_HOST", "on": False},
                     win1={**LINUX, "address_env": "WIN1_HOST", "os": "windows"},
                     bare={**LINUX, "address_env": "BARE_HOST", "tools": []},
                     nolock={k: v for k, v in LINUX.items() if k != "lock"} | {"address_env": "NOLOCK_HOST"},
                     tester={**LINUX, "address_env": "TESTER_HOST", "roles": ["test"]})
    STEPS = {"parity": {"role": "build", "os": ["linux"], "tools": ["qt6"]}, "mutation": {"role": "mutation"},
             "overflow": {"role": "test", "os": ["windows"]}}

    def targets(self, step, steps=None, registry=None, implied=IMPLIED):
        plan = self.plan(self.STEPS if steps is None else steps, self.REGISTRY if registry is None else registry)
        got = host_place.rule_targets(step, plan, {"LINUX2_HOST": "u@linux2"}, implied, "wsl", "demo", self.said.append)
        return got, [t.host.name if t.host else f"implied {t.rule.name}" for t in got.targets]

    def test_the_hosts_that_fit_come_in_file_order_then_the_old_keys_host_then_this_machine(self):
        cases = [("parity needs qt6 on linux", "parity", {}, ["linux2", "nolock", "implied remote"]),
                 ("mutation edits the tree in place, so it needs a lock", "mutation", {},
                  ["linux2", "win1", "bare", "implied remote"]),
                 ("a step the block leaves out has the old key's host alone", "verify", {}, ["implied remote"]),
                 ("and none without an old key", "verify", {"implied": None}, []),
                 ("a step that prefers this machine takes no host", "parity",
                  {"steps": {"parity": {"role": "build", "prefer": "local"}}}, []),
                 ("a step on windows drops the linux host of the old key", "parity",
                  {"steps": {"parity": {"role": "build", "os": ["windows"]}}}, ["win1"]),
                 ("a host the file names by the old key's variable takes its place", "parity",
                  {"registry": filed(linux1={**LINUX, "address_env": "LINUX_HOST"}), "steps": {"parity": {"role": "build"}}},
                  ["linux1"]),
                 ("and by its name", "parity",
                  {"registry": filed(remote={**LINUX, "address_env": "R_HOST"}), "steps": {"parity": {"role": "build"}}},
                  ["remote"])]
        for label, step, kwargs, names in cases:
            with self.subTest(label):
                self.assertEqual(self.targets(step, **kwargs)[1], names)
                self.assertEqual(self.said, [])

    def test_a_host_of_the_file_is_reached_through_the_setups_own_variables_with_its_copy_lock_and_places(self):
        placement, _ = self.targets("parity")
        first = placement.targets[0]
        self.assertEqual((placement.here, first.label, first.env["LINUX_HOST"]), ("desk", "linux2", "u@linux2"))
        self.assertEqual(first.rule, build_slots.Rule("linux2", 2, None, 6, {"SYNC_LOCK": "$HOME/demo-turn.lock"}, None,
                                                      "ssh", "LINUX_HOST", "wsl", "$HOME/src/demo", 5, lock_env="SYNC_LOCK"))
        self.assertEqual(placement.targets[-1].rule, IMPLIED)
        alone = host_place.as_rule(hosts.parse_host("linux2", {**LINUX, "address_env": "LINUX2_HOST"}), None, "build", "demo")
        self.assertEqual((alone.host_env, alone.lock_env, alone.host_lock, alone.jobs), ("LINUX2_HOST", host_place.LOCK_ENV,
                                                                                         "$HOME/demo-turn.lock", None))

    def test_a_registry_that_cannot_be_read_is_said_once_and_the_step_runs_as_set_in_lanes_json(self):
        for label, kwargs in (("hosts.json not json", {"registry": "{"}),
                              ("a bad steps block", {"steps": {"parity": {"role": "cook"}}})):
            with self.subTest(label):
                self.said.clear()
                self.assertEqual(self.targets("parity", **kwargs)[1], ["implied remote"])
                self.assertEqual(len(self.said), 1)
                self.assertRegex(self.said[0], r"^host: parity: the registry is not read \(.+\), so the step runs as set")


class Reach(Files):
    """A step that sends to one machine by its address (mirror, backup) takes the first host of the file that fits and
    admits it, with no copy of the tree and no place taken (ADR-0242 step 5)."""
    NAS = {"transport": "ssh", "os": "linux", "roles": ["backup", "mirror"]}
    REGISTRY = filed(desk={"transport": "local", "os": "windows", "roles": ["backup"]},
                     off1={**NAS, "address_env": "OFF1_HOST", "on": False},
                     builder={**LINUX, "address_env": "BUILDER_HOST"},
                     drained={**NAS, "address_env": "DRAINED_HOST"},
                     unset={**NAS, "address_env": "UNSET_HOST"},
                     odd={**NAS, "address_env": "ODD_HOST"},
                     nas1={**NAS, "address_env": "NAS1_HOST"},
                     nas2={**NAS, "address_env": "NAS2_HOST"})
    ENV = {"OFF1_HOST": "u@off1", "BUILDER_HOST": "u@builder", "DRAINED_HOST": "u@drained", "ODD_HOST": "u@odd -oProxy=x",
           "NAS1_HOST": " u@nas1 ", "NAS2_HOST": "u@nas2"}

    def test_the_first_host_that_fits_and_admits_it_in_file_order_is_reached_by_its_variables_address(self):
        (self.dir / "drain-drained").write_text("", encoding="utf-8")
        passed = ("drained: drained", "unset: UNSET_HOST is not set", "odd: ODD_HOST holds no user@host name ssh can take")
        unset = ("nas1: NAS1_HOST is not set", "nas2: NAS2_HOST is not set")
        cases = [("no lanes.json reads the old key", "backup", None, (), None, None),
                 ("a step the block leaves out reads the old key", "backup", {"mirror": {"role": "mirror"}}, (), None, None),
                 ("the first that admits it, after the ones passed over", "backup", {"backup": {"role": "backup"}}, (),
                  ("nas1", "u@nas1", passed), "host: backup on nas1 (" + "; ".join(passed) + ")"),
                 ("none fits", "mirror", {"mirror": {"role": "mirror", "os": ["macos"]}}, (), (None, "", ()),
                  "host: mirror on u@old (no host fits it)"),
                 ("none admits", "backup", {"backup": {"role": "backup"}}, ("NAS1_HOST", "NAS2_HOST"),
                  (None, "", passed + unset), "host: backup on u@old (" + "; ".join(passed + unset) + ")")]
        for label, step, steps, drop, want, line in cases:
            with self.subTest(label):
                lanes = self.plan(steps, self.REGISTRY).source if steps is not None else None
                env = {k: v for k, v in self.ENV.items() if k not in drop}
                got = host_place.reach(step, lanes, env, self.said.append, self.dir)
                self.assertEqual(got if got is None else (got.host and got.host.name, got.address, got.tried), want)
                if line:
                    self.assertEqual(got.line(step, "u@old"), line)
                self.assertEqual((self.said, sorted(p.name for p in self.dir.glob("host-*"))), ([], []))


class ModelServer(Files):
    """A review read goes to the first host of the file, however reached, whose model_url_env holds a server's URL the
    project's routes let it send to, holding one of its places meanwhile (ADR-0242 step 6)."""
    GPU = {"transport": "ssh", "os": "linux", "roles": ["review_read"]}
    REGISTRY = filed(builder={**LINUX, "address_env": "BUILDER_HOST"},
                     bare={**GPU, "address_env": "BARE_HOST"},
                     drained={**GPU, "address_env": "DRAINED_HOST", "model_url_env": "DRAINED_URL"},
                     unset={**GPU, "address_env": "UNSET_HOST", "model_url_env": "UNSET_URL"},
                     odd={**GPU, "address_env": "ODD_HOST", "model_url_env": "ODD_URL"},
                     blocked={**GPU, "address_env": "BLOCKED_HOST", "model_url_env": "BLOCKED_URL"},
                     full={**GPU, "address_env": "FULL_HOST", "model_url_env": "FULL_URL"},
                     desk={"transport": "local", "os": "windows", "roles": ["review_read"], "model_url_env": "DESK_URL"},
                     gpu2={**GPU, "address_env": "GPU2_HOST", "model_url_env": "GPU2_URL"})
    ENV = {"DRAINED_URL": "http://drained:11434/api/chat", "ODD_URL": "gpu-odd:11434/api/chat",
           "BLOCKED_URL": "http://blocked:11434/api/chat", "FULL_URL": "http://full:11434/api/chat",
           "DESK_URL": " http://127.0.0.1:11434/api/chat ", "GPU2_URL": "https://gpu2:8443/v1/chat"}
    PASSED = ("bare: no model_url_env names the variable that holds its model server's URL", "drained: drained",
              "unset: UNSET_URL is not set", "odd: ODD_URL holds no http or https URL with a host",
              "blocked: no route for it", "full: places 1/1 taken")

    def test_the_first_host_whose_server_is_set_routed_and_free_holds_a_place_named_for_the_read(self):
        (self.dir / "drain-drained").write_text("", encoding="utf-8")
        other = host_place.place_lock(hosts.parse_host("full", {**self.GPU, "address_env": "FULL_HOST"}), self.dir, "/w/o", {})
        self.assertTrue(other.take_now(False, "other review", self.said.append))
        self.addCleanup(other.drop)
        review = {"review": {"role": "review_read"}}
        cases = [("no lanes.json reads this machine's server", None, (), None, ["host-full.lock"]),
                 ("a step the block leaves out too", {"tidy": {"role": "tidy"}}, (), None, ["host-full.lock"]),
                 ("the first set, routed and free, after the ones passed over", review, (),
                  ("desk", "http://127.0.0.1:11434/api/chat", self.PASSED), ["host-desk.lock", "host-full.lock"]),
                 ("none left comes here", review, ("DESK_URL", "GPU2_URL"),
                  (None, "", self.PASSED + ("desk: DESK_URL is not set", "gpu2: GPU2_URL is not set")),
                  ["host-full.lock"])]
        for label, steps, drop, want, held in cases:
            with self.subTest(label):
                lanes = self.plan(steps, self.REGISTRY).source if steps is not None else None
                env = {k: v for k, v in self.ENV.items() if k not in drop}
                sent = []

                def refused(url, sent=sent):
                    sent.append(url)
                    return "no route for it" if "blocked" in url else ""

                got = host_place.model_server("review", lanes, env, refused, "demo review 6d4ac2d", "/w/job",
                                              self.said.append, self.dir)
                self.assertEqual(got if got is None else (got.host and got.host.name, got.address, got.tried), want)
                self.assertEqual(sorted(p.name for p in self.dir.glob("host-*.lock")), held)
                self.assertEqual(self.said, [])
                if got is None:
                    continue
                self.assertNotRegex("; ".join(got.tried), r"://|11434")
                self.assertEqual(sent, [u.strip() for k, u in self.ENV.items()
                                        if k in ("BLOCKED_URL", "FULL_URL", "DESK_URL", "GPU2_URL") and k not in drop][:3])
                if got.host is not None:
                    self.assertEqual((got.here, test_lock.file_text(self.dir / "host-desk.lock" / "cmd")),
                                     ("desk", "demo review 6d4ac2d"))
                    got.place.drop()
                else:
                    self.assertIsNone(got.place)


class Serve(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder, self.said, self.tried = Path(tmp.name), [], []

    def serve(self, outcomes, names=("a", "b"), env=None, implied=False, clock=None):
        targets = [Target(hosts.parse_host(n, {**LINUX, "address_env": n.upper()}), None,
                          {n.upper(): f"u@{n}" for n in names} if env is None else env, n) for n in names]
        if implied:
            targets.append(Target(None, IMPLIED, {}))

        def attempt(target):
            self.tried.append(target.name)
            self.held = sorted(p.name for p in self.folder.glob("host-*.lock"))
            self.labels = [test_lock.file_text(p / "cmd") for p in self.folder.glob("host-*.lock")]
            return outcomes.get(target.name, Outcome(why="no answer"))

        placement = Placement("parity", Step("build"), targets, "desk")
        return host_place.serve(placement, attempt, self.said.append, "demo", "/w/job", self.folder,
                                clock or (lambda: 1000.0), lambda top: f"6d4ac2d of {top}")

    def test_the_first_host_that_runs_it_serves_the_step_holding_its_place_meanwhile(self):
        cases = [("the first runs it", {"a": Outcome("ran a")}, "ran a", ["a"]),
                 ("one that cannot take it goes on to the next", {"b": Outcome("ran b")}, "ran b", ["a", "b"]),
                 ("a run lost in mid-run is tried once more", {"a": Outcome(why="quiet", lost=True), "b": Outcome("ran b")},
                  "ran b", ["a", "b"])]
        for label, outcomes, value, tried in cases:
            with self.subTest(label):
                self.tried.clear()
                self.assertEqual(self.serve(outcomes).value, value)
                self.assertEqual((self.tried, self.said), (tried, []))
                self.assertEqual(self.held, [f"host-{tried[-1]}.lock"])
                self.assertEqual(self.labels, ["demo parity 6d4ac2d of /w/job"])
                self.assertEqual(sorted(p.name for p in self.folder.glob("host-*.lock")), [])

    def test_a_step_no_host_runs_comes_here_with_one_line_naming_each_host_and_why(self):
        got = self.serve({"b": Outcome(why="a run on u@b still holds the lock")}, implied=True)
        self.assertEqual((got.value, got.why), (None, "no answer"))
        self.assertEqual(self.said, ["host: parity on desk (a: no answer; b: a run on u@b still holds the lock; "
                                     "remote: no answer)"])

    def test_a_host_lost_in_mid_run_is_marked_down_and_skipped_with_no_try_for_ten_minutes(self):
        self.serve({"a": Outcome(why="quiet", lost=True), "b": Outcome("ran b")})
        self.assertEqual((self.folder / "down-a").read_text(encoding="utf-8"), "1000\n")
        for label, at, tried in (("inside ten minutes", 1599.0, ["b"]), ("after", 1600.0, ["a", "b"])):
            with self.subTest(label):
                self.tried.clear()
                self.said.clear()
                self.serve({}, clock=lambda at=at: at)
                self.assertEqual(self.tried, tried)

    def test_a_second_loss_ends_the_step_red_naming_both_hosts(self):
        with self.assertRaises(host_place.Red) as got:
            self.serve({"a": Outcome(why="u@a went quiet", lost=True), "b": Outcome(why="u@b went quiet", lost=True)})
        self.assertEqual(str(got.exception), "host: parity lost in mid-run twice, so it ends red: a: u@a went quiet; "
                                             "b: u@b went quiet")
        self.assertTrue((self.folder / "down-b").is_file())

    def test_a_host_drained_down_unset_or_with_no_free_place_is_not_tried_and_the_line_says_why(self):
        other = host_place.place_lock(hosts.parse_host("b", {**LINUX, "address_env": "B"}), self.folder, "/w/other", {})
        self.assertTrue(other.take_now(False, "other parity", self.said.append))
        (self.folder / "drain-a").write_text("", encoding="utf-8")
        (self.folder / "down-c").write_text("900\n", encoding="utf-8")
        got = self.serve({}, names=("a", "b", "c", "d"), env={"A": "u@a", "B": "u@b", "C": "u@c"})
        other.drop()
        self.assertEqual((self.tried, got.why), ([], "d: D is not set"))
        self.assertRegex(self.said[-1], r"^host: parity on desk \(a: drained; b: places 1/1 taken; c: down since "
                                        r"\d\d:\d\d, after a run lost there; d: D is not set\)$")


class SecondLaptop(SlotCase, ProjectCase):
    """A second laptop in hosts.json takes the overflow run, and the queue's own laptop does when it is down."""

    def setUp(self):
        ProjectCase.setUp(self)
        self.root = self.dir / "state-dir"
        self.root.mkdir()
        self.said, self.pushed, self.ran = [], [], []
        self.write_lanes(LANES | {"turn": {"queues": QUEUES, "min_free_gb": 7}, "status": {"verify_dir": str(self.root)},
                                  "hosts": {"steps": {"overflow": {"role": "test", "os": ["windows"]}}}})
        (self.dir / "hosts.json").write_text(json.dumps(filed(laptop2={
            "transport": "ssh", "address_env": "LAP2", "os": "windows", "roles": ["test"], "src": "D:/src/{project}"})),
            encoding="utf-8")
        patch = mock.patch("agent_tools.host_place.places_dir", return_value=self.dir / "hosts")
        patch.start()
        self.addCleanup(patch.stop)

    def serve(self, down=(), lost=()):
        _, plan = turn.load(_Proj(self.dir), None)
        slot = self.slot(plan.rule, "/w/job", floor=7.0, free_gb=lambda: 3.0)
        q = test_lock.Queue(self.root, "verify", slot.q.me, is_alive=slot.q.is_alive, sleep=slot.q.sleep, table=lambda: None)

        def run_process(argv, cwd, env):
            if argv[3] == "push":
                self.pushed.append(argv[5])
            return 0, ""

        def run(argv, out=None, timeout=None):
            where = argv[-2]
            if argv[-1] == "true":
                return 255 if where in down else 0
            self.ran.append(where)
            return 255 if where in lost else 0

        with mock.patch("agent_tools.turn_overflow.turn.main_tree", return_value="/w/main"), \
                mock.patch("agent_tools.turn_overflow.tempfile.gettempdir", return_value=str(self.dir)):
            return turn_overflow.serve(_Proj(self.dir), q, plan, "split", ["--changed"], "/w/job", "dispatch/x",
                                       {**ENV, "LAP2": "u@laptop2"}, slot, self.said.append, run_process,
                                       lambda top, base: ["core/a.cpp"], run)

    def test_the_second_laptop_runs_it_and_the_first_takes_it_when_the_second_is_down(self):
        cases = [("the second laptop is up", (), ["ssh://u@laptop2/D:/src/demo"], ["on laptop2: --changed"]),
                 ("it is down", ("u@laptop2",), ["ssh://u@laptop/C:/src/havne"], ["on the laptop: --changed"])]
        for label, down, pushed, steps in cases:
            with self.subTest(label):
                self.said.clear(), self.pushed.clear()
                run = self.serve(down)
                self.assertEqual((run.rc, run.steps, self.pushed), (0, steps, pushed))
                self.assertFalse(any(s.startswith("host:") for s in self.said))
                self.assertEqual(sorted(p.name for p in (self.dir / "hosts").glob("host-*.lock*")), [])

    def test_with_both_down_the_run_stays_here_after_the_host_line(self):
        self.assertIsNone(self.serve(("u@laptop2", "u@laptop")))
        self.assertRegex(self.said[-2], r"^host: overflow on this machine \(laptop2: u@laptop2 did not answer over ssh "
                                        r"within 10 s, so it is taken as off; laptop: u@laptop did not answer")
        self.assertTrue(self.said[-1].startswith("turn: this run stays on the build lock: u@laptop did not answer"))

    def test_a_run_lost_on_the_second_goes_to_the_first_which_a_second_loss_ends_red(self):
        run = self.serve(lost=("u@laptop2",))
        self.assertEqual((run.rc, run.steps, self.ran), (0, ["on the laptop: --changed"], ["u@laptop2", "u@laptop"]))
        self.assertTrue((self.dir / "hosts" / "down-laptop2").is_file())
        (self.dir / "hosts" / "down-laptop2").unlink()
        self.ran.clear()
        run = self.serve(lost=("u@laptop2", "u@laptop"))
        self.assertEqual(run.rc, 1)
        self.assertIn("lost in mid-run twice, so it ends red: laptop2: u@laptop2 went quiet", run.steps[0])


class SecondLinuxHost(SlotCase, ProjectCase):
    """A second Linux host in hosts.json builds and tests a split run, and the ssh slot's host does when it is down."""

    def setUp(self):
        ProjectCase.setUp(self)
        self.root = self.dir / "state-dir"
        self.root.mkdir()
        self.said, self.synced = [], []
        queue = {"slot": "wsl", "build": ["b"], "test": ["t"], "host": {**SECTION, "local_tests": [], "list": ""}}
        self.write_lanes(LANES | {"turn": {"queues": {"linux": queue}, "slots": {"remote": REMOTE}},
                                  "status": {"verify_dir": str(self.root)},
                                  "hosts": {"steps": {"verify": {"role": "test", "os": ["linux"]}}}})
        (self.dir / "hosts.json").write_text(json.dumps(filed(linux2={**LINUX, "address_env": "LINUX2_HOST"})),
                                             encoding="utf-8")
        self.place(name="build-wsl.lock", winpid=LIVE)
        patch = mock.patch("agent_tools.host_place.places_dir", return_value=self.dir / "hosts")
        patch.start()
        self.addCleanup(patch.stop)

    def serve(self, down=()):
        _, plan = turn.load(_Proj(self.dir), "linux")
        slot = self.slot(plan.rule, "/w/job")
        q = test_lock.Queue(self.root, "linux", slot.q.me, is_alive=slot.q.is_alive, sleep=slot.q.sleep, table=lambda: None)

        def sync_run(argv, cwd, senv, timeout):
            self.synced.append({k: senv[k] for k in ("LINUX_HOST", "WSL_SRC", "SYNC_LOCK")})
            return 0, ""

        def run(argv, out=None, timeout=None, given=None):
            if out is not None:
                out.write(b"ok\n")
            return 255 if argv[-1] == "true" and argv[-2] in down else 0

        with mock.patch("agent_tools.turn_host.turn.main_tree", return_value="/w/main"):
            return turn_host.serve(_Proj(self.dir), q, plan, "split", ["-R", "Qml"], "/w/job", "dispatch/x",
                                   {"LINUX_HOST": "u@h", "LINUX2_HOST": "u@h2"}, slot, self.said.append, run, sync_run,
                                   lambda text: None)

    def test_the_second_host_builds_and_tests_it_through_the_setups_own_copy_and_the_first_when_it_is_down(self):
        cases = [("the second host is up", (), {"LINUX_HOST": "u@h2", "WSL_SRC": "$HOME/src/demo",
                                                 "SYNC_LOCK": "$HOME/demo-turn.lock"}, "linux2 build lock"),
                 ("it is down", ("u@h2",), {"LINUX_HOST": "u@h", "WSL_SRC": "$HOME/src/havne",
                                            "SYNC_LOCK": "$HOME/havne-turn.lock"}, "remote build lock")]
        for label, down, synced, label_ in cases:
            with self.subTest(label):
                self.said.clear(), self.synced.clear()
                run = self.serve(down)
                self.assertEqual((run.rc, self.synced), (0, [synced]))
                self.assertEqual(self.said[-1], f"turn: the wsl build lock had no free place: this run was built and "
                                                f"tested on the {label_}'s host")

    def test_with_both_down_the_run_goes_back_after_the_host_line(self):
        self.assertIsNone(self.serve(("u@h2", "u@h")))
        self.assertRegex(self.said[-2], r"^host: verify on this machine \(linux2: u@h2 did not answer .+; remote: u@h did")
        self.assertRegex(self.said[-1], r"^turn: u@h did not answer .+: this run goes back to the wsl build lock$")


if __name__ == "__main__":
    unittest.main()
