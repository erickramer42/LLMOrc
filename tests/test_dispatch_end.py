"""The dispatcher's end check, safety check, arming and disarming, fix route, runner and fill, with GitHub, git and the client faked."""

import clean_env  # noqa: F401  # isort: skip
import json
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

from agent_tools import review  # noqa: E402
from tasks import (  # noqa: E402
    ci_read,
    dispatch,
    dispatch_acts,
    dispatch_cold,
    dispatch_end,
    dispatch_hub,
    dispatch_job,
    dispatch_run,
    dispatch_state,
    post_text,
    pr_hand_check,
    pr_sweep_hold,
)
from tasks.board import Board  # noqa: E402
from tasks.projects import ProjectError  # noqa: E402
from tests import dispatch_fakes  # noqa: E402
from tests.dispatch_fakes import FakeClient, FakeHub, completed, good_evidence, make_config, raw_pull  # noqa: E402
from tests.dispatch_fakes import result as result_event  # noqa: E402

HEAD = "a" * 40
BODY = "Design intent: keep it small.\n\nWhat changed."


def job(**kw):
    rec = dispatch_state.new_record("x", "task", "do x", "sonnet", "high", kw.pop("safety", False), None)
    rec.update({"pr": 7, "head": HEAD, "lane": "dispatch1", "state": "draft", "intent": "keep it small.", **kw})
    return rec


class Settle(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.cfg = make_config(Path(self.tmp.name))
        self.addCleanup(self.tmp.cleanup)
        unloaded = mock.patch.object(dispatch_end, "load_project", side_effect=ProjectError("no project in this test"))
        unloaded.start()
        self.addCleanup(unloaded.stop)

    def run_settle(self, hub, rec=None, others=()):
        rec = rec or job()
        return dispatch_end.settle(self.cfg, hub, rec, hub.view(7), list(others))

    def test_a_clear_non_safety_pull_request_is_armed_and_read_back(self):
        hub = FakeHub(raw_pull())
        self.assertEqual(self.run_settle(hub)["state"], "armed")
        self.assertEqual(hub.calls[-2:], ["arm 7", "view 7"])

    def test_a_held_pull_request_is_not_armed_and_a_sweeps_waits_for_its_hand_check(self):
        sweep = "Nightly sweep branch `chore/llmorch-prune-tests-2026-12-29`.\n\n- test: fold"
        records = Path(self.tmp.name) / "records"
        records.mkdir()
        holds = records / post_text.HOLDS
        holds.write_text('{"demo": {"7": "owner reads it first"}}', encoding="utf-8")
        cases = [
            ("a person's hold", "", lambda: None, "held", "held: owner reads it first"),
            ("a sweep's pull request", sweep, lambda: holds.write_text("{}", encoding="utf-8"),
             "held", f"held: {pr_sweep_hold.SWEEP}"),
            ("a sweep's pull request hand-checked at its head", sweep,
             lambda: pr_hand_check.record(Board(records / "tasks"), "o/demo", 7, HEAD, "read it", []),
             "armed", "auto-merge armed"),
        ]
        for name, body, setup, state, note in cases:
            with self.subTest(name), mock.patch.object(dispatch_end, "records_dir", return_value=records):
                setup()
                hub = FakeHub(raw_pull(body=body))
                out = self.run_settle(hub)
                self.assertEqual((out["state"], out["note"]), (state, note))
                self.assertEqual("arm 7" in hub.calls, state == "armed")

    def test_a_pull_request_with_a_guard_path_is_labeled_and_not_armed_while_its_neighbor_is_armed(self):
        run_in = SimpleNamespace()
        cases = [
            ("the runner's held list", {"held": ["deploy/run.sh"]}, ("src/a.py",), False, "ready", False),
            ("a guard file in the pull request's list under run_in", {}, (".githooks/pre-commit",), True, "ready", False),
            ("a guard file in the list with no run_in and no held list", {}, (".githooks/pre-commit",), False, "armed", True),
            ("no guard path", {"held": []}, ("src/a.py",), True, "armed", True),
        ]
        for name, extra, files, under_run_in, state, armed in cases:
            with self.subTest(name):
                self.cfg = make_config(Path(self.tmp.name), run_in=run_in if under_run_in else None)
                hub = FakeHub(raw_pull(files=files))
                out = self.run_settle(hub, job(**extra))
                self.assertEqual((out["state"], "arm 7" in hub.calls), (state, armed))
                self.assertEqual("guard-change" in [x["name"] for x in hub.pulls[7]["labels"]], not armed)
                if not armed:
                    self.assertIn(dispatch_end.GUARD_HELD, out["note"])

    def test_the_project_merge_method_reaches_the_arm_call(self):
        self.cfg = make_config(Path(self.tmp.name), merge_method="squash")
        hub = FakeHub(raw_pull())
        self.run_settle(hub)
        self.assertEqual(hub.methods, ["squash"])

    def test_arming_refused_by_github_is_blocked_not_retried(self):
        hub = FakeHub(raw_pull(), arm_works=False)
        out = self.run_settle(hub)
        self.assertEqual(out["state"], "blocked")
        self.assertIn("no auto-merge", out["note"])
        self.assertEqual(hub.calls.count("arm 7"), 1)

    def test_a_safety_match_is_never_armed(self):
        for label, pull in (("file", raw_pull(files=("src/safe/x.py",), body=BODY)),
                            ("label", raw_pull(labels=("safety",), body=BODY))):
            with self.subTest(label), mock.patch.object(dispatch_cold, "evidence", return_value=good_evidence()):
                hub = FakeHub(pull)
                out = self.run_settle(hub, job(safety=True))
                self.assertEqual((out["state"], out["note"]), ("merge-ready", "arm it"))
                self.assertNotIn("arm 7", hub.calls)

    def test_a_tag_and_the_files_that_disagree_refuse_the_arm_both_ways(self):
        for rec, pull in ((job(safety=True), raw_pull(body=BODY)), (job(), raw_pull(files=("src/safe/x.py",), body=BODY))):
            hub = FakeHub(pull)
            out = self.run_settle(hub, rec)
            self.assertEqual(out["state"], "held")
            self.assertIn("never armed", out["note"])
            self.assertNotIn("arm 7", hub.calls)

    def test_a_safety_pull_request_armed_by_another_login_is_disarmed_and_held(self):
        hub = FakeHub(raw_pull(files=("src/safe/x.py",), body=BODY, armed=True))
        with mock.patch.object(dispatch_cold, "evidence", return_value=good_evidence()):
            out = self.run_settle(hub, job(safety=True))
        self.assertIn("disarm 7", hub.calls)
        self.assertEqual(out["state"], "held")

    def test_a_lower_overlapping_or_unread_pull_request_holds_it_unarmed(self):
        hub = FakeHub(raw_pull(number=9), raw_pull(number=8, files=("src/a.py",)))
        unmerged = "waits for #8, open before it and changing src/a.py, and the merge of the two on main could not be read"
        cases = (("a shared file whose merge cannot be read", hub.view(8), unmerged),
                 ("unread", dispatch_hub.Pull(number=8, state="OPEN", files=[], unread=True), "#8 could not be read"))
        for name, other, note in cases:
            with self.subTest(name):
                out = dispatch_end.settle(self.cfg, hub, job(pr=9), hub.view(9), [other])
                self.assertEqual(out["state"], "held")
                self.assertIn(note, out["note"])
                self.assertNotIn("arm 9", hub.calls)

    def test_of_two_overlapping_job_pull_requests_the_lower_arms_and_the_higher_is_held(self):
        hub = FakeHub(raw_pull(number=7), raw_pull(number=8))
        low, high = hub.view(7), hub.view(8)
        self.assertEqual(low["files"], high["files"])
        arms = dispatch_end.settle(self.cfg, hub, job(pr=7), low, [high])
        held = dispatch_end.settle(self.cfg, hub, job(pr=8), high, [low])
        self.assertEqual(arms["state"], "armed")
        self.assertEqual(held["state"], "held")
        self.assertIn("waits for #7", held["note"])
        self.assertIn("arm 7", hub.calls)
        self.assertNotIn("arm 8", hub.calls)

    def test_a_higher_unread_or_overlapping_pull_request_does_not_hold_the_lower(self):
        hub = FakeHub(raw_pull(number=7), raw_pull(number=8))
        unread = dispatch_hub.Pull(number=9, state="OPEN", files=[], unread=True)
        out = dispatch_end.settle(self.cfg, hub, job(pr=7), hub.view(7), [hub.view(8), unread])
        self.assertEqual(out["state"], "armed")

    def test_a_moved_head_is_never_armed_and_disarms_an_armed_one(self):
        for armed in (False, True):
            hub = FakeHub(raw_pull(head="b" * 40, armed=armed))
            out = self.run_settle(hub)
            self.assertEqual(out["state"], "blocked")
            self.assertTrue(out["note"].startswith("moved"))
            self.assertNotIn("arm 7", hub.calls)
            self.assertEqual("disarm 7" in hub.calls, armed)

    def test_armed_becomes_merge_ready_only_on_green_with_no_hold(self):
        red = [{"status": "COMPLETED", "conclusion": "FAILURE"}]
        for pull, state in ((raw_pull(armed=True), "merge-ready"), (raw_pull(armed=True, rollup=[]), "armed"),
                            (raw_pull(armed=True, review="CHANGES_REQUESTED"), "armed"),
                            (raw_pull(armed=True, rollup=red), "armed")):
            self.assertEqual(self.run_settle(FakeHub(pull), job(state="armed"))["state"], state)


class EndCheck(unittest.TestCase):
    def test_a_draft_for_the_branch_ends_as_draft(self):
        hub = FakeHub(raw_pull(draft=True, branch="dispatch/x"))
        self.assertEqual(dispatch_end.end_check(hub, {"branch": "dispatch/x"}),
                         {"state": "draft", "pr": 7, "head": HEAD, "note": None})

    def test_no_pull_request_a_ready_one_and_github_down(self):
        self.assertEqual(dispatch_end.end_check(FakeHub(), {"branch": "dispatch/x"})["note"], "no pull request for the branch")
        out = dispatch_end.end_check(FakeHub(raw_pull(draft=False)), {"branch": "dispatch/x"})
        self.assertIn("not a draft", out["note"])
        down = FakeHub(raw_pull())
        down.down = True
        self.assertEqual(dispatch_end.end_check(down, {"branch": "dispatch/x"})["state"], "unverified")

    def test_a_pull_request_a_person_readied_ends_done_and_one_the_job_readied_stays_blocked(self):
        cases = (("another login", ["ann"], "done", "#7 readied by ann"), ("the job's own login", ["job"], "blocked", "#7 is not a draft at exit"),
                 ("no ready event", [], "blocked", "#7 is not a draft at exit"),
                 ("the job then a person", ["job", "ann"], "done", "#7 readied by ann"))
        for name, who, state, note in cases:
            with self.subTest(name):
                hub = FakeHub(raw_pull(draft=False, branch="dispatch/x"))
                hub.readied[7] = who
                out = dispatch_end.end_check(hub, {"branch": "dispatch/x"})
                self.assertEqual((out["state"], out["note"]), (state, note))
                self.assertEqual(out.get("readied_by"), "ann" if state == "done" else None)
                self.assertEqual(out.get("pr"), 7 if state == "done" else None)

    def test_on_a_pull_request_the_dispatcher_opened_a_ready_by_its_author_login_is_a_persons_unless_on_record(self):
        at = "2026-12-24T10:00:00Z"
        cases = (("the owner's hand ready", [], ("owner1", at), "done"),
                 ("pr-watch's ready on record", [("ready", "2026-12-24T09:58:00Z")], ("owner1", at), "blocked"),
                 ("a ready on record two hours before, a hand one now", [("ready", "2026-12-24T08:00:00Z")], ("owner1", at), "done"),
                 ("no time on the event", [("ready", at)], ("owner1", None), "blocked"))
        for name, acts, event, state in cases:
            with self.subTest(name):
                hub = FakeHub(raw_pull(draft=False, branch="dispatch/x", author="owner1"))
                hub._note(7, "create")
                hub.acts += [{"pr": 7, "head": None, "action": a, "utc": t} for a, t in acts]
                hub.readied[7] = [event]
                out = dispatch_end.end_check(hub, {"branch": "dispatch/x"})
                self.assertEqual(out["state"], state)
                self.assertEqual(out.get("readied_by"), "owner1" if state == "done" else None)
        hub = FakeHub(raw_pull(draft=False, branch="dispatch/x", author="owner1"))
        hub.readied[7] = [("owner1", at)]
        self.assertEqual(dispatch_end.end_check(hub, {"branch": "dispatch/x"})["state"], "blocked")
        down = FakeHub(raw_pull(draft=False, branch="dispatch/x", author="owner1"))
        down.own = mock.Mock(side_effect=dispatch_hub.HubError("unreadable"))
        self.assertEqual(dispatch_end.end_check(down, {"branch": "dispatch/x"})["state"], "unverified")

    def test_an_unreadable_record_line_leaves_only_its_pull_request_unverified_under_its_own_message(self):
        for bad, state in (([7], "unverified"), ([8], "done")):
            with self.subTest(bad=bad):
                hub = FakeHub(raw_pull(draft=False, branch="dispatch/x", author="job"))
                hub.bad = bad
                hub.readied[7] = [("ann", "2026-12-24T10:00:00Z")]
                out = dispatch_end.end_check(hub, {"branch": "dispatch/x"})
                self.assertEqual(out["state"], state)
                self.assertEqual("line that is not a record" in str(out.get("note")), state == "unverified")
                self.assertNotIn("GitHub could not be read", str(out.get("note")))
        mine = [{"pr": 7, "action": "ready", "utc": "not a time"}]
        self.assertFalse(dispatch_acts.readied(mine, 7, "2026-12-24T10:00:00Z"))

    def test_a_ready_pull_request_with_an_unreadable_ready_event_or_no_author_is_not_done(self):
        down = FakeHub(raw_pull(draft=False, branch="dispatch/x"))
        down.readied_by = mock.Mock(side_effect=dispatch_hub.HubError("no actor"))
        self.assertEqual(dispatch_end.end_check(down, {"branch": "dispatch/x"})["state"], "unverified")
        nameless = FakeHub({**raw_pull(draft=False, branch="dispatch/x"), "author": None})
        nameless.readied[7] = ["ann"]
        self.assertEqual(dispatch_end.end_check(nameless, {"branch": "dispatch/x"})["state"], "blocked")

    def test_the_round_ends_with_a_pull_request_on_the_jobs_own_base_the_trunk_or_its_batch_branch_and_no_other(self):
        trunk, batch = "dev", "dispatch/batch-3"
        cases = (
            ("on the trunk", {}, "dev", {}, {}, None, "dev", None),
            ("the base empty", {}, None, {}, {}, "unverified", None,
             "#7 shows no base: it is read again at the next check"),
            ("the view fails", {}, "main", {}, {"down": True}, "unverified", "main",
             "#7's base could not be read: network down"),
            ("on the release branch", {}, "main", {}, {}, None, "dev", "base set back from main to dev"),
            ("a batch member on its batch branch", {"batch": "3", "base": batch}, batch, {}, {}, None, batch, None),
            ("a batch member on the trunk", {"batch": "3", "base": batch}, "dev", {}, {}, None, "dev", None),
            ("a batch member on the release branch", {"batch": "3", "base": batch}, "main", {}, {}, None,
             batch, f"base set back from main to {batch}"),
            ("a stacked job on its own base", {"base": "feat/earlier"}, "feat/earlier", {}, {}, None, "feat/earlier", None),
            ("a fix job", {"kind": "fix"}, "main", {}, {}, None, "main", None),
            ("not a draft", {}, "main", {"state": "blocked"}, {}, None, "main", None),
            ("github refuses the set-back", {}, "main", {}, {"base_error": "no permission"}, "blocked", "main",
             "#7 targets main, not dev: it could not be set back (gh pr edit failed: no permission); nothing armed"),
            ("the base stays", {}, "main", {}, {"base_works": False}, "blocked", "main",
             "#7 targets main, not dev: still on main after the set-back; nothing armed"))
        for name, changes, base, found_changes, hub_changes, state, after, note in cases:
            with self.subTest(name):
                cfg = make_config(Path("."), trunk=trunk)
                hub = FakeHub(raw_pull(draft=True, branch="dispatch/x", base=base))
                hub.__dict__.update(hub_changes)
                found = {"state": "draft", "pr": 7, "head": HEAD, "note": None, **found_changes}
                out = dispatch_end.base_check(cfg, hub, job(**changes), found)
                self.assertEqual(out["state"] if out else None, state)
                self.assertEqual(hub.pulls[7]["baseRefName"], after)
                self.assertEqual((out or found)["note"], note)
                self.assertFalse([c for c in hub.calls if c.startswith("arm")])

    def test_the_round_end_reads_the_base_before_the_draft_is_kept_and_blocks_one_it_cannot_set_back(self):
        cfg = make_config(Path("."), trunk="dev")
        for error, state in (("", "draft"), ("denied", "blocked")):
            with self.subTest(error):
                hub = FakeHub(raw_pull(draft=True, base="main"))
                hub.base_error = error
                out = dispatch_run._finish(cfg, hub, job(branch="dispatch/x", head=HEAD, pr=None, state="running"), HEAD, mock.Mock())
                self.assertEqual((out["state"], out["pr"]), (state, 7))
                self.assertEqual(hub.calls.count("base 7 dev"), 1)

    def test_disarm_is_read_back_and_an_unconfirmed_one_raises(self):
        hub = FakeHub(raw_pull(armed=True))
        dispatch_end.disarm_confirmed(hub, 7)
        self.assertEqual(hub.calls, ["view 7", "disarm 7", "view 7"])
        stuck = FakeHub(raw_pull(armed=True), disarm_works=False)
        with self.assertRaises(dispatch_end.NotUnarmed):
            dispatch_end.disarm_confirmed(stuck, 7)

    def test_trouble_reads_conflict_red_and_held_from_github(self):
        red = [{"status": "COMPLETED", "conclusion": "FAILURE"}]
        for pull, why in ((raw_pull(mergeable="CONFLICTING"), "conflict"), (raw_pull(rollup=red), "red"),
                          (raw_pull(review="CHANGES_REQUESTED"), "held"), (raw_pull(), None),
                          (raw_pull(rollup=[]), None)):
            self.assertEqual(dispatch_end.trouble(dispatch_hub._pull(pull)), why)

    def test_a_job_red_on_main_starts_no_fix_round_alone_and_is_left_out_of_the_trouble_with_others(self):
        fuzz = {"status": "COMPLETED", "conclusion": "FAILURE", "name": "fuzz"}
        unit = {"status": "COMPLETED", "conclusion": "FAILURE", "name": "unit"}
        main = {"sha": "b" * 40, "jobs": ["fuzz"]}
        cases = ((dict(rollup=[fuzz]), "no fix round", None), (dict(rollup=[fuzz, unit]), None, "red"),
                 (dict(rollup=[fuzz], mergeable="CONFLICTING"), None, "conflict"))
        with tempfile.TemporaryDirectory() as tmp, mock.patch("tasks.main_ci.red_on_main", return_value=main):
            cfg = make_config(Path(tmp))
            for kw, note, trouble in cases:
                with mock.patch("tasks.dispatch_end._hand_blockers", return_value=[]), \
                        mock.patch("tasks.dispatch_end._review_items", return_value=[]), \
                        mock.patch("tasks.dispatch_end._text_hold", return_value=[]):
                    out = dispatch_end._trouble(cfg, FakeHub(), dispatch_hub._pull(raw_pull(**kw)))
                self.assertEqual(out.get("trouble"), trouble, kw)
                if note:
                    self.assertIn(note, out["note"])
                    self.assertIn("fuzz", out["note"])
                    self.assertIn("b" * 12, out["note"])

    def test_a_red_read_carries_its_failing_jobs_and_the_first_failed_step_of_the_ci_jobs_read_kept_for_the_head(self):
        def check(name, conclusion="FAILURE"):
            return {"status": "COMPLETED", "conclusion": conclusion, "name": name}
        ci_read._reads.clear()
        ci_read.keep(HEAD, [{"name": "unit", "conclusion": "failure", "steps": [{"name": "Set up", "conclusion": "success"},
                                                                              {"name": "Run tests", "conclusion": "failure"}]}])
        cases = ((HEAD, [{"job": "unit", "step": "Run tests"}, {"job": "lint", "step": None}]),
                 ("c" * 40, [{"job": "unit", "step": None}, {"job": "lint", "step": None}]))
        with tempfile.TemporaryDirectory() as tmp:
            cfg = make_config(Path(tmp))
            for head, want in cases:
                pull = dispatch_hub._pull(raw_pull(head=head, rollup=[check("unit"), check("lint"), check("docs", "SUCCESS")]))
                with mock.patch("tasks.main_ci.red_on_main", return_value=None), \
                        mock.patch("tasks.dispatch_end._hand_blockers", return_value=[]), \
                        mock.patch("tasks.dispatch_end._review_items", return_value=[]), \
                        mock.patch("tasks.dispatch_end._text_hold", return_value=[]):
                    out = dispatch_end._trouble(cfg, FakeHub(), pull)
                self.assertEqual((out["trouble"], out["red_jobs"]), ("red", want), head)
                rec = job()
                dispatch_end.update(cfg.state_dir, rec, out)
                self.assertNotIn("red_jobs", rec)

    def test_the_jobs_read_of_two_workflow_runs_at_one_head_are_all_kept(self):
        def run(name, step):
            return [{"name": name, "conclusion": "failure", "steps": [{"name": step, "conclusion": "failure"}]}]
        ci_read._reads.clear()
        ci_read.keep(HEAD, run("unit", "Run tests"))
        ci_read.keep(HEAD, run("lint", "Ruff"))
        ci_read.keep(HEAD, [{"name": "docs", "conclusion": "success"}])
        self.assertEqual(ci_read.steps(HEAD), {"unit": "Run tests", "lint": "Ruff"})

    def test_the_report_is_at_most_report_lines_and_names_the_fields(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = make_config(Path(tmp))
            rec = job(state="merge-ready", note="auto-merge armed", tokens=1200, cost=0.5, wall_min=12.2)
            text = dispatch_end.report(rec, cfg)
            lines = text.splitlines()
            self.assertEqual(len(lines), 6)
            self.assertEqual(lines[1], f"dispatch/x@{HEAD[:7]}")
            self.assertIn("merge-ready (auto-merge armed)", lines[3])
            self.assertIn("1200 tokens, $0.50, 12 min", lines[4])
            self.assertEqual(len(dispatch_end.report(rec, make_config(Path(tmp), report_lines=3)).splitlines()), 3)
            self.assertIn("(arm it)", dispatch_end.report(job(state="merge-ready", safety=True, note="arm it"), cfg))


class HubCommands(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.acts = Path(self.tmp.name)

    def test_arm_and_disarm_are_the_gh_commands_and_the_stop_switch_comes_first(self):
        run = mock.Mock(return_value=completed("{}"))
        hub = dispatch_hub.Hub("o/demo", run=run, acts=self.acts)
        with mock.patch("tasks.stop_writes.reason", return_value=None):
            hub.arm(7)
            hub.disarm(7)
        self.assertEqual(run.call_args_list[0].args[0], ["gh", "pr", "merge", "7", "--repo", "o/demo", "--auto", "--merge"])
        self.assertEqual(run.call_args_list[1].args[0], ["gh", "pr", "view", "7", "--repo", "o/demo", "--json", "autoMergeRequest"])
        self.assertEqual(run.call_args_list[2].args[0][-1], "--disable-auto")
        run.reset_mock()
        stopped = mock.patch("tasks.stop_writes.reason", return_value="STOP_WRITES is set")
        with stopped, mock.patch("tasks.stop_writes._append"), self.assertRaises(OSError):
            hub.arm(7)
        run.assert_not_called()

    def test_arm_passes_the_merge_method_flag(self):
        for method in ("merge", "squash", "rebase"):
            with self.subTest(method=method):
                run = mock.Mock(return_value=completed("{}"))
                hub = dispatch_hub.Hub("o/demo", run=run, acts=self.acts)
                with mock.patch("tasks.stop_writes.reason", return_value=None):
                    hub.arm(7, method)
                self.assertEqual(run.call_args_list[0].args[0][-2:], ["--auto", f"--{method}"])

    def test_arm_pins_the_merge_to_the_checked_head_when_one_is_given(self):
        for name, head, tail in (("given", "a" * 40, ["--match-head-commit", "a" * 40]), ("none", None, []), ("empty", "", [])):
            with self.subTest(name):
                run = mock.Mock(return_value=completed("{}"))
                hub = dispatch_hub.Hub("o/demo", run=run, acts=self.acts)
                with mock.patch("tasks.stop_writes.reason", return_value=None):
                    hub.arm(7, "squash", head)
                self.assertEqual(run.call_args_list[0].args[0],
                                 ["gh", "pr", "merge", "7", "--repo", "o/demo", "--auto", "--squash", *tail])

    def test_a_view_that_lists_fewer_files_than_it_counts_is_unreadable(self):
        def gh(total, rest, count=True):
            """gh for a pull request of `total` files: view and list show the first 100, the REST files read gives `rest` paths."""
            paths = [f"src/f{i}.py" for i in range(total)]
            shown = [{"path": p} for p in paths[:100]]
            seen = {"files": shown, **({"changedFiles": total} if count else {})}

            def run(argv, **kw):
                if argv[1] == "api":
                    return completed("".join(json.dumps(p) + "\n" for p in paths[:rest]))
                return completed(json.dumps({**raw_pull(), **seen} if argv[2] == "view" else [{"number": 7, **seen}]))
            return mock.Mock(side_effect=run), paths
        reads = (("view", lambda h: h.view(7)["files"]), ("list", lambda h: h.open_pulls()[0]["files"]))
        for name, total, rest, whole, api in (("100 are all listed", 100, 0, True, 0), ("101 need the files read", 101, 101, True, 1),
                                              ("250 need the files read", 250, 250, True, 1),
                                              ("a short second read at 101", 101, 100, False, 1),
                                              ("a short second read at 250", 250, 249, False, 1)):
            for how, read in reads:
                with self.subTest(name, read=how):
                    run, paths = gh(total, rest)
                    hub = dispatch_hub.Hub("o/demo", run=run)
                    if whole:
                        self.assertEqual(read(hub), paths)
                    else:
                        with self.assertRaisesRegex(dispatch_hub.HubError, f"{rest} of {total} changed files listed"):
                            read(hub)
                    self.assertEqual(sum(c.args[0][1] == "api" for c in run.call_args_list), api)
        for how, read in reads:
            with self.subTest("no count", read=how), self.assertRaisesRegex(dispatch_hub.HubError, "cannot (read them|all be read)"):
                read(dispatch_hub.Hub("o/demo", run=gh(101, 101, count=False)[0]))
        self.assertIn("changedFiles", dispatch_hub.FIELDS)

    def test_the_files_read_pages_through_gh_api_and_refuses_an_answer_it_cannot_read(self):
        for name, answer in (("not json", "src/a.py\nsrc/b.py\nsrc/c.py\n"), ("a path twice", '"a"\n"b"\n"b"\n'), ("not a path", '"a"\n7\n"c"\n')):
            with self.subTest(name):
                run = mock.Mock(side_effect=lambda argv, answer=answer, **kw: completed(
                    json.dumps({**raw_pull(), "files": [{"path": "a"}], "changedFiles": 3}) if argv[1] == "pr" else answer))
                with self.assertRaisesRegex(dispatch_hub.HubError, "unreadable answer"):
                    dispatch_hub.Hub("o/demo", run=run).view(7)
        argv = run.call_args.args[0]
        self.assertEqual((argv[:3], argv[3]), (["gh", "api", "--paginate"], "repos/o/demo/pulls/7/files?per_page=100"))

    def test_a_gh_failure_is_a_hub_error(self):
        hub = dispatch_hub.Hub("o/demo", run=mock.Mock(return_value=completed("", 1, "boom")))
        with self.assertRaises(dispatch_hub.HubError):
            hub.view(7)


class FixRoute(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.cfg = make_config(Path(self.tmp.name))
        self.sent = []

    def notify(self, key, text):
        self.sent.append(text)
        return text

    def start(self, hub, rec, records=None, **kw):
        order = []
        popen = mock.Mock(side_effect=lambda *a, **k: order.append(list(hub.calls)) or SimpleNamespace(pid=4242))
        out = dispatch_run.start_fix(self.cfg, hub, rec, records or [rec], "red", self.notify, popen)
        return out, order

    def test_auto_merge_is_off_and_read_back_before_the_runner_starts(self):
        hub = FakeHub(raw_pull(armed=True))
        out, order = self.start(hub, job(state="armed"))
        self.assertIn("started", out)
        clean_check = "view 7"
        self.assertEqual(order, [[clean_check, "view 7", "view 7", "disarm 7", "view 7"]])
        fix = [r for r in dispatch_state.read_all(self.cfg.state_dir) if r["kind"] == "fix"][0]
        self.assertEqual((fix["round"], fix["pr"], fix["effort"]), (1, 7, "high"))

    def test_no_fix_job_when_unarmed_cannot_be_confirmed(self):
        hub = FakeHub(raw_pull(armed=True), disarm_works=False)
        out, order = self.start(hub, job(state="armed"))
        self.assertIn("no fix job", out)
        self.assertEqual(order, [])
        self.assertEqual(dispatch_state.read_all(self.cfg.state_dir), [])

    def test_a_safety_pull_request_gets_a_fix_round_that_stays_a_safety_record(self):
        hub = FakeHub(raw_pull())
        out, order = self.start(hub, job(safety=True))
        self.assertIn("fix job 1 for #7 started", out)
        self.assertEqual(len(order), 1)
        fix = [r for r in dispatch_state.read_all(self.cfg.state_dir) if r["kind"] == "fix"][0]
        self.assertTrue(fix["safety"])

    def test_the_rounds_cap_ends_blocked_with_one_report_and_the_second_round_raises_effort(self):
        first = dispatch_state.new_record("x", "fix", "do x", "sonnet", "high", False, None, 1)
        second = dispatch_state.new_record("x", "fix", "do x", "sonnet", "high", False, None, 2)
        rec = job(round=2)
        out, order = self.start(FakeHub(raw_pull()), rec, [rec, first, second])
        self.assertIn("after 2 fix rounds", out)
        self.assertEqual((order, rec["state"]), ([], "blocked"))
        self.assertEqual(len(self.sent), 1)
        hub = FakeHub(raw_pull())
        shutil.rmtree(self.cfg.state_dir)
        self.start(hub, job(round=1, effort="medium"), [job(round=1, effort="medium"), first])
        raised = [r for r in dispatch_state.read_all(self.cfg.state_dir) if r["kind"] == "fix"][0]
        self.assertEqual(raised["effort"], "high")


class Runner(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.cfg = make_config(self.root, state_dir=self.root / "state")
        self.cfg.repo.mkdir(parents=True)
        self.sent, self.fills = [], []

    def git(self, args, **kw):
        if "--git-common-dir" in args:
            return completed("")
        if "rev-parse" in args:
            return completed(HEAD + "\n")
        if "worktree" in args and "add" in args:
            Path(args[args.index("add") + 3 if "-b" in args else args.index("add") + 3]).mkdir(parents=True, exist_ok=True)
        return completed()

    def go(self, hub, code=0, result=True, report=False, said=None, run=None):
        rec = dispatch_state.new_record("x", "task", "do x", "sonnet", "high", False, None, report=report)
        rec["lane"] = "dispatch1"
        created = []

        def popen(argv, **kw):
            proc = FakeClient([{**result_event(), "result": said} if said is not None else result_event()] if result else [], code)
            created.extend([(argv, kw), proc.stdin])
            return proc

        with mock.patch("tasks.dispatch_job.footer", return_value="You are dispatch1.\n\nTask: x"):
            out = dispatch_run.run_job(self.cfg, mock.Mock(), rec, hub, lambda key, text: self.sent.append(text) or text,
                                       run=run or self.git, popen=popen, fill=lambda: self.fills.append(1))
        return out, created

    def unpushed(self, args, **kw):
        return completed("", 1) if "rev-parse" in args and any(str(a).startswith("origin/") for a in args) else self.git(args, **kw)

    def test_a_report_job_ends_reported_with_no_pull_request_and_sends_its_message_cut_to_report_lines(self):
        hub = FakeHub(raw_pull())
        message = "\n".join(f"line {n}" for n in range(1, 9))
        out, _ = self.go(hub, report=True, said=message, run=self.unpushed)
        self.assertEqual((out["state"], out["pr"], hub.calls), ("reported", None, []))
        path = Path(out["report_file"])
        self.assertEqual(path.read_text(encoding="utf-8"), message + "\n")
        lines = self.sent[0].splitlines()
        self.assertEqual((len(lines), lines[0], lines[1], lines[-1]), (self.cfg.report_lines, "x report:", "line 1", f"(cut: {path})"))
        self.assertEqual(self.fills, [1])

    def test_a_report_job_that_says_nothing_or_pushed_its_branch_is_blocked_and_reports_nothing(self):
        for name, said, run, note in (("nothing said", "", self.unpushed, "no final message"), ("pushed", "commands", self.git, "pushed its branch")):
            with self.subTest(name):
                self.sent.clear()
                out, _ = self.go(FakeHub(raw_pull()), report=True, said=said, run=run)
                self.assertEqual(out["state"], "blocked")
                self.assertIn(note, out["note"])
                self.assertNotIn("report_file", out)

    def test_a_job_runs_in_its_worktree_ends_at_a_draft_and_fills_last(self):
        hub = FakeHub(raw_pull(draft=True, branch="dispatch/x"))
        out, created = self.go(hub)
        argv, kw = created[0]
        self.assertEqual(argv[:2], ["agent", "-p"])
        self.assertTrue(str(kw["cwd"]).endswith("dispatch-x-0"))
        self.assertEqual(kw["env"].get("DEMO_ROLE"), "dispatch1")
        self.assertTrue(created[1].data.decode().startswith(dispatch_job.SILENT))
        self.assertEqual((out["state"], out["pr"], out["tokens"], out["cost"]), ("draft", 7, 120, 0.4))
        self.assertEqual(self.sent, ["x #7 draft"])
        self.assertEqual(self.fills, [1])
        self.assertEqual(dispatch_state.read_all(self.cfg.state_dir)[0]["state"], "draft")

    def test_a_pushed_head_that_is_not_the_branch_head_is_blocked_moved(self):
        out, _ = self.go(FakeHub(raw_pull(draft=True, head="c" * 40, branch="dispatch/x")))
        self.assertEqual(out["state"], "blocked")
        self.assertTrue(out["note"].startswith("moved"))
        self.assertIn("blocked", self.sent[0])

    def test_a_client_that_dies_with_no_result_is_failed_and_still_fills(self):
        out, _ = self.go(FakeHub(), code=1, result=False)
        self.assertEqual(out["state"], "failed")
        self.assertEqual(self.fills, [1])

    def test_a_job_with_no_pull_request_is_blocked_and_reported(self):
        out, _ = self.go(FakeHub())
        self.assertEqual(out["state"], "blocked")
        self.assertTrue(out["note"].startswith("no pull request for the branch: the branch "))
        self.assertIn("next: ", out["note"])
        self.assertEqual(len(self.sent), 1)


class Fill(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.cfg = make_config(Path(self.tmp.name), max_jobs=2)
        lines = ["- one [ready: sonnet high]", "- two [ready: opus low]", "- three [ready: sonnet low]", "- plain"]
        patcher = mock.patch("tasks.dispatch.lines_of", return_value=lines)
        patcher.start()
        self.addCleanup(patcher.stop)
        stop = mock.patch("tasks.stop_writes.reason", return_value=None)
        stop.start()
        self.addCleanup(stop.stop)
        self.said = []
        self.popen = mock.Mock(side_effect=[SimpleNamespace(pid=101), SimpleNamespace(pid=102)])

    def fill(self, dry=False, run=None, free=lambda: 64.0, scheduled=False):
        return dispatch.fill(self.cfg, self.said.append, dry, popen=self.popen, run=run or (lambda *a, **k: completed()),
                             free=free, scheduled=scheduled)

    def test_a_scheduled_fill_reads_neither_git_nor_gh_until_a_queued_item_has_a_slot(self):
        run = mock.Mock(side_effect=lambda *a, **k: completed())
        self.assertEqual(self.fill(run=run, scheduled=True), 2)
        self.assertEqual(self.popen.call_count, 2)
        run.reset_mock()
        self.said.clear()
        with mock.patch("agent_tools.lane_status.alive", return_value=True):
            self.assertEqual(self.fill(run=run, scheduled=True), 0)
        run.assert_not_called()
        self.assertEqual(self.said, [])
        self.cfg = self.cfg._replace(state_dir=self.cfg.state_dir / "other")
        with mock.patch("tasks.dispatch.lines_of", return_value=["- plain"]):
            self.assertEqual(self.fill(run=run, scheduled=True), 0)
        run.assert_not_called()
        self.assertEqual(self.said, [])

    def test_a_scheduled_fill_with_writes_stopped_says_so_and_starts_nothing(self):
        with mock.patch("tasks.stop_writes.reason", return_value="STOP_WRITES is set"):
            self.assertEqual(self.fill(scheduled=True), 0)
        self.assertEqual(self.said, ["fill starts nothing: STOP_WRITES is set"])
        self.popen.assert_not_called()

    def test_fill_starts_one_runner_per_free_slot_and_no_more(self):
        self.assertEqual(self.fill(), 2)
        self.assertEqual(self.popen.call_count, 2)
        recs = dispatch_state.read_all(self.cfg.state_dir)
        self.assertEqual([(r["item"], r["lane"], r["runner_pid"]) for r in recs],
                         [("one", "dispatch1", 101), ("two", "dispatch2", 102)])
        with mock.patch("agent_tools.lane_status.alive", return_value=True):
            self.assertEqual(self.fill(), 0)
        self.assertIn("three: sonnet low -> blocked: all 2 job slots", "\n".join(self.said))

    def test_dry_run_prints_the_plan_and_command_lines_and_starts_nothing(self):
        self.assertEqual(self.fill(dry=True), 0)
        self.popen.assert_not_called()
        self.assertEqual(dispatch_state.read_all(self.cfg.state_dir), [])
        text = "\n".join(self.said)
        self.assertIn("one: sonnet high -> starts", text)
        self.assertIn("would run: agent -p --model sonnet --effort high", text)

    def test_the_stop_switch_a_failed_fetch_and_low_memory_start_nothing(self):
        with mock.patch("tasks.stop_writes.reason", return_value="STOP_WRITES is set"):
            self.assertEqual(self.fill(), 0)
        self.assertIn("fill starts nothing: STOP_WRITES is set", self.said[-1])
        self.assertEqual(self.fill(run=lambda *a, **k: completed("", 1, "no route")), 0)
        self.assertIn("could not be fetched", self.said[-1])
        self.assertEqual(self.fill(free=lambda: 2.0, ), 2)
        self.said.clear()
        self.cfg = self.cfg._replace(min_free_gb=8.0, state_dir=self.cfg.state_dir / "other")
        self.assertEqual(self.fill(free=lambda: 1.0), 0)
        self.assertIn("min_free_gb", "\n".join(self.said))
        self.assertEqual(self.popen.call_count, 2)

    def test_status_prints_one_line_per_job_and_a_dead_runner_is_lost(self):
        rec = dispatch_state.new_record("one", "task", "t", "sonnet", "low", False, None)
        rec["runner_pid"] = 9
        dispatch_state.write(self.cfg.state_dir, rec)
        lines = []
        dispatch.status(self.cfg, lines.append, alive=lambda pid: False)
        self.assertEqual(len(lines), 2)
        self.assertTrue(lines[0].startswith("counts: "))
        self.assertEqual(lines[1], "denials: 0 in 1 jobs, 0.00 per job; last 1: 0 in 1 jobs, 0.00 per job (under the 0.5 target)")
        lines.clear()
        dispatch.status(self.cfg, lines.append, alive=lambda pid: False, every=True)
        self.assertEqual(len(lines), 3)
        self.assertRegex(lines[0], r"^one task0 lost - \d+m$")
        self.assertEqual(lines[1], "counts: lost 1, unverified 0, failed 0; stops: none; armed after a hand check 0; armed by the owner 0; answered by a person 0; rechecks 0")
        self.assertTrue(lines[2].startswith("denials: "))

    def test_status_names_who_readied_a_done_jobs_pull_request(self):
        rec = dispatch_state.new_record("one", "task", "t", "sonnet", "low", False, None)
        rec.update(state="done", pr=7, readied_by="ann")
        dispatch_state.write(self.cfg.state_dir, rec)
        lines = []
        dispatch.status(self.cfg, lines.append, alive=lambda pid: False, every=True)
        self.assertRegex(lines[0], r"^one task0 done #7 \d+m; readied by ann$")


class Events(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.cfg = make_config(Path(self.tmp.name))
        self.said, self.sent = [], []
        self.popen = mock.Mock(return_value=SimpleNamespace(pid=77))

    def handle(self, number, hub, rec=None):
        if rec:
            dispatch_state.write(self.cfg.state_dir, rec)
        return dispatch.handle_pull(self.cfg, number, self.said.append, hub,
                                    lambda key, text: self.sent.append(text) or text, self.popen)

    def test_a_pull_request_that_is_not_a_jobs_is_refused(self):
        self.assertEqual(self.handle(9, FakeHub()), 1)

    def test_a_green_armed_pull_request_becomes_merge_ready_and_is_reported_once(self):
        hub = FakeHub(raw_pull(armed=True))
        self.handle(7, hub, job(state="armed"))
        self.assertEqual(dispatch_state.read_all(self.cfg.state_dir)[0]["state"], "merge-ready")
        self.assertIn("merge-ready (auto-merge armed)", self.sent[0])

    def test_a_ready_clear_pull_request_is_armed_by_the_handler_and_a_red_one_gets_a_fix_job(self):
        hub = FakeHub(raw_pull())
        self.handle(7, hub, job())
        self.assertEqual(hub.calls.count("arm 7"), 1)
        red = FakeHub(raw_pull(rollup=[{"status": "COMPLETED", "conclusion": "FAILURE"}]))
        self.handle(7, red, job(state="armed"))
        self.popen.assert_called_once()
        self.assertIn("fix job 1 for #7 started: red", self.said[-1])

    def test_an_approved_green_pull_request_with_an_open_held_item_gets_a_fix_job_and_one_without_stays_ready(self):
        self.cfg = make_config(Path(self.tmp.name), arm="hold")
        line = "blocker core/include/operation.h:12: dump.h reads past the end"
        for items, started in (([line], 1), ([], 0)):
            with self.subTest(items=items), mock.patch.object(dispatch_end, "held_items", return_value=items):
                self.popen.reset_mock()
                shutil.rmtree(self.cfg.state_dir, ignore_errors=True)
                self.handle(7, FakeHub(raw_pull(review="APPROVED")), job(state="ready"))
                self.assertEqual(self.popen.call_count, started)
        self.assertIn("fix job 1 for #7 started: held: 1 review items hold at the head: " + line, self.said[0])
        self.assertIn("ready", self.said[1])

    def test_a_held_item_counts_against_fix_rounds_for_a_safety_pull_request_too(self):
        with mock.patch.object(dispatch_end, "held_items", return_value=["blocker a.py:1: x"]):
            fixes = [dispatch_state.new_record("x", "fix", "do x", "sonnet", "high", False, None, n) for n in (1, 2)]
            for rec in fixes:
                dispatch_state.write(self.cfg.state_dir, rec)
            self.handle(7, FakeHub(raw_pull()), job(state="ready", round=3))
            self.assertIn("blocked: held: 1 review items", self.said[-1])
            self.popen.assert_not_called()
            self.handle(7, FakeHub(raw_pull()), job(state="ready", safety=True, round=3))
            self.assertIn("blocked: held: 1 review items", self.said[-1])

    def test_held_items_are_the_holding_ones_of_the_latest_review_at_the_head_blockers_first_and_unreadable_records_hold_nothing(self):
        items = [review.Item("nit", "b.py", "q", "nit claim", "h", True, review.HOLDS, 3),
                 review.Item("blocker", "a.py", "q", "big   claim", "h", True, review.HOLDS, 9),
                 review.Item("blocker", "d.py", "q", "from before", "old", False, review.HOLDS, 5),
                 review.Item("blocker", "c.py", "q", "gone", "h", True, review.QUOTE_GONE, None)]
        pull = dispatch_hub._pull(raw_pull())
        head = pull["head"]
        with mock.patch.object(review, "project"), mock.patch.object(review, "repo_at"), mock.patch.object(
                review, "posted", return_value=[{}]), mock.patch.object(
                review, "report", return_value=SimpleNamespace(items=items, latest={"head": head})):
            self.assertEqual(dispatch_end.held_items(self.cfg, pull), ["blocker a.py:9: big claim", "nit b.py:3: nit claim"])
        with mock.patch.object(review, "project"), mock.patch.object(review, "repo_at"), mock.patch.object(
                review, "posted", return_value=[{}]), mock.patch.object(
                review, "report", return_value=SimpleNamespace(items=items, latest={"head": "z" * 40})):
            self.assertEqual(dispatch_end.held_items(self.cfg, pull), [])
        with mock.patch.object(review, "posted", return_value=[]):
            self.assertEqual(dispatch_end.held_items(self.cfg, pull), [])

    def stored(self):
        return dispatch_state.read_all(self.cfg.state_dir)[0]

    def test_an_unverified_task_job_gets_its_end_check_again_when_its_pull_request_has_an_event(self):
        down = FakeHub(raw_pull(draft=True))
        down.down = True
        rec = job(state="unverified", pr=None, head=None)
        self.assertEqual(self.handle(7, down, rec), 1)
        hub = FakeHub(raw_pull(draft=True))
        self.handle(7, hub)
        self.assertEqual((self.stored()["state"], self.stored()["pr"], self.stored()["rechecks"]), ("draft", 7, 1))

    def test_an_unverified_task_job_whose_pull_request_targets_main_is_set_back_or_blocked_at_its_recheck_and_never_kept_as_a_draft(self):
        self.cfg = make_config(Path(self.tmp.name), trunk="dev")
        for error, state, base in (("", "draft", "dev"), ("denied", "blocked", "main")):
            with self.subTest(error):
                hub = FakeHub(raw_pull(draft=True, base="main"))
                hub.base_error = error
                self.handle(7, hub, job(state="unverified", pr=None, head=None))
                self.assertEqual(self.stored()["state"], state)
                self.assertEqual(hub.pulls[7]["baseRefName"], base)
                self.assertFalse([c for c in hub.calls if c.startswith("arm")])

    def test_an_unverified_fix_job_turns_merge_ready_on_a_later_event_and_counts_each_recheck(self):
        down = FakeHub(raw_pull(armed=True))
        down.down = True
        self.handle(7, down, job(state="unverified", kind="fix"))
        self.assertEqual((self.stored()["state"], self.stored()["rechecks"]), ("unverified", 1))
        self.handle(7, FakeHub(raw_pull(armed=True)))
        self.assertEqual((self.stored()["state"], self.stored()["rechecks"]), ("merge-ready", 2))
        self.assertIn("merge-ready", self.sent[0])

    def test_the_recheck_stops_at_fix_rounds_and_tells_report_to_once(self):
        hub = FakeHub(raw_pull(armed=True))
        self.handle(7, hub, job(state="unverified", kind="fix", rechecks=self.cfg.fix_rounds))
        self.handle(7, hub)
        self.assertEqual((self.stored()["state"], self.stored()["rechecks"]), ("unverified", self.cfg.fix_rounds))
        self.assertEqual(len(self.sent), 1)
        self.assertEqual(hub.calls, [])

    def test_a_recheck_under_hold_reports_ready_and_never_arms(self):
        self.cfg = make_config(Path(self.tmp.name), arm="hold")
        hub = FakeHub(raw_pull())
        self.handle(7, hub, job(state="unverified", kind="fix"))
        self.assertEqual(self.stored()["state"], "ready")
        self.assertNotIn("arm 7", hub.calls)

    def test_a_running_job_is_left_alone(self):
        hub = FakeHub(raw_pull())
        self.handle(7, hub, job(state="running"))
        self.assertEqual(hub.calls, [])

    def test_a_merged_pull_request_frees_its_worktree_and_is_reported_as_landed(self):
        tree = Path(self.tmp.name) / "tree"
        tree.mkdir()
        rec = job(state="armed", worktree=str(tree))
        records = [rec]
        calls = []
        dispatch.sweep(self.cfg, records, FakeHub(raw_pull(state="MERGED")), lambda k, t: self.sent.append(t), self.said.append,
                       lambda cmd, **kw: calls.append(cmd) or completed())
        self.assertEqual(rec["state"], "merged")
        self.assertEqual(calls[-1][-3:], ["remove", "--force", str(tree)])
        self.assertTrue(all("branch" not in c for c in calls))
        self.assertIn("drop its line from the roadmap", self.sent[0])


def setUpModule():
    dispatch_fakes.unguarded()


if __name__ == "__main__":
    unittest.main()
