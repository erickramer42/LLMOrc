"""Admission before a start: a line short of the project's ask or claimed by an open pull request waits, a dated line the trunk took is stale, and a wait on an item that will not merge says so."""

import clean_env  # noqa: F401  # isort: skip
import json
import sys
import tempfile
import unittest
from datetime import date
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from agent_tools.followups import Commit  # noqa: E402
from tasks import (  # noqa: E402
    dispatch,
    dispatch_admit,
    dispatch_config,
    dispatch_fill_holds,
    dispatch_hub,
    dispatch_queue,
    dispatch_state,
)
from tests.dispatch_fakes import FakeHub, completed, make_config, raw_pull  # noqa: E402

TODAY = date(2026, 12, 23)
LIMITS = {"common": 2, "ignore_files": ["README.md"], "max_days": 60}
BOUND = "- Bound the read in parse_frame (core/src/a.cpp:10), seen 12-20 [ready: sonnet low slug=bound]"
CACHE = "- Cache the index [ready: sonnet low slug=cache]"


def item(line: str) -> dispatch_queue.Item:
    found, problem = dispatch_queue.parse_line(1, line)
    assert found is not None, problem
    return found


def commit(day: date, files=("core/src/a.cpp",), changed="bound parse_frame", sha="abc1234", pr=437) -> Commit:
    return Commit(sha, day, f"fix(core): bound the read (#{pr})", "", list(files), changed, pr)


def record(item_id: str, state: str) -> dict:
    rec = dispatch_state.new_record(item_id, "task", item_id, "sonnet", "low", False, None)
    rec.update(state=state)
    return rec


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.cfg = make_config(Path(self.tmp.name))
        self.lines = [BOUND, CACHE]
        for patch in (mock.patch("tasks.dispatch.lines_of", side_effect=lambda cfg: self.lines),
                      mock.patch("tasks.stop_writes.reason", return_value=None)):
            patch.start()
            self.addCleanup(patch.stop)
        self.said, self.sent, self.reads = [], [], []

    def admission(self, hub=None, commits=()):
        def read(cfg, since):
            self.reads.append(since)
            return list(commits), "f" * 40
        return dispatch_admit.Admission(self.cfg, hub, read, TODAY, LIMITS)

    def fill(self, admission, dry=False):
        return dispatch.fill(self.cfg, self.said.append, dry, popen=mock.Mock(side_effect=lambda *a, **k: SimpleNamespace(pid=101)),
                             run=lambda cmd, **kw: completed(), free=lambda: 64.0,
                             notify=lambda key, text: self.sent.append(text) or text, admission=admission)

    def states(self):
        return {r["item"]: r["state"] for r in dispatch_state.read_all(self.cfg.state_dir)}


class Shape(Base):
    def test_a_line_short_of_the_admission_block_waits_with_the_fix_and_a_project_with_no_block_asks_nothing(self):
        plain, sized = "- Cache it [ready: sonnet low]", "- Cache it. Done when: the index test passes [ready: sonnet low size=s-m]"
        cases = [({}, plain, None),
                 ({"done_when": True}, plain, "no 'Done when: <text>'"),
                 ({"done_when": True}, sized, None),
                 ({"max_size": "M"}, plain, "no size, add size=<S|S-M|M>"),
                 ({"max_size": "M"}, sized, None),
                 ({"max_size": "S"}, sized, "size S-M is over max_size S"),
                 ({"max_size": "M"}, "- Rework it [ready: opus high size=L]", "size L is over max_size M, split the line or give it to a lane")]
        for block, line, want in cases:
            with self.subTest(block=block, line=line):
                got = dispatch_admit.shape(make_config(Path(self.tmp.name), **block), item(line))
                self.assertEqual(got, None) if want is None else self.assertIn(want, got)

    def test_the_tag_takes_one_size_of_the_list_and_names_the_list_for_another(self):
        self.assertEqual(item("- Cache it [ready: sonnet low size=m-l]").size, "M-L")
        self.assertIsNone(item("- Cache it [ready: sonnet low]").size)
        for bad in ("size=XL", "size=S size=M", "size"):
            with self.subTest(bad):
                found, problem = dispatch_queue.parse_line(1, f"- Cache it [ready: sonnet low {bad}]")
                self.assertIsNone(found)
                self.assertIn("size=<S|S-M|M|M-L|L>", problem.fix)

    def test_a_held_line_starts_nothing_gives_its_slot_to_the_next_and_frees_no_scheduled_run(self):
        self.cfg = make_config(Path(self.tmp.name), max_size="M", max_jobs=1)
        self.lines = ["- Rework the bus [ready: opus high slug=bus size=L]", "- Cache the index [ready: sonnet low slug=cache size=S]"]
        self.assertEqual(self.fill(self.admission()), 1)
        self.assertEqual(self.states(), {"cache": "running"})
        self.assertIn("bus: opus high size=L -> blocked: not admitted: size L is over max_size M, split the line or give it to a lane", self.said)
        self.lines = self.lines[:1]
        self.assertFalse(dispatch.slot_free(make_config(Path(self.tmp.name) / "other", max_size="M")))
        self.assertTrue(dispatch.slot_free(make_config(Path(self.tmp.name) / "other")))

    def test_the_config_takes_the_admission_block_and_names_its_keys_for_a_bad_one(self):
        proj = mock.Mock(github="o/r", coordination=None, owner=None)
        proj.name = "demo"
        base, root = {"client": "agent", "settings_flag": "--settings", "worktree_root": "trees"}, Path(self.tmp.name)
        for block, want in ((None, (False, None)), ({}, (False, None)), ({"done_when": True}, (True, None)),
                            ({"done_when": True, "max_size": "S-M"}, (True, "S-M"))):
            got = dispatch_config.parse({**base, **({} if block is None else {"admission": block})}, proj, root, root)
            self.assertEqual((got.done_when, got.max_size), want)
        for bad in ({"max_size": "XL"}, {"done_when": "yes"}, {"size": "M"}, ["M"]):
            with self.subTest(bad=bad), self.assertRaisesRegex(dispatch_config.DispatchError, "admission takes \"done_when\": true"):
                dispatch_config.parse({**base, "admission": bad}, proj, root, root)


class Claimed(Base):
    def test_an_open_pull_request_on_a_file_the_line_names_holds_the_item_and_the_next_one_starts(self):
        hub = FakeHub(raw_pull(9, files=("core/src/a.cpp", "docs/x.md"), branch="lane/bound"))
        self.assertEqual(self.fill(self.admission(hub)), 1)
        self.assertEqual(self.states(), {"cache": "running"})
        self.assertIn("bound: sonnet low -> blocked: waits for #9 (lane/bound): it changes core/src/a.cpp, which the line names", self.said)
        self.assertEqual(hub.calls.count("open pulls"), 1)

    def test_the_plan_command_reads_github_and_names_the_claim(self):
        hub = FakeHub(raw_pull(9, files=("core/src/a.cpp",), branch="lane/bound"))
        with mock.patch.dict("os.environ", {}), mock.patch.object(dispatch.dispatch_config, "load", return_value=self.cfg), \
                mock.patch.object(dispatch, "Hub", return_value=hub), mock.patch.object(dispatch.dispatch_job, "free_gb", return_value=64.0):
            self.assertEqual(dispatch.command(SimpleNamespace(action="plan", project="demo"), self.said.append), 0)
        self.assertIn("bound: sonnet low -> blocked: waits for #9 (lane/bound): it changes core/src/a.cpp, which the line names", self.said)
        self.assertIn("cache: sonnet low -> starts", self.said)

    def test_the_file_overlap_wait_still_holds_an_item_whose_area_has_room(self):
        hub = FakeHub(raw_pull(9, files=("core/src/a.cpp",), branch="lane/other"))
        mine = dispatch_queue.parse(["- Bound the read in parse_frame (core/src/a.cpp:10), seen 12-20 [ready: sonnet low area=x slug=bound]",
                                     "- Cache the index [ready: sonnet low area=x slug=cache]"])[0]
        open_job = {"item": "old", "state": "armed", "pr": 9, "area": "x", "runner_pid": None, "round": 0}
        for per_area, want in ((1, ["area x has a job running or an open pull request"] * 2),
                               (2, ["waits for #9 (lane/other): it changes core/src/a.cpp, which the line names", None])):
            with self.subTest(per_area=per_area):
                entries, _ = dispatch_queue.plan(mine, [open_job], 4, 4, admit=self.admission(hub).hold, per_area=per_area)
                self.assertEqual([e.blocker for e in entries], want)

    def test_a_running_job_and_an_item_started_in_the_same_fill_hold_the_items_naming_their_file(self):
        a_cpp = "- Bound the read in parse_frame (core/src/a.cpp:10), seen 12-20 [ready: sonnet low area=x slug={}]"
        b_cpp = "- Bound the read in parse_frame (core/src/b.cpp:10), seen 12-20 [ready: sonnet low area=x slug={}]"
        waits = "waits for {}, which runs or starts in this fill: its line names core/src/a.cpp, which this line names".format
        old = "area x has a job running or an open pull request"
        running = dict(item="old", state="running", pr=None, area="x", runner_pid=1, round=0, text=a_cpp.format("old"))
        cases = [("running job", [a_cpp.format("one")], [running], 2, [waits("old")]),
                 ("running job, per_area 1", [a_cpp.format("one")], [running], 1, [old]),
                 ("same fill", [a_cpp.format("one"), a_cpp.format("two")], [], 2, [None, waits("one")]),
                 ("same fill, per_area 1", [a_cpp.format("one"), a_cpp.format("two")], [], 1, [None, old]),
                 ("other file", [a_cpp.format("one"), b_cpp.format("two")], [], 2, [None, None]),
                 ("running job, other file", [b_cpp.format("one")], [running], 2, [None])]
        for name, lines, records, per_area, want in cases:
            with self.subTest(name):
                entries, _ = dispatch_queue.plan(dispatch_queue.parse(lines)[0], records, 4, 4, admit=self.admission(FakeHub()).hold, per_area=per_area)
                self.assertEqual([e.blocker for e in entries], want)

    def test_the_file_overlap_wait_holds_in_the_area_with_its_own_number_only(self):
        hub = FakeHub(raw_pull(9, files=("core/src/a.cpp",), branch="lane/other"))
        mine = dispatch_queue.parse(["- Bound the read in parse_frame (core/src/a.cpp:10), seen 12-20 [ready: sonnet low area=x slug=bound]",
                                     "- Cache the index [ready: sonnet low area=x slug=cache]"])[0]
        open_job = {"item": "old", "state": "armed", "pr": 9, "area": "x", "runner_pid": None, "round": 0}
        for per_area, want in (({"default": 1}, ["area x has a job running or an open pull request"] * 2),
                               ({"default": 1, "x": 2}, ["waits for #9 (lane/other): it changes core/src/a.cpp, which the line names", None]),
                               ({"default": 2, "x": 1}, ["area x has a job running or an open pull request"] * 2)):
            with self.subTest(per_area=per_area):
                entries, _ = dispatch_queue.plan(mine, [open_job], 4, 4, admit=self.admission(hub).hold, per_area=per_area)
                self.assertEqual([e.blocker for e in entries], want)

    def test_the_config_takes_per_area_as_a_number_or_an_object_per_area(self):
        proj = mock.Mock(github="o/r", coordination=None, owner=None)
        proj.name = "demo"
        base, root = {"client": "agent", "settings_flag": "--settings", "worktree_root": "trees"}, Path(self.tmp.name)
        cases = [({"per_area": {"default": 1, "core": 2}}, 1, {"default": 1, "core": 2}),
                 ({"per_area": {"core": 3}}, 1, {"default": 1, "core": 3}),
                 ({"per_area": {"default": 2, "core": 1, "ui-x": 4}}, 2, {"default": 2, "core": 1, "ui-x": 4}),
                 ({"per_area": {}}, 1, {"default": 1}),
                 ({"per_area": 2}, 2, {"default": 2}),
                 ({}, 1, {"default": 1})]
        for extra, default, want in cases:
            with self.subTest(extra=extra):
                cfg = dispatch_config.parse({**base, **extra}, proj, root, root)
                self.assertEqual((cfg.per_area, cfg.areas()), (default, want))
        for bad in ({"core": 0}, {"core": "2"}, {"core": True}, {"Core": 2}, {"default": 0}, {"a b": 2}, {"core": 1.5}):
            with self.subTest(bad=bad), self.assertRaisesRegex(dispatch_config.DispatchError, "dispatch.per_area takes a whole number"):
                dispatch_config.parse({**base, "per_area": bad}, proj, root, root)

    def test_the_config_takes_per_area_as_a_whole_number(self):
        proj = mock.Mock(github="o/r", coordination=None, owner=None)
        proj.name = "demo"
        base, root = {"client": "agent", "settings_flag": "--settings", "worktree_root": "trees"}, Path(self.tmp.name)
        self.assertEqual(dispatch_config.parse(base, proj, root, root).per_area, 1)
        self.assertEqual(dispatch_config.parse({**base, "per_area": 2}, proj, root, root).per_area, 2)
        for bad in (0, "2", True):
            with self.subTest(bad=bad), self.assertRaisesRegex(dispatch_config.DispatchError, "dispatch.per_area takes a whole number"):
                dispatch_config.parse({**base, "per_area": bad}, proj, root, root)

    def test_what_counts_as_a_claim(self):
        bare = "- Bound the read in a.cpp [ready: sonnet low slug=bound]"
        cases = [(BOUND, raw_pull(9, files=("core/src/a.cpp",), branch="lane/x"), "waits for #9 (lane/x)"),
                 (bare, raw_pull(9, files=("core/src/a.cpp",), branch="lane/x"), "it changes a.cpp"),
                 (BOUND, raw_pull(9, files=("core/src/a.cpp",), branch="dispatch/bound"), None),
                 (BOUND, raw_pull(9, files=("core/src/a.cpp",), branch="lane/x", state="MERGED"), None),
                 (BOUND, raw_pull(9, files=("core/src/b.cpp", "other/a.cpp.in"), branch="lane/x"), None),
                 ("- Trim README.md [ready: sonnet low slug=trim]", raw_pull(9, files=("README.md",), branch="lane/x"), None)]
        for line, pull, want in cases:
            with self.subTest(line=line, branch=pull["headRefName"], files=pull["files"]):
                got = self.admission(FakeHub(pull)).claimed(item(line))
                self.assertEqual(got, None) if want is None else self.assertIn(want, got)

    def test_github_is_read_only_for_a_line_that_names_a_file_and_an_unreadable_answer_holds_it_after_one_read(self):
        hub = FakeHub(raw_pull(9))
        self.assertIsNone(self.admission(hub).hold(item(CACHE)))
        self.assertEqual(hub.calls, [])
        hub.down = True
        admission = self.admission(hub)
        for line in (BOUND, "- Trim core/src/b.cpp [ready: sonnet low slug=trim]"):
            self.assertIn("the open pull requests could not be read (network down)", admission.hold(item(line)))
        self.assertEqual(hub.calls, ["open pulls"])
        self.assertIsNone(self.admission(None).hold(item(BOUND)))

    def test_the_hub_lists_each_open_pull_request_with_its_branch_and_files(self):
        raw = [{"number": 9, "headRefName": "lane/x", "files": [{"path": "a.py"}, {"path": "b/c.py"}], "changedFiles": 2},
               {"number": 4, "headRefName": "y", "files": [], "changedFiles": 0}]
        run = mock.Mock(return_value=completed(json.dumps(raw)))
        self.assertEqual(dispatch_hub.Hub("o/demo", run=run).open_pulls(),
                         [{"number": 9, "branch": "lane/x", "files": ["a.py", "b/c.py"]}, {"number": 4, "branch": "y", "files": []}])
        self.assertIn("open", run.call_args.args[0])
        for bad in ("not json", json.dumps([{"headRefName": "x"}])):
            with self.subTest(bad), self.assertRaises(dispatch_hub.HubError):
                dispatch_hub.Hub("o/demo", run=mock.Mock(return_value=completed(bad))).open_pulls()

    def test_a_fill_beside_a_pull_request_of_over_100_files_is_admitted_when_no_path_overlaps_and_held_when_one_does_or_the_list_is_short(self):
        def hub(last, rest):
            """One open pull request of 101 files, the 101st `last`, which gh's list does not show; the files read gives `rest` of them."""
            paths = [f"src/f{i}.py" for i in range(100)] + [last]

            def run(argv, **kw):
                if argv[1] == "api":
                    return completed("".join(json.dumps(p) + "\n" for p in paths[:rest]))
                return completed(json.dumps([{"number": 9, "headRefName": "lane/x", "changedFiles": 101,
                                              "files": [{"path": p} for p in paths[:100]]}]))
            return dispatch_hub.Hub("o/demo", run=mock.Mock(side_effect=run))
        for name, last, rest, want in (("no overlap", "docs/z.md", 101, None),
                                       ("the 101st file overlaps", "core/src/a.cpp", 101, "waits for #9 (lane/x)"),
                                       ("a short read", "docs/z.md", 100, "the open pull requests could not be read (gh api pulls/9/files: "
                                                                          "100 of 101 changed files listed")):
            with self.subTest(name):
                got = self.admission(hub(last, rest)).hold(item(BOUND))
                self.assertEqual(got, None) if want is None else self.assertIn(want, got)

    def test_admission_reads_only_pull_requests_into_the_trunk_so_a_release_pull_request_cannot_block_it(self):
        run = mock.Mock(return_value=completed("[]"))
        self.assertIsNone(self.admission(dispatch_hub.Hub("o/demo", run=run)).claimed(item(BOUND)))
        argv = run.call_args.args[0]
        self.assertEqual(argv[argv.index("--base") + 1], self.cfg.trunk)


class Landed(Base):
    def test_a_dated_line_the_trunk_took_since_is_stale_with_the_commit_told_once_and_never_started(self):
        admission = self.admission(commits=[commit(date(2026, 12, 21))])
        self.assertEqual(self.fill(admission, dry=True), 0)
        self.assertTrue(any(s.startswith("would skip bound: stale, likely landed on main as abc1234 (#437)") for s in self.said), self.said)
        self.assertEqual(self.states(), {})
        self.assertEqual(self.fill(admission), 1)
        by_item = {r["item"]: r for r in dispatch_state.read_all(self.cfg.state_dir)}
        self.assertEqual({k: r["state"] for k, r in by_item.items()}, {"bound": "stale", "cache": "running"})
        self.assertEqual(by_item["bound"]["note"], "likely landed on main as abc1234 (#437), which touches core/src/a.cpp and names "
                         "parse_frame after the line's date 2026-12-20 (a line that still holds takes a new slug and today's date)")
        self.assertEqual(self.sent, [f"bound not started, stale: {by_item['bound']['note']}; drop its line from the roadmap"])
        with mock.patch("agent_tools.lane_status.alive", return_value=True):
            self.assertEqual(self.fill(admission), 0)
        self.assertEqual(len(self.sent), 1)
        self.assertEqual(len(self.reads), 1)

    def test_what_counts_as_landed(self):
        undated = "- Bound the read in parse_frame (core/src/a.cpp:10) [ready: sonnet low slug=bound]"
        cases = [("after the date", BOUND, [commit(date(2026, 12, 21))], True, True),
                 ("the line's own day", BOUND, [commit(date(2026, 12, 20))], False, True),
                 ("the file and no symbol", BOUND, [commit(date(2026, 12, 21), changed="tidy")], False, True),
                 ("the symbol and another file", BOUND, [commit(date(2026, 12, 21), files=("core/src/b.cpp",))], False, True),
                 ("no date in the line", undated, [commit(date(2026, 12, 21))], False, False),
                 ("no file or symbol in the line", "- Cache the index, seen 12-20 [ready: sonnet low]", [commit(date(2026, 12, 21))], False, False)]
        for name, line, commits, landed, read in cases:
            with self.subTest(name):
                self.reads.clear()
                got = self.admission(commits=commits).landed(item(line))
                self.assertEqual(bool(got), landed, got)
                self.assertEqual(bool(self.reads), read)

    def test_a_sibling_commit_of_the_same_audit_is_not_the_items_work_unless_it_names_the_item_or_most_of_its_files(self):
        line = ("- Port the services (core/src/a.cpp, core/src/b.cpp, core/src/c.cpp: parse_frame), seen 12-20 "
                "[ready: sonnet low slug=port-services]")
        one, two = ("core/src/a.cpp",), ("core/src/a.cpp", "core/src/b.cpp")
        day = date(2026, 12, 21)
        named = Commit("def5678", day, "fix(core): port-services (#440)", "", list(one), "parse_frame", 440)
        cases = [("one file of three", [commit(day, files=one)], False),
                 ("two files of three", [commit(day, files=two)], True),
                 ("the slug and one file", [named], True),
                 ("the slug in a longer word", [Commit("def5678", day, "fix: port-services-two (#440)", "", list(one), "parse_frame", 440)],
                  False)]
        for name, commits, landed in cases:
            with self.subTest(name):
                self.assertEqual(bool(self.admission(commits=commits).landed(item(line))), landed)

    def test_an_unreadable_trunk_or_follow_ups_config_says_nothing(self):
        down = dispatch_admit.Admission(self.cfg, None, lambda cfg, since: None, TODAY, LIMITS)
        self.assertIsNone(down.landed(item(BOUND)))
        called = mock.Mock()
        self.assertIsNone(dispatch_admit.Admission(self.cfg, None, called, TODAY).landed(item(BOUND)))
        called.assert_not_called()

    def test_the_trunk_is_read_from_the_floor_of_the_window_once_for_every_line(self):
        admission = self.admission(commits=[commit(date(2026, 12, 21))])
        for line in (BOUND, BOUND.replace("slug=bound", "slug=again")):
            self.assertTrue(admission.landed(item(line)))
        self.assertEqual(self.reads, [date(2026, 10, 24)])


class Premise(Base):
    LANDED = "premise: likely landed on main as abc1234 (#437), which touches core/src/a.cpp and names parse_frame after the line's date 2026-12-20"
    UNREAD_TRUNK = "premise: not checked, main could not be read, so whether main already has this line is not known"
    UNREAD_CONFIG = "premise: not checked, the follow-ups config of demo could not be read, so whether main already has this line is not known"

    def asked(self, line, on=True, hub=True, read=None, limits=LIMITS, pull=None):
        """The hold of one line under a project with premise_check on or off, and whether the trunk was read for it."""
        cfg = make_config(Path(self.tmp.name), premise_check=on)
        reads = []

        def trunk(cfg, since):
            reads.append(since)
            return read(cfg, since)
        admission = dispatch_admit.Admission(cfg, (FakeHub(*([pull] if pull else [])) if hub else None), trunk, TODAY, limits)
        return admission.hold(item(line)), bool(reads), admission

    def test_the_trunk_holds_an_item_in_the_plan_only_when_the_key_is_on_and_an_unread_trunk_never_passes_as_clear(self):
        landed, clear = (lambda cfg, since: ([commit(date(2026, 12, 21))], "f" * 40)), (lambda cfg, since: ([], "f" * 40))
        cases = [("key off", dict(on=False, read=landed), None, False),
                 ("key on, the trunk took it", dict(read=landed), self.LANDED, True),
                 ("key on, the trunk has not", dict(read=clear), None, True),
                 ("key on, the trunk cannot be read", dict(read=lambda cfg, since: None), self.UNREAD_TRUNK, True),
                 ("key on, the follow-ups config cannot be read", dict(read=landed, limits={}), self.UNREAD_CONFIG, False),
                 ("key on, no GitHub client: the reads are fill's", dict(read=landed, hub=False), None, False),
                 ("key on, a line that names nothing to look for", dict(read=landed, line=CACHE), None, False),
                 ("key on, an open pull request on its file", dict(read=clear, pull=raw_pull(9, files=("core/src/a.cpp",), branch="lane/x")),
                  "waits for #9 (lane/x): it changes core/src/a.cpp, which the line names", False)]
        for name, args, want, read in cases:
            with self.subTest(name):
                got, did, _ = self.asked(args.pop("line", BOUND), **args)
                self.assertEqual(got, None) if want is None else self.assertIn(want, got)
                self.assertEqual(did, read)

    def test_fill_starts_no_job_on_a_held_premise_and_status_lists_the_hold_until_the_item_is_clear(self):
        landed = lambda cfg, since: ([commit(date(2026, 12, 21))], "f" * 40)  # noqa: E731
        self.cfg = make_config(Path(self.tmp.name), premise_check=True)
        held = dispatch_admit.Admission(self.cfg, FakeHub(), landed, TODAY, LIMITS)
        self.assertEqual(self.fill(held), 1)
        self.assertEqual(self.states(), {"cache": "running"})
        self.assertTrue(any(s.startswith(f"bound: sonnet low -> blocked: {self.LANDED}") for s in self.said), self.said)
        self.assertEqual(self.sent, [f"demo: fills start no job for bound: its premise check holds it: "
                                     f"{held.held['bound']}"])
        shown = dispatch_fill_holds.lines(self.cfg)
        self.assertEqual(len(shown), 1)
        self.assertIn("fills start no job for bound", shown[0])
        self.assertIn(self.LANDED, shown[0])
        clear = dispatch_admit.Admission(self.cfg, FakeHub(), lambda cfg, since: ([], "f" * 40), TODAY, LIMITS)
        with mock.patch("agent_tools.lane_status.alive", return_value=True):
            self.assertEqual(self.fill(dispatch_admit.Admission(self.cfg, FakeHub(), landed, TODAY, LIMITS)), 0)
            self.assertEqual(len(self.sent), 1)
            self.assertEqual(self.fill(clear), 1)
        self.assertEqual((dispatch_fill_holds.read(self.cfg), self.states()), ({}, {"cache": "running", "bound": "running"}))

    def test_a_fill_the_job_slots_stop_before_the_premise_is_asked_keeps_the_hold_and_tells_nothing_again(self):
        landed = lambda cfg, since: ([commit(date(2026, 12, 21))], "f" * 40)  # noqa: E731
        self.cfg = make_config(Path(self.tmp.name), premise_check=True, max_jobs=1)
        self.assertEqual(self.fill(dispatch_admit.Admission(self.cfg, FakeHub(), landed, TODAY, LIMITS)), 1)
        self.assertEqual((list(dispatch_fill_holds.read(self.cfg)), len(self.sent)), (["premise:bound"], 1))
        with mock.patch("agent_tools.lane_status.alive", return_value=True):
            full = dispatch_admit.Admission(self.cfg, FakeHub(), landed, TODAY, LIMITS)
            self.assertEqual(self.fill(full), 0)
            self.assertIn("all 1 job slots are in use", " ".join(self.said))
            self.assertEqual(full.asked, set())
            self.assertEqual(list(dispatch_fill_holds.read(self.cfg)), ["premise:bound"])
            self.fill(dispatch_admit.Admission(self.cfg, FakeHub(), landed, TODAY, LIMITS))
        self.assertEqual((list(dispatch_fill_holds.read(self.cfg)), len(self.sent)), (["premise:bound"], 1))

    def test_a_premise_hold_of_an_item_that_left_the_queue_ends(self):
        self.cfg = make_config(Path(self.tmp.name), premise_check=True)
        dispatch_fill_holds.premise(self.cfg, {"bound": "why", "gone": "why"}, lambda key, text: text)
        dispatch_fill_holds.premise(self.cfg, {}, lambda key, text: text, frozenset({"bound"}))
        self.assertEqual(list(dispatch_fill_holds.read(self.cfg)), ["premise:bound"])

    def test_the_config_takes_premise_check_as_true_or_false_and_an_absent_key_is_off(self):
        proj = mock.Mock(github="o/r", coordination=None, owner=None)
        proj.name = "demo"
        base, root = {"client": "agent", "settings_flag": "--settings", "worktree_root": "trees"}, Path(self.tmp.name)
        for extra, want in (({}, False), ({"premise_check": False}, False), ({"premise_check": True}, True)):
            with self.subTest(extra=extra):
                self.assertIs(dispatch_config.parse({**base, **extra}, proj, root, root).premise_check, want)
        for bad in ("yes", 1, None, {"on": True}):
            with self.subTest(bad=bad), self.assertRaisesRegex(dispatch_config.DispatchError, "dispatch.premise_check takes true"):
                dispatch_config.parse({**base, "premise_check": bad}, proj, root, root)


class DeadWait(unittest.TestCase):
    def test_a_wait_on_an_item_that_ended_without_a_merge_says_it_will_not_merge_and_names_the_fix(self):
        after = dispatch_queue.parse(["- Pack the plugin [ready: sonnet low slug=pack after=loader]"])[0]
        needs = dispatch_queue.parse(["- Pack the plugin, needs loader [ready: sonnet low slug=pack]"])[0]
        for state in dispatch_queue.NO_MERGE:
            with self.subTest(state):
                records = [record("loader", state)]
                self.assertEqual(dispatch_queue.plan(after, records, 2, 4)[0][0].blocker, f"waits for loader, which ended {state} and will "
                                 "not merge: requeue loader under a new slug or take after=loader out of the tag")
                self.assertEqual(dispatch_queue.plan(needs, records, 2, 4)[0][0].blocker, f"waits for loader, which ended {state} and will "
                                 "not merge: its line says it needs loader, requeue loader under a new slug or reword the line")
        for state, want in (("running", "waits for loader: no merged pull request for it yet"), ("merged", None)):
            with self.subTest(state):
                self.assertEqual(dispatch_queue.plan(after, [record("loader", state)], 2, 4)[0][0].blocker, want)
        self.assertIsNone(dispatch_queue.plan(after, [record("loader", "merged"), dict(record("loader", "closed"), kind="fix", round=1)], 2, 4)[0][0].blocker)


if __name__ == "__main__":
    unittest.main()
