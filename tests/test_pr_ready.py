"""Tests of draft-until-clean (ADR-0135): pr-watch reads a draft, never approves it, and makes it ready once the review at the head holds nothing and the light checks passed."""

import clean_env  # noqa: F401  # isort: skip
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

TESTS = Path(__file__).resolve().parent
for p in (TESTS.parent, TESTS):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from tasks import (  # noqa: E402
    dispatch_acts,
    dispatch_end,
    dispatch_mark,
    dispatch_state,
    main_precheck,
    pr_check_pass,
    pr_github,
    pr_hand_check,
    pr_open_items,
    pr_ready,
    pr_ready_merge,
    pr_review,
    pr_rules,
    pr_sweep_hold,
    pr_watch,
    stop_writes,
)
from tasks.board import TaskError  # noqa: E402
from tasks.dispatch_config import DispatchError  # noqa: E402
from tasks.pr_github import Checks  # noqa: E402
from tasks.projects import Project, ProjectError, load_project  # noqa: E402
from test_pr_review import FakeGh, PullTestCase, blocker  # noqa: E402
from test_pr_watch import TASK  # noqa: E402
from tests.dispatch_fakes import FakeHub, make_config, raw_pull  # noqa: E402

LIGHT = ["scope", "cited-tests", {"name": "workflow-check", "skipped_ok": True}]
DRAFTS = {"drafts": "review_then_ready", "light_checks": LIGHT}


class DraftGh(FakeGh):
    """FakeGh that also answers the ready mutation and can move the head once the checks are read."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.readied, self.ready_took, self.move_to = [], True, None
        self.pull["node_id"] = "PR_node"
        self.pull["draft"] = True
        self.files = {5: ["core/a.cpp"]}

    def __call__(self, args, input=None, capture_output=True, env=None, check=False, timeout=None):
        path = args[-1]
        if path.partition("?")[0].endswith("/files"):
            number = int(path.partition("?")[0].split("/")[-2])
            if self.files.get(number, []) is None:
                return SimpleNamespace(returncode=1, stdout=b"", stderr=b"HTTP 502: Bad Gateway")
            listed = [{"filename": name} for name in self.files.get(number, [])]
            return SimpleNamespace(returncode=0, stdout=json.dumps(listed).encode(), stderr=b"")
        if args[2] == "graphql" and "markPullRequestReadyForReview" in args[4]:
            self.readied.append(args[-1])
            self.pull["draft"] = not self.ready_took
            body = {"data": {"markPullRequestReadyForReview": {
                "pullRequest": {"isDraft": self.pull["draft"]}}}}
            return SimpleNamespace(returncode=0, stdout=json.dumps(body).encode(), stderr=b"")
        out = super().__call__(args, input, capture_output, env, check)
        if self.move_to and args[-1].partition("?")[0].endswith("/status"):
            self.pull["head"]["sha"] = self.move_to
        return out


def run(name, conclusion, status="completed", suite=1):
    return {"id": suite, "name": name, "status": status, "conclusion": conclusion,
            "started_at": "2026-12-16T10:00:00Z", "app": {"slug": "github-actions"},
            "check_suite": {"id": suite}}


class LightChecksTests(unittest.TestCase):

    def test_a_draft_is_cleared_only_by_every_light_check_passed_and_nothing_red_or_pending(self):
        light = (("scope", False), ("workflow-check", True))
        ok = ["scope=success", "workflow-check=skipped", "Analyze (actions)=success"]
        cases = [
            ("all passed", Checks(ok, [], [], []), None),
            ("a non-light check skipped", Checks(ok + ["fuzz=skipped"], [], [], []), None),
            ("a light check missing", Checks(["scope=success"], [], [], []),
             "light check workflow-check has not run"),
            ("a light check skipped where not allowed",
             Checks(["scope=skipped", "workflow-check=success"], [], [], []),
             "light check scope is skipped"),
            ("a light check neutral where not allowed",
             Checks(["scope=neutral", "workflow-check=success"], [], [], []),
             "light check scope is neutral"),
            ("a check failed", Checks(ok, [], ["Analyze (actions)=failure"], []),
             "failed Analyze (actions)=failure"),
            ("a check canceled", Checks(ok, [], ["fuzz=cancelled"], []), "failed fuzz=cancelled"),
            ("a check pending", Checks(ok, ["win-build=queued"], [], []),
             "waiting on checks: 1 queued"),
        ]
        for name, checks, why in cases:
            with self.subTest(name):
                self.assertEqual(pr_ready.light_why(checks, light), why)


def git(root, *args):
    done = subprocess.run(["git", "-C", str(root), "-c", "user.name=t", "-c", "user.email=t@t", *args],
                          capture_output=True, check=True)
    return done.stdout.decode("utf-8").strip()


class StubGh:
    """The two reads overlap_why makes: the open pull requests, each with its head, and each one's changed files."""

    def __init__(self, files, bases=None, heads=None):
        self.files = files
        self.bases = bases or {}
        self.heads = heads or {}

    def pulls(self):
        return [{"number": n, "base_ref": self.bases.get(n, "dev"), "head": self.heads.get(n)}
                for n in sorted(self.files)]

    def pull_files(self, number):
        return self.files[number]


SEVEN = "".join(f"{n}\n" for n in range(1, 8))


class OverlapTests(unittest.TestCase):
    """Real git: dev's first commit, a branch per pull request off it, and dev moved on in trunk.txt, which the
    off-trunk branches alone change too, so those two conflict with the trunk alone; every merge is read on the
    trunk's current head. The remote is a clone of it with one more branch, remote-only, whose head the clone lacks
    until it is fetched."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name) / "clone"
        self.root.mkdir()
        git(self.root, "init", "-q", "-b", "dev")
        fork = self.commit(self.root, {"a.cpp": SEVEN, "gen/list.json": SEVEN})
        self.heads = {}
        mine = {"a.cpp": "one\n" + SEVEN[2:], "gen/list.json": "one\n" + SEVEN[2:]}
        for name, files in [("mine", mine), ("mine-off-trunk", {**mine, "trunk.txt": "mine\n"}),
                            ("clean", {"a.cpp": SEVEN[:-2] + "seven\n"}),
                            ("conflict", {"a.cpp": "uno\n" + SEVEN[2:]}),
                            ("bound", {"gen/list.json": SEVEN[:-2] + "seven\n"}),
                            ("off-trunk", {"a.cpp": SEVEN[:-2] + "seven\n", "trunk.txt": "theirs\n"})]:
            git(self.root, "checkout", "-q", "-b", name, fork)
            self.heads[name] = self.commit(self.root, files)
        git(self.root, "checkout", "-q", "dev")
        self.trunk = self.commit(self.root, {"trunk.txt": "dev moved\n"})
        self.origin = Path(tmp.name) / "origin"
        git(tmp.name, "clone", "-q", str(self.root), str(self.origin))
        git(self.origin, "checkout", "-q", "-b", "remote-only", fork)
        self.heads["remote-only"] = self.commit(self.origin, {"a.cpp": SEVEN[:-2] + "VII\n"})
        git(self.origin, "checkout", "-q", "-b", "mine-remote-only", fork)
        self.heads["mine-remote-only"] = self.commit(self.origin, {"a.cpp": "first\n" + SEVEN[2:]})
        self.proj = Project(name="demo", root=self.root, order_bound=("gen/**",))

    def commit(self, root, files):
        for path, text in files.items():
            (root / path).parent.mkdir(parents=True, exist_ok=True)
            (root / path).write_text(text, encoding="utf-8", newline="\n")
        git(root, "add", "-A")
        git(root, "commit", "-q", "-m", "c")
        return git(root, "rev-parse", "HEAD")

    def why(self, files, heads, bases=None, trunk=None, **kw):
        trunks = []

        def trunk_of(proj, base):
            trunks.append(base)
            return self.trunk if trunk is None else trunk
        shas = {n: self.heads.get(h, h) for n, h in {5: "mine", **heads}.items()}
        with mock.patch.object(main_precheck, "remote_url", return_value=str(self.origin)):
            why = pr_ready.overlap_why(StubGh(files, bases, shas), self.proj,
                                       {"number": 5, "base_ref": "dev", "head": shas[5]}, trunk_of=trunk_of, **kw)
        self.assertLessEqual(len(trunks), 1)
        return why

    def test_a_draft_waits_only_for_an_earlier_open_pull_request_it_shares_a_file_with_and_conflicts_with(self):
        waits = "waits for #3, open before it and changing "
        mine = ["a.cpp", "gen/list.json"]
        off = {5: "mine-off-trunk"}
        cases = [
            ("no other pull request", {5: mine}, {}, None),
            ("an earlier one with other files", {3: ["b.cpp"], 5: mine}, {3: "f" * 40}, None),
            ("a later one sharing a file", {5: mine, 7: ["a.cpp"]}, {7: "conflict"}, None),
            ("an earlier one sharing a file and merging clean on the trunk", {3: ["a.cpp"], 5: mine},
             {3: "clean"}, None),
            ("an earlier one sharing a file and conflicting on the trunk", {3: ["a.cpp"], 5: mine},
             {3: "conflict"}, f"{waits}a.cpp, where the two conflict on dev at {self.trunk[:7]}"),
            ("of two earlier ones the clean one holds nothing", {2: ["a.cpp"], 3: ["a.cpp"], 5: mine},
             {2: "clean", 3: "conflict"}, f"{waits}a.cpp, where the two conflict on dev at {self.trunk[:7]}"),
            ("a draft that conflicts with the trunk alone and shares a clean file with an earlier one",
             {3: ["a.cpp"], 5: mine + ["trunk.txt"]}, {3: "clean", **off}, None),
            ("a draft that conflicts with the trunk alone is held only for the earlier one's conflict",
             {3: ["a.cpp"], 5: mine + ["trunk.txt"]}, {3: "conflict", **off},
             f"{waits}a.cpp, where the two conflict on dev at {self.trunk[:7]}"),
            ("an earlier one changing an order-bound file that merges clean", {3: ["gen/list.json"], 5: mine},
             {3: "bound"}, f"{waits}gen/list.json, which the project lists as order-bound"),
            ("an earlier head the clone lacks, fetched from the remote and merging clean", {3: ["a.cpp"], 5: mine},
             {3: "remote-only"}, None),
            ("an earlier head the remote does not give", {3: ["a.cpp"], 5: mine}, {3: "f" * 40},
             f"{waits}a.cpp, and the merge of the two on dev could not be read: fffffff is not in the clone and "
             "could not be fetched: git fetch "),
            ("an earlier head that conflicts with the trunk itself", {3: ["a.cpp"], 5: mine}, {3: "off-trunk"},
             f"{waits}a.cpp, and the merge of the two on dev could not be read: "
             f"{self.heads['off-trunk'][:7]} itself conflicts with the trunk at {self.trunk[:7]} in trunk.txt"),
            ("an earlier one with no head", {3: ["a.cpp"], 5: mine}, {},
             f"{waits}a.cpp, and the merge of the two on dev could not be read: the head of #3 is not known"),
            ("an earlier one whose files are cut short", {3: None, 5: mine}, {}, "the changed files of #3 could not be listed"),
            ("its own files cut short", {5: None}, {}, "the changed files of #5 could not be listed"),
            ("an earlier one into another base conflicting", {3: ["a.cpp"], 5: mine}, {3: "conflict"}, None,
             {3: "release-1"}),
            ("an earlier one into another base with files cut short", {3: None, 5: mine}, {}, None,
             {3: "release-1"}),
        ]
        for name, files, heads, why, *bases in cases:
            with self.subTest(name):
                got = self.why(files, heads, *bases)
                self.assertEqual(got if why is None else got and got[:len(why)], why)

    def test_a_trunk_or_scratch_repo_that_cannot_be_read_holds_a_shared_file_and_not_a_disjoint_one(self):
        unread = "waits for #3, open before it and changing a.cpp, and the merge of the two on dev could not be read: "
        reverse = "; to let #5 go first instead, hold #3 for merge order: dispatch mark 3 --as held (it takes a dispatcher job's pull request only)"
        self.assertEqual(self.why({3: ["a.cpp"], 5: ["a.cpp"]}, {3: "clean"}, trunk=""),
                         unread + "dev's head could not be read" + reverse)
        self.assertIsNone(self.why({3: ["b.cpp"], 5: ["a.cpp"]}, {3: "clean"}, trunk=""))
        with mock.patch.object(pr_ready_merge.tempfile, "TemporaryDirectory", side_effect=OSError("no space left")):
            self.assertEqual(self.why({3: ["a.cpp"], 5: ["a.cpp"]}, {3: "clean"}), unread + "no space left" + reverse)

    def test_a_json_file_changed_in_separate_entries_holds_nothing_and_a_shared_entry_or_one_that_does_not_parse_holds(self):
        text = '{"limits": {"x": 1, "y": 2},\n "models": [\n  {"id": "a", "n": 1},\n  {"id": "b", "n": 2}\n ]}\n'
        texts = {"cfg/m.json": text, "cfg/broken.json": "// not JSON\n" + text}
        trunk = self.commit(self.root, texts)
        last = '  {"id": "b", "n": 2}\n'
        add_c, add_d = (last, last[:-1] + ',\n  {"id": "c", "n": 3}\n'), (last, last[:-1] + ',\n  {"id": "d", "n": 4}\n')
        cases = [
            ("separate ids appended to one list of objects", "cfg/m.json", add_c, add_d, False),
            ("separate keys of one object on one line", "cfg/m.json", ('"x": 1', '"x": 5'), ('"y": 2', '"y": 6'), False),
            ("one id changed by both", "cfg/m.json", ('"n": 1', '"n": 5'), ('"n": 1', '"n": 6'), True),
            ("separate ids in a file that does not parse", "cfg/broken.json", add_c, add_d, True),
        ]
        for i, (name, path, theirs, mine, holds) in enumerate(cases):
            with self.subTest(name):
                shas = []
                for side, (old, new) in (("theirs", theirs), ("mine", mine)):
                    git(self.root, "checkout", "-q", "-b", f"json-{i}-{side}", trunk)
                    shas.append(self.commit(self.root, {path: texts[path].replace(old, new)}))
                git(self.root, "checkout", "-q", "dev")
                got = self.why({3: [path], 5: [path]}, {3: shas[0], 5: shas[1]}, trunk=trunk)
                hold = f"waits for #3, open before it and changing {path}, where the two conflict on dev at {trunk[:7]}"
                self.assertEqual(got and got[:len(hold)], hold if holds else None)

    def test_the_dispatchers_arm_holds_on_an_overlap_by_the_same_rule(self):
        waits = "overlap: waits for #3, open before it and changing "
        cases = [
            ("a clean overlap arms", ["a.cpp"], "clean", "dev", ("armed", "auto-merge armed")),
            ("an order-bound file holds", ["gen/list.json"], "bound", "dev",
             ("held", f"{waits}gen/list.json, which the project lists as order-bound")),
            ("a conflict holds", ["a.cpp"], "conflict", "dev",
             ("held", f"{waits}a.cpp, where the two conflict on dev at {self.trunk[:7]}")),
            ("a merge that cannot be read holds", ["a.cpp"], "f" * 40, "dev",
             ("held", f"{waits}a.cpp, and the merge of the two on dev could not be read: fffffff is not in the clone")),
            ("a conflict into another base arms", ["a.cpp"], "conflict", "release-1", ("armed", "auto-merge armed")),
            ("a clean overlap arms when the job's own head is fetched from the remote", ["a.cpp"], "clean", "dev",
             ("armed", "auto-merge armed"), "mine-remote-only"),
        ]
        for name, theirs, head, base, (state, note), *own in cases:
            mine = self.heads[own[0] if own else "mine"]
            with self.subTest(name), tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp, \
                    mock.patch.object(main_precheck, "remote_url", return_value=str(self.origin)), \
                    mock.patch.object(pr_ready_merge, "trunk_sha", return_value=self.trunk), \
                    mock.patch.object(dispatch_end, "load_project", return_value=self.proj), \
                    mock.patch.object(dispatch_end.pr_check_pass, "standing", return_value=None), \
                    mock.patch.object(dispatch_end.dispatch_preread, "unavailable", return_value=None), \
                    mock.patch("tasks.dispatch_safety_read.unavailable", return_value=None), \
                    mock.patch.object(dispatch_end.dispatch_hold, "arm_held", return_value=None):
                hub = FakeHub(raw_pull(5, head=mine, files=["a.cpp", "gen/list.json"], base="dev"),
                              raw_pull(3, head=self.heads.get(head, head), files=theirs, base=base))
                rec = {"head": mine, "safety": False, "state": "ready", "item": "x"}
                out = dispatch_end.settle(make_config(Path(tmp)), hub, rec, hub.view(5), [hub.view(3)])
                self.assertEqual((out["state"], out["note"][:len(note)]), (state, note))

    def marks(self, how, cfg):
        """The dispatcher's records of #3 after `how`: held by `dispatch mark`, held and cleared, an unreadable record file,
        a mark that is neither folded nor held, folded, or a mark on another pull request."""
        job = dispatch_state.new_record("x", "task", "do x", "opus", "medium", False, None, 0)
        job.update(state="ready", pr=3)
        other = {**job, "item": "y", "pr": 4}
        said = lambda text: None  # noqa: E731
        if how == "unreadable":
            (cfg.state_dir / "jobs").mkdir(parents=True)
            (cfg.state_dir / "jobs" / "broken-0.json").write_text("{not json", encoding="utf-8")
            dispatch_state.write(cfg.state_dir, {**job, "cap_skip": "held"})
            return
        dispatch_state.write(cfg.state_dir, {**job, "cap_skip": "bogus"} if how == "bad mark" else job)
        dispatch_state.write(cfg.state_dir, {**other, "cap_skip": "held"} if how == "another" else other)
        if how in ("held", "cleared"):
            dispatch_mark.mark(cfg, "3", "held", "lands after #5", False, said)
        if how == "cleared":
            dispatch_mark.mark(cfg, "x", None, "", True, said)
        if how == "folded":
            dispatch_mark.mark(cfg, "3", "folded", "", False, said)

    HOLDS = [("held", True), ("cleared", False), ("unreadable", False), ("bad mark", False), ("folded", False),
             ("another", False), ("none", False)]

    def test_an_earlier_pull_request_held_for_merge_order_is_skipped_by_the_ready(self):
        hold = f"waits for #3, open before it and changing a.cpp, where the two conflict on dev at {self.trunk[:7]}"
        reverse = "; to let #5 go first instead, hold #3 for merge order: dispatch mark 3 --as held (it takes a dispatcher job's"
        for how, skips in self.HOLDS:
            with self.subTest(how), tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp, \
                    mock.patch.object(dispatch_acts, "state_dir", return_value=make_config(Path(tmp)).state_dir):
                self.marks(how, make_config(Path(tmp)))
                skipped = []
                got = self.why({3: ["a.cpp"], 5: ["a.cpp", "gen/list.json"]}, {3: "conflict"},
                               held_of=pr_ready.held_marks(SimpleNamespace(projects_file=None), self.proj), skipped=skipped)
                if skips:
                    self.assertIsNone(got)
                    self.assertEqual(len(skipped), 1)
                    self.assertIn("#3 is held for merge order (dispatch mark --as held) and was skipped", skipped[0])
                else:
                    self.assertEqual(got and got[:len(hold) + len(reverse)], hold + reverse)
                    self.assertEqual(skipped, [])

    def test_the_dispatchers_arm_skips_an_earlier_job_pull_request_held_for_merge_order(self):
        hold = f"overlap: waits for #3, open before it and changing a.cpp, where the two conflict on dev at {self.trunk[:7]}"
        for how, skips in self.HOLDS:
            with self.subTest(how), tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp, \
                    mock.patch.object(main_precheck, "remote_url", return_value=str(self.origin)), \
                    mock.patch.object(pr_ready_merge, "trunk_sha", return_value=self.trunk), \
                    mock.patch.object(dispatch_end, "load_project", return_value=self.proj), \
                    mock.patch.object(dispatch_end.pr_check_pass, "standing", return_value=None), \
                    mock.patch.object(dispatch_end.dispatch_preread, "unavailable", return_value=None), \
                    mock.patch("tasks.dispatch_safety_read.unavailable", return_value=None), \
                    mock.patch.object(dispatch_end.dispatch_hold, "arm_held", return_value=None):
                cfg = make_config(Path(tmp))
                self.marks(how, cfg)
                hub = FakeHub(raw_pull(5, head=self.heads["mine"], files=["a.cpp", "gen/list.json"], base="dev"),
                              raw_pull(3, head=self.heads["conflict"], files=["a.cpp"], base="dev"))
                rec = {"head": self.heads["mine"], "safety": False, "state": "ready", "item": "z"}
                out = dispatch_end.settle(cfg, hub, rec, hub.view(5), [hub.view(3)])
                if skips:
                    self.assertEqual(out["state"], "armed")
                    self.assertIn("auto-merge armed; overlap: #3 is held for merge order (dispatch mark --as held) and was "
                                  "skipped", out["note"])
                else:
                    self.assertEqual(out["state"], "held")
                    self.assertTrue(out["note"].startswith(hold + "; to let #5 go first instead, hold #3 for merge order: "
                                                                  "dispatch mark 3 --as held"), out["note"])
                    self.assertNotIn("skipped", out["note"])

    def arm_settle(self, cfg, others, **patches):
        """dispatch_end.settle of #5 against `others` (a list of a hub's views, built by the caller from #3's raw pull)."""
        hub = FakeHub(raw_pull(5, head=self.heads["mine"], files=["a.cpp"], base="dev"),
                      raw_pull(3, head=self.heads["conflict"], files=["a.cpp"], base="dev"))
        rec = {"head": self.heads["mine"], "safety": False, "state": "ready", "item": "z"}
        with mock.patch.object(main_precheck, "remote_url", return_value=str(self.origin)), \
                mock.patch.object(pr_ready_merge, "trunk_sha", return_value=self.trunk), \
                mock.patch.object(dispatch_end, "load_project", return_value=self.proj), \
                mock.patch.object(dispatch_end.pr_check_pass, "standing", return_value=None), \
                mock.patch.object(dispatch_end.dispatch_preread, "unavailable", return_value=None), \
                mock.patch("tasks.dispatch_safety_read.unavailable", return_value=None), \
                mock.patch.object(dispatch_end.dispatch_hold, "arm_held", return_value=patches.get("arm_held")), \
                mock.patch.object(dispatch_end.pr_sweep_hold, "why", return_value=patches.get("sweep")), \
                mock.patch.object(hub, "arm", side_effect=patches.get("arm_error")):
            return dispatch_end.settle(cfg, hub, rec, hub.view(5), others(hub))

    def test_the_arm_says_how_to_set_the_reverse_order_for_a_pull_request_it_could_not_read(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            out = self.arm_settle(make_config(Path(tmp)), lambda hub: [{**hub.view(3), "unread": True}])
        self.assertEqual((out["state"], out["note"]),
                         ("held", "overlap: #3 could not be read, held until it can" + pr_ready._reverse(3, 5)))

    def test_every_note_of_the_arm_after_the_overlap_names_the_earlier_pull_request_it_skipped(self):
        skip = "; overlap: #3 is held for merge order (dispatch mark --as held) and was skipped"
        cases = [("a hold on the arm", {"arm_held": "release 4"}, "ready", "arming release 4; it is armed when the hold is lifted"),
                 ("a sweep hold", {"sweep": "held: sweep"}, "held", "held: sweep"),
                 ("an arm GitHub refuses", {"arm_error": dispatch_end.HubError("refused")}, "blocked", "no auto-merge: refused")]
        for name, patches, state, note in cases:
            with self.subTest(name), tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
                cfg = make_config(Path(tmp))
                self.marks("held", cfg)
                out = self.arm_settle(cfg, lambda hub: [hub.view(3)], **patches)
                self.assertEqual((out["state"], out["note"][:len(note)]), (state, note))
                self.assertTrue(out["note"].endswith(skip + ": it cannot land first, so #5 does not wait for it"), out["note"])

    def test_order_bound_globs_match_by_path_part(self):
        proj = Project(name="demo", root=self.root, order_bound=("gen/**", "scripts/*.json"))
        self.assertEqual(proj.order_bound_of(["gen/a/b.json", "scripts/mut.json", "scripts/x/mut.json", "gen.json"]),
                         ["gen/a/b.json", "scripts/mut.json"])


class CleanDraftReviewTests(unittest.TestCase):

    def test_only_the_comment_a_draft_approval_became_is_a_clean_review(self):
        said = f"Not an approval: {pr_review.DRAFT_REASON}"
        cases = [("the draft comment", {"event": "COMMENT", "body": said}, True),
                 ("a comment for another reason",
                  {"event": "COMMENT", "body": "Not every quote could be checked."}, False),
                 ("a request for changes", {"event": "REQUEST_CHANGES", "body": said}, False),
                 ("no review", None, False)]
        for name, review, clean in cases:
            with self.subTest(name):
                self.assertEqual(pr_review.draft_clean(review), clean)


class ConfigTests(PullTestCase):

    def load(self, **fields):
        self.configure(**fields)
        return load_project("demo", self.projects)

    def test_the_drafts_flag_and_the_light_checks_are_checked_when_the_project_loads(self):
        light = (("scope", False), ("cited-tests", False), ("workflow-check", True))
        cases = [("review_then_ready", True, True), ("review_only", True, False), (None, False, False)]
        for value, reviewed, readies in cases:
            with self.subTest(value):
                proj = self.load(**{**DRAFTS, "drafts": value})
                self.assertEqual((proj.draft_ready, proj.draft_readies), (reviewed, readies))
                self.assertEqual(proj.light_checks, light)
        self.configure(drafts=None, light_checks=[])
        with self.assertRaisesRegex(ProjectError, 'drafts takes "review_then_ready" or "review_only"'):
            self.load(drafts="always", light_checks=["scope"])
        self.configure(drafts=None, light_checks=[])
        bad = [{"drafts": "always", "light_checks": ["scope"]}, {"drafts": "review_then_ready"},
               {"drafts": "review_only"}, {"drafts": "review_only", "light_checks": []},
               {"drafts": "review_then_ready", "light_checks": []},
               {"drafts": "review_then_ready", "light_checks": [{"name": "scope", "skip": True}]},
               {"drafts": "review_then_ready", "light_checks": [{"name": "scope", "skipped_ok": 1}]},
               {"drafts": "review_then_ready", "light_checks": [7]}]
        for fields in bad:
            with self.subTest(fields), self.assertRaises(ProjectError):
                self.load(**fields)
            self.configure(drafts=None, light_checks=[])

    def test_order_bound_loads_as_a_list_of_globs(self):
        self.assertEqual(self.load(order_bound=["gen/**", "scripts/*.json"]).order_bound, ("gen/**", "scripts/*.json"))
        for bad in ("gen/**", [""], [7]):
            with self.subTest(bad), self.assertRaisesRegex(ProjectError, "order_bound takes a list of non-empty strings"):
                self.load(order_bound=bad)


class DraftFlowTests(PullTestCase):

    def setUp(self):
        super().setUp()
        self.fake = DraftGh(self.head, self.main_tip)
        self.gh = pr_github.GitHub("owner/demo", token="t", run=self.fake)
        self.configure(worktrees="trees", **DRAFTS)
        self.light("scope", "cited-tests", "workflow-check")

    def light(self, *names):
        self.fake.status["statuses"] = [{"context": n, "state": "success"} for n in names]

    def watch(self):
        return pr_watch.watch_once(self.board, "demo", self.gh)

    def record(self):
        path = pr_review.record_path(self.board, "owner/demo", 5, self.fake.pull["head"]["sha"])
        return json.loads(path.read_text(encoding="utf-8"))

    def read_answered(self, items=None):
        line, = self.watch()
        self.assertRegex(line, rf"^#5 submitted: read {TASK} at {self.head[:12]}")
        self.answer(line.split()[3], items or [])

    def posted_events(self):
        return [body["event"] for body in self.fake.posted]

    def test_a_draft_with_a_clean_review_and_passed_light_checks_is_made_ready_once(self):
        self.read_answered()
        line, = self.watch()
        self.assertEqual(
            line, f"#5 posted: COMMENT at {self.head[:12]}; ready: made ready for review at "
            f"{self.head[:12]}")
        self.assertEqual((self.posted_events(), self.fake.readied), (["COMMENT"], ["id=PR_node"]))
        self.assertIn(pr_review.DRAFT_REASON, self.fake.posted[0]["body"])
        self.fake.pull["draft"] = True
        line, = self.watch()
        self.assertIn("made ready at", line)
        self.assertEqual(len(self.fake.readied), 1)

    def test_the_ready_move_runs_as_the_users_own_login_and_is_on_the_dispatchers_record_first(self):
        state, seen, fake = self.tmp / "dispatch-state", [], self.fake

        def run(args, **kw):
            moves = args[2] == "graphql" and "markPullRequestReadyForReview" in args[4]
            seen.append(("ready" if moves else args[2], kw["env"]))
            return fake(args, **kw)
        self.gh._run = run
        self.read_answered()
        job = {**dispatch_state.new_record("x", "task", "do it", "sonnet", "high", False, None), "state": "ready", "pr": 5,
               "head": self.head, "pre_read": {"state": "findings", "head": self.head,
                                               "findings": [{"file": "src/a.py", "line": 3, "severity": "blocker"}]}}
        dispatch_state.write(state, job)
        with mock.patch.dict("os.environ", {"GH_TOKEN": "t", pr_github.TOKEN_VAR: "t"}), \
                mock.patch.object(dispatch_acts, "state_dir", return_value=state):
            self.assertIn("not ready: held: the pre-read at", self.watch()[0])
            dispatch_state.write(state, {**job, "state": "dropped"})
            self.assertIn("ready: made ready", self.watch()[0])
        graphql = [env for what, env in seen if what == "ready"]
        self.assertEqual(len(graphql), 1)
        self.assertEqual([k for k in graphql[0] if k in pr_github.USER_DROPS], [])
        self.assertTrue(all(env["GH_TOKEN"] == "t" for what, env in seen if what not in ("ready", "graphql")))
        self.assertEqual([(a["pr"], a["head"], a["action"]) for a in dispatch_acts.read(state)], [(5, self.head, "ready")])

    def test_a_ready_that_cannot_be_put_on_the_dispatchers_record_is_not_made(self):
        self.read_answered()
        with mock.patch.object(dispatch_acts, "state_dir", side_effect=DispatchError("bad dispatch block")):
            line, = self.watch()
        self.assertIn("not ready: the ready could not be put on the dispatcher's action record: bad dispatch block", line)
        self.assertEqual(self.fake.readied, [])

    def test_a_ready_pull_request_is_then_approved_from_the_same_read(self):
        self.read_answered()
        self.watch()
        self.assertFalse(self.fake.pull["draft"])
        self.assertEqual(self.watch(), [f"#5 posted: APPROVE at {self.head[:12]}"])
        self.assertEqual(self.posted_events(), ["COMMENT", "APPROVE"])
        self.assertEqual(self.record()["earlier"][0]["event"], "COMMENT")

    def test_a_draft_never_gets_an_approval_even_with_every_check_green(self):
        self.read_answered()
        with mock.patch.object(GitHubReady, "ready", side_effect=pr_github.TaskError("no")):
            line, = self.watch()
        self.assertEqual(self.posted_events(), ["COMMENT"])
        self.assertIn("not ready: no", line)

    def test_a_blocker_is_a_hold_and_no_ready(self):
        self.read_answered([blocker()])
        line, = self.watch()
        self.assertEqual(self.posted_events(), ["REQUEST_CHANGES"])
        self.assertNotIn("; ready:", line)
        self.assertIn("; not ready: the review at ", line)
        self.assertEqual(self.fake.readied, [])

    def test_a_safety_draft_with_a_concern_is_made_ready_and_the_concern_is_a_follow_up(self):
        concern = blocker(severity="concern", claim="a() returns 1 where 2 is meant.")
        self.fake.pull["labels"] = [{"name": "safety"}]
        self.read_answered([concern])
        line, = self.watch()
        self.assertEqual(self.posted_events(), ["COMMENT"])
        body = self.fake.posted[0]["body"]
        self.assertNotIn("go to the owner", body)
        self.assertIn(f"a() returns 1 where 2 is meant. ({pr_rules.NO_HOLD})", body)
        self.assertIn(pr_review.DRAFT_REASON, body)
        self.assertIn("; ready: made ready", line)
        self.assertEqual(self.fake.readied, ["id=PR_node"])

    def test_a_safety_draft_with_a_blocker_is_no_ready(self):
        self.fake.pull["labels"] = [{"name": "safety"}]
        self.read_answered([blocker()])
        self.watch()
        self.assertEqual((self.posted_events(), self.fake.readied), (["REQUEST_CHANGES"], []))

    def test_a_must_fix_item_open_at_the_head_holds_the_ready(self):
        item = pr_open_items.Item("thread", "core/a.cpp:3", "a review thread someone opened is not resolved")
        self.read_answered()
        with mock.patch.object(pr_open_items, "open_items", return_value=[item]):
            line, = self.watch()
        self.assertIn("; not ready: 1 must-fix review items are open at this head: thread core/a.cpp:3", line)
        self.assertEqual(self.fake.readied, [])
        with mock.patch.object(pr_open_items, "open_items", side_effect=TaskError("no threads")):
            self.assertIn("; not ready: the review items open at this head could not be read: no threads",
                          self.watch()[0])
        self.assertEqual(self.fake.readied, [])
        self.assertIn("; ready: made ready", self.watch()[0])

    def test_a_failed_ready_check_on_the_merge_with_the_trunk_holds_the_ready(self):
        self.read_answered()
        with mock.patch.object(pr_ready_merge, "refusal", return_value="the ready check of abc on main failed: abi"):
            line, = self.watch()
        self.assertIn("; not ready: the ready check of abc on main failed: abi", line)
        self.assertEqual(self.fake.readied, [])
        self.assertIn("; ready: made ready", self.watch()[0])

    def test_a_check_passed_by_hand_at_the_head_lets_the_ready_past_that_check_only(self):
        """A pass logged at another head, or of the other check, holds as before; one at the head is shown in the line."""
        self.read_answered()
        log = pr_check_pass.log_path(self.board.dir.parent)
        for check, refuses in (("ready-check", (pr_ready_merge, "refusal")), ("overlap", (pr_ready, "overlap_why"))):
            for at, passed, ready in ((self.head, "overlap" if check == "ready-check" else "ready-check", False),
                                      ("f" * 40, check, False), (self.head, check, True)):
                self.fake.pull["draft"], self.fake.readied = True, []
                record = self.record()
                record.pop("made_ready", None)
                pr_review._save(pr_review.record_path(self.board, "owner/demo", 5, self.head), record)
                log.write_text(json.dumps({"project": "demo", "pr": 5, "check": passed, "head": at, "reason": "r",
                                          "utc": "2026-12-28T00:00:00+00:00"}) + "\n",
                               encoding="utf-8")
                with self.subTest(check=check, at=at[:7], passed=passed), \
                        mock.patch.object(*refuses, return_value="wrongly refused"):
                    line, = self.watch()
                    self.assertEqual(bool(self.fake.readied), ready)
                    self.assertIn(f"; passed by hand at {self.head[:7]}: {check} (r)" if ready else "; not ready: wrongly refused",
                                  line)

    def test_a_pass_logged_at_the_head_is_not_taken_once_the_pull_request_is_a_safety_one(self):
        """A safety label added, or a changed file matching safety_globs, after the pass at the same head takes it back,
        as the grant would refuse it; the changed files that cannot be listed take it back too."""
        self.configure(coordination={"lane_prefix": "lane", "coordinator": "lane1", "state_dir": str(self.tmp),
                                     "safety_globs": ["app/**"], "safety_label": "safety"})
        self.read_answered()
        log = pr_check_pass.log_path(self.board.dir.parent)
        cases = [("plain", [], ["core/a.cpp"], True), ("label", [{"name": "safety"}], ["core/a.cpp"], False),
                 ("path", [], ["core/a.cpp", "app/main.cpp"], False), ("unlisted", [], None, False)]
        for check, refuses in (("ready-check", (pr_ready_merge, "refusal")), ("overlap", (pr_ready, "overlap_why"))):
            for name, labels, files, ready in cases:
                self.fake.pull.update(draft=True, labels=labels)
                self.fake.files[5], self.fake.readied = files, []
                record = self.record()
                record.pop("made_ready", None)
                pr_review._save(pr_review.record_path(self.board, "owner/demo", 5, self.head), record)
                log.write_text(json.dumps({"project": "demo", "pr": 5, "check": check, "head": self.head, "reason": "r",
                                           "utc": "2026-12-28T00:00:00+00:00"}) + "\n", encoding="utf-8")
                with self.subTest(check=check, case=name), mock.patch.object(*refuses, return_value="wrongly refused"):
                    line, = self.watch()
                    self.assertEqual(bool(self.fake.readied), ready)
                    self.assertIn("; ready: made ready" if ready else "; not ready: ", line)
                    self.assertEqual("; passed by hand at" in line, ready)
                    if not ready and name != "unlisted":
                        self.assertIn("; not ready: wrongly refused", line)

    def test_a_hand_hold_is_no_ready(self):
        self.read_answered()
        pr_watch.hold(self.board, "demo", 5, "owner reads it first")
        line, = self.watch()
        self.assertEqual(line, "#5 held: owner reads it first")
        self.assertEqual((self.posted_events(), self.fake.readied), ([], []))

    def test_a_sweeps_draft_is_no_ready_until_a_hand_check_stands_at_its_head(self):
        self.read_answered()
        self.fake.pull["body"] = "Nightly sweep branch `chore/llmorch-prune-tests-2026-12-29`.\n\n- test: fold"
        line, = self.watch()
        self.assertIn(f"; not ready: held: {pr_sweep_hold.SWEEP}", line)
        self.assertEqual(self.fake.readied, [])
        pr_hand_check.record(self.board, "owner/demo", 5, self.head, "read it", [])
        line, = self.watch()
        self.assertIn(f"; ready: made ready for review at {self.head[:12]}", line)
        self.assertEqual(len(self.fake.readied), 1)

    def test_the_zero_writes_stop_blocks_the_ready_until_it_is_off(self):
        self.read_answered()
        self.light("scope", "cited-tests")
        self.assertIn("not ready: light check workflow-check has not run", self.watch()[0])
        records = self.tmp / "records"
        stop_writes.set_switch(True, None, "pause", records)
        self.light("scope", "cited-tests", "workflow-check")
        with mock.patch.dict(os.environ, {"LLMORCH_RECORDS_DIR": str(records)}):
            line, = self.watch()
        self.assertIn("; not ready: writes stopped: pr ready refused", line)
        self.assertEqual(self.fake.readied, [])
        self.assertEqual(self.watch()[0].count("ready: made ready"), 1)

    def assert_not_ready(self, arrange):
        self.read_answered()
        arrange()
        line, = self.watch()
        self.assertIn("; not ready: ", line)
        self.assertEqual(self.fake.readied, [])

    def test_an_earlier_open_pull_request_sharing_a_file_holds_the_ready_until_it_is_gone(self):
        self.fake.files = {3: ["core/a.cpp"], 5: ["core/a.cpp"]}
        self.read_answered()
        mine = self.gh.pulls()
        earlier = {"number": 3, "base_ref": mine[0]["base_ref"]}
        with mock.patch.object(pr_github.GitHub, "pulls", side_effect=[mine, [earlier] + mine]):
            line, = self.watch()
        self.assertIn("; not ready: waits for #3, open before it and changing core/a.cpp", line)
        self.assertEqual(self.fake.readied, [])
        self.assertNotIn("made_ready", self.record())
        self.assertIn("; ready: made ready", self.watch()[0])

    def test_the_pass_makes_a_draft_ready_past_an_earlier_one_held_for_merge_order_and_says_so(self):
        self.fake.files = {3: ["core/a.cpp"], 5: ["core/a.cpp"]}
        self.read_answered()
        mine = self.gh.pulls()
        earlier = {"number": 3, "base_ref": mine[0]["base_ref"]}
        state = self.tmp / "dispatch-state"
        job = dispatch_state.new_record("x", "task", "do x", "opus", "medium", False, None, 0)
        dispatch_state.write(state, {**job, "state": "ready", "pr": 3, "cap_skip": "held"})
        with mock.patch.object(pr_github.GitHub, "pulls", side_effect=[mine, [earlier] + mine]), \
                mock.patch.object(dispatch_acts, "state_dir", return_value=state):
            line, = self.watch()
        self.assertIn("; ready: made ready for review at", line)
        self.assertIn("; #3 is held for merge order (dispatch mark --as held) and was skipped", line)
        self.assertEqual(len(self.fake.readied), 1)

    def test_a_stop_after_the_overlap_passed_names_the_earlier_pull_request_it_skipped(self):
        self.fake.files = {3: ["core/a.cpp"], 5: ["core/a.cpp"]}
        self.read_answered()
        mine = self.gh.pulls()
        earlier = {"number": 3, "base_ref": mine[0]["base_ref"]}
        state = self.tmp / "dispatch-state"
        job = dispatch_state.new_record("x", "task", "do x", "opus", "medium", False, None, 0)
        dispatch_state.write(state, {**job, "state": "ready", "pr": 3, "cap_skip": "held"})
        item = pr_open_items.Item("thread", "core/a.cpp:3", "a review thread someone opened is not resolved")
        with mock.patch.object(pr_github.GitHub, "pulls", side_effect=[mine, [earlier] + mine]), \
                mock.patch.object(dispatch_acts, "state_dir", return_value=state), \
                mock.patch.object(pr_open_items, "open_items", return_value=[item]):
            line, = self.watch()
        self.assertIn("; not ready: 1 must-fix review items are open at this head: thread core/a.cpp:3: "
                      "a review thread someone opened is not resolved; #3 is held for merge order (dispatch mark --as held) and was skipped", line)
        self.assertEqual(self.fake.readied, [])

    def test_a_changed_file_list_that_cannot_be_read_stops_the_ready(self):
        self.fake.files = {5: None}
        self.assert_not_ready(lambda: None)

    def test_a_push_while_the_checks_are_read_stops_the_ready(self):
        self.assert_not_ready(lambda: setattr(self.fake, "move_to", "f" * 40))

    def test_a_light_check_missing_stops_the_ready(self):
        self.assert_not_ready(lambda: self.light("scope", "cited-tests"))

    def test_a_light_check_red_stops_the_ready(self):
        self.assert_not_ready(lambda: self.fake.status["statuses"][0].update(state="failure"))

    def test_a_check_pending_stops_the_ready(self):
        self.assert_not_ready(lambda: self.fake.status["statuses"].append(
            {"context": "win-build", "state": "pending"}))

    def test_a_skipped_light_check_passes_only_where_configured(self):
        self.light("scope")
        self.fake.runs["check_runs"] = [run("cited-tests", "skipped", suite=2),
                                        run("workflow-check", "skipped", suite=3)]
        self.read_answered()
        line, = self.watch()
        self.assertIn("light check cited-tests is skipped", line)
        self.light("scope", "cited-tests")
        self.fake.runs["check_runs"] = [run("workflow-check", "skipped", suite=3)]
        self.assertIn("; ready: made ready", self.watch()[0])

    def test_ready_that_github_does_not_take_is_no_ready_and_is_tried_again(self):
        self.fake.ready_took = False
        self.read_answered()
        self.assertIn("did not take #5 out of draft", self.watch()[0])
        self.assertNotIn("made_ready", self.record())

    def test_a_push_to_a_draft_is_read_again_and_not_reapproved_from_an_earlier_approval(self):
        self.read_answered()
        self.watch()
        self.assertEqual(self.watch(), [f"#5 posted: APPROVE at {self.head[:12]}"])
        fix = self.commit_on(self.head, "core/a.cpp", "int fixed = 1;\n")
        self.fake.pull["head"]["sha"], self.fake.pull["draft"] = fix, True
        line, = self.watch()
        self.assertRegex(line, rf"^#5 submitted: read {TASK} at {fix[:12]}")
        self.assertEqual(self.posted_events(), ["COMMENT", "APPROVE"])

    def test_the_approval_a_refused_text_withdrew_is_not_posted_again_on_a_draft(self):
        self.configure(refuse_pr_text=["Generated with"])
        self.read_answered()
        self.watch()
        self.assertEqual(self.watch(), [f"#5 posted: APPROVE at {self.head[:12]}"])
        self.fake.pull["body"] = "Counts ticks.\n\nGenerated with a tool"
        self.assertIn("posted: REQUEST_CHANGES", self.watch()[0])
        self.fake.pull.update(body="Counts ticks.", draft=True)
        line, = self.watch()
        self.assertIn("is a draft, which gets no approval", line)
        self.assertEqual(self.posted_events(), ["COMMENT", "APPROVE", "REQUEST_CHANGES"])

    def test_review_only_reviews_a_draft_and_never_makes_it_ready(self):
        self.configure(drafts="review_only")
        self.read_answered()
        why = "; not ready: this project's drafts setting is review_only, so pr-watch never makes a draft ready"
        line, = self.watch()
        self.assertTrue(line.startswith(f"#5 posted: COMMENT at {self.head[:12]}{why}"), line)
        self.assertEqual((self.posted_events(), self.fake.readied), (["COMMENT"], []))
        self.assertTrue(self.fake.pull["draft"])
        self.assertNotIn("made_ready", self.record())
        self.assertIn(why, self.watch()[0])
        self.assertNotIn("; ready:", self.watch()[0])
        self.assertEqual(self.fake.readied, [])

    def test_a_draft_whose_review_is_not_the_clean_comment_logs_why_it_is_not_made_ready(self):
        self.read_answered([blocker()])
        line, = self.watch()
        self.assertIn(f"; not ready: the review at {self.head[:12]} is a REQUEST_CHANGES, not the clean draft COMMENT",
                      line)
        self.assertEqual(self.fake.readied, [])

    def test_a_draft_with_follow_ups_only_a_held_shadow_task_and_an_unrelated_earlier_pull_is_made_ready(self):
        concern = blocker(severity="concern", claim="a() returns 1 where 2 is meant.")
        self.fake.files = {3: ["other/b.cpp"], 5: ["core/a.cpp"]}
        self.read_answered([concern])
        path = pr_review.record_path(self.board, "owner/demo", 5, self.head)
        record = json.loads(path.read_text(encoding="utf-8"))
        record["held_for"] = ["stdio"]
        record["shadow_copies"] = [{"pattern": "shadow-pr-5", "task_id": "t-shadow"}]
        pr_review._save(path, record)
        line, = self.watch()
        self.assertIn("; ready: made ready for review at", line)
        self.assertEqual(self.fake.readied, ["id=PR_node"])

    def test_review_only_reviews_the_head_again_under_the_ready_rules_once_a_person_readies_it(self):
        self.configure(drafts="review_only")
        self.read_answered()
        self.watch()
        self.fake.pull["draft"] = False
        self.assertEqual(self.watch(), [f"#5 posted: APPROVE at {self.head[:12]}"])
        self.assertEqual(self.posted_events(), ["COMMENT", "APPROVE"])
        self.assertEqual(self.record()["earlier"][0]["event"], "COMMENT")
        self.assertEqual(self.fake.readied, [])

    def test_a_blocker_on_a_review_only_draft_is_still_a_hold(self):
        self.configure(drafts="review_only")
        self.read_answered([blocker()])
        self.watch()
        self.assertEqual(self.posted_events(), ["REQUEST_CHANGES"])
        self.assertEqual(self.fake.readied, [])

    def test_a_draft_read_under_the_drafts_flag_alone_is_approved_once_a_person_readies_it(self):
        self.configure(drafts=None, light_checks=[])
        watch = lambda: pr_watch.watch_once(self.board, "demo", self.gh, drafts=True)  # noqa: E731
        line, = watch()
        self.assertRegex(line, rf"^#5 submitted: read {TASK} at {self.head[:12]}")
        self.answer(line.split()[3], [])
        self.assertEqual(watch(), [f"#5 posted: COMMENT at {self.head[:12]}; not ready: this project's drafts setting "
                                   "is unset, so pr-watch never makes a draft ready and a person does"])
        self.assertEqual(self.fake.readied, [])
        self.fake.pull["draft"] = False
        self.assertEqual(watch(), [f"#5 posted: APPROVE at {self.head[:12]}"])
        self.assertEqual(self.posted_events(), ["COMMENT", "APPROVE"])

    def test_a_project_without_the_flag_still_skips_a_draft(self):
        self.configure(drafts=None, light_checks=[])
        self.assertEqual(self.watch(), ["#5 skipped: a draft"])


GitHubReady = pr_github.GitHub


if __name__ == "__main__":
    unittest.main()
