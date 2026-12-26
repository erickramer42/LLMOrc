"""Tests of the labels pr-watch acts on (ADR-0101): a read now, a hold and its release, each answered once."""

import clean_env  # noqa: F401  # isort: skip
import json
import re
import sys
import unittest
from pathlib import Path
from unittest import mock
from urllib.parse import unquote

TESTS = Path(__file__).resolve().parent
for p in (TESTS.parent, TESTS):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from tasks import pr_github, pr_labels, pr_review, pr_rules, pr_watch  # noqa: E402
from tasks.projects import ProjectError, load_project  # noqa: E402
from test_pr_review import FakeGh, PullTestCase, blocker  # noqa: E402
from test_pr_watch import TASK  # noqa: E402
from test_tasks import _git  # noqa: E402

TOKEN = "t"
NAMES = {"release": "pr:release", "hold": "pr:hold", "reread": "pr:reread",
         "reread_full": "pr:reread-full"}
PENDING = [{"context": "ci-result", "state": "pending"}]


class LabelGh(FakeGh):
    """The fake gh with labels, issue comments and a closed-pull-request listing."""

    def __init__(self, head, base):
        super().__init__(head, base)
        self.comments, self.removed, self.closed = [], [], {}
        self.remove_error = None

    def __call__(self, args, input=None, capture_output=True, env=None, check=False, timeout=None):
        path = args[4]
        ok = lambda body: pr_github.subprocess.CompletedProcess(args, 0, json.dumps(body).encode(), b"")  # noqa: E731
        if args[3] == "DELETE":
            if self.remove_error:
                return pr_github.subprocess.CompletedProcess(args, 1, b"", self.remove_error.encode())
            number, name = re.search(r"issues/(\d+)/labels/(.+)$", path).groups()
            self.removed.append((int(number), unquote(name)))
            self.pull["labels"] = [x for x in self.pull["labels"] if x["name"] != unquote(name)]
            return ok({})
        if args[3] == "POST" and path.endswith("/comments"):
            self.comments.append((int(re.search(r"issues/(\d+)/", path).group(1)),
                                  json.loads(input.decode("utf-8"))["body"]))
            return ok({})
        if "/issues?state=closed&labels=" in path:
            return ok(self.closed.get(unquote(re.search(r"labels=([^&]+)", path).group(1)), []))
        return super().__call__(args, input, capture_output, env, check)


class LabelTests(PullTestCase):

    def setUp(self):
        super().setUp()
        self.fake = LabelGh(self.head, self.main_tip)
        self.gh = pr_github.GitHub("owner/demo", token=TOKEN, run=self.fake)
        self.configure(pr_labels=NAMES)

    def watch(self):
        return pr_watch.watch_once(self.board, "demo", self.gh)

    def label(self, action):
        self.fake.pull["labels"] = [{"name": NAMES[action]}]

    def tasks(self):
        return [t["task_id"] for t in self.board.list()]

    def settling(self):
        """A reviewed head, then a push whose checks are pending: pr-watch waits on it."""
        self.fake.status["statuses"] = PENDING
        first, = self.watch()
        self.answer(first.split()[3], [blocker()])
        self.assertRegex(self.watch()[0], r"^#5 posted: REQUEST_CHANGES")
        self.fake.pull["head"]["sha"] = self.commit_on(self.head, "core/a.cpp", "int a = 1;\n")
        self.assertRegex(self.watch()[0], r"^#5 settling: ")

    def test_a_read_label_reads_the_head_now_and_full_forces_a_full_read(self):
        for action, kind in (("reread", "delta"), ("reread_full", "full")):
            with self.subTest(action):
                self.setUp()
                self.settling()
                self.label(action)
                line, = self.watch()
                self.assertRegex(line, rf"^#5 waiting: read {TASK} is open; label {NAMES[action]}: "
                                       rf"submitted read {TASK} \({kind}\)$")
                head = self.fake.pull["head"]["sha"]
                record = json.loads(pr_review.record_path(self.board, "owner/demo", 5, head)
                                    .read_text(encoding="utf-8"))
                self.assertEqual(record["read"], kind)

    def merged_after(self, items):
        """The head reviewed with items, then an author commit and a merge of a moved main."""
        first, = self.watch()
        self.answer_decided(first.split()[3], items)
        self.watch()
        root = self.tmp / "proj"
        fix = self.commit_on(self.head, "core/a.cpp", "int b = 2;\n")
        _git(root, "checkout", "-q", "-B", "main2", self.main_tip)
        (root / "NOTES.md").write_text("main moved again\n", encoding="utf-8")
        _git(root, "commit", "-qam", "main moves again")
        main2 = _git(root, "rev-parse", "HEAD")
        _git(root, "checkout", "-q", "-B", "fix", fix)
        _git(root, "merge", "-q", "--no-edit", "main2")
        return main2, _git(root, "rev-parse", "HEAD")

    def test_a_reread_after_an_approval_reads_the_delta_with_a_base_merge_as_its_resolution(self):
        approve, ask = [blocker(severity="concern")], [blocker()]
        cases = [("an approved ancestor and a merge from the base", "reread", approve, True,
                  "delta", ["core/a.cpp"]),
                 ("the full label", "reread_full", approve, True, "full", None),
                 ("a head that is not a descendant", "reread", approve, False, "full", None),
                 ("a last review that asks for changes", "reread", ask, True, "full", None),
                 ("a change since the approval past the size line", "reread", approve, True,
                  "full", None, 0)]
        for name, action, items, descends, kind, files, *size in cases:
            with self.subTest(name), mock.patch.object(pr_rules, "FULL_LINES",
                                                       *size or [pr_rules.FULL_LINES]):
                self.setUp()
                main2, merge = self.merged_after(items)
                self.fake.status["statuses"] = PENDING
                root = self.tmp / "proj"
                head = merge if descends else self.commit_on(self.base, "core/a.cpp", "int c = 3;\n")
                self.fake.pull["base"]["sha"], self.fake.pull["head"]["sha"] = main2, head
                self.label(action)
                self.watch()
                record = json.loads(pr_review.record_path(self.board, "owner/demo", 5, head)
                                    .read_text(encoding="utf-8"))
                self.assertEqual(record["read"], kind)
                if files:
                    names = _git(root, "diff", "--name-only", record["delta_from"], head)
                    self.assertEqual(names.split(), files)

    def test_a_label_is_commented_once_taken_off_and_never_acted_on_twice(self):
        self.label("reread")
        first, = self.watch()
        self.assertRegex(first, rf"submitted read {TASK} \(full\)$")
        self.assertEqual(self.fake.removed, [(5, "pr:reread")])
        (number, body), = self.fake.comments
        self.assertEqual((number, body.startswith("pr-watch, label `pr:reread` at "
                                                  f"{self.head[:12]}: submitted read")),
                         (5, True))
        self.watch()
        self.assertEqual((len(self.fake.comments), len(self.tasks())), (1, 1))

    def test_a_label_is_taken_off_as_the_users_own_login_and_its_answer_comment_is_the_review_accounts(self):
        seen, fake = [], self.fake

        def run(args, input=None, **kw):
            seen.append((args[3], args[4], kw["env"]))
            return fake(args, input, **kw)
        self.gh._run = run
        self.label("hold")
        with mock.patch.dict("os.environ", {"GH_TOKEN": TOKEN, pr_github.TOKEN_VAR: TOKEN}):
            self.watch()
        removed = [env for method, path, env in seen if method == "DELETE" and "/labels/" in path]
        commented = [env for method, path, env in seen if method == "POST" and path.endswith("/comments")]
        self.assertEqual((len(removed), len(commented)), (1, 1))
        self.assertEqual([k for k in removed[0] if k in pr_github.USER_DROPS], [])
        self.assertEqual(commented[0]["GH_TOKEN"], TOKEN)

    def test_a_pass_cut_short_after_the_act_finishes_the_answer_without_repeating_it(self):
        self.label("reread")
        self.fake.remove_error = "HTTP 403"
        line, = self.watch()
        self.assertRegex(line, r"label pr:reread error: gh api DELETE label .*403")
        self.fake.remove_error = None
        self.watch()
        self.assertEqual((len(self.fake.comments), len(self.tasks()), self.fake.removed),
                         (1, 1, [(5, "pr:reread")]))
        self.assertEqual(json.loads(pr_labels.marks_path(self.board).read_text("utf-8")),
                         {"demo": {}})

    def test_hold_and_release_set_and_clear_the_hold_and_hold_wins_over_a_release(self):
        self.label("hold")
        line, = self.watch()
        self.assertEqual(line, "#5 held: label pr:hold; label pr:hold: held, so pr-watch "
                               "leaves it alone; label pr:release lifts it")
        self.assertEqual((pr_watch.holds(self.board, "demo"), self.tasks()),
                         ({5: "label pr:hold"}, []))
        self.label("release")
        line, = self.watch()
        self.assertRegex(line, rf"^#5 submitted: read {TASK} .*; label pr:release: released "
                               r"the hold \(label pr:hold\)$")
        self.assertEqual(pr_watch.holds(self.board, "demo"), {})
        self.fake.pull["labels"] = [{"name": NAMES["hold"]}, {"name": NAMES["release"]}]
        self.watch()
        self.assertEqual(pr_watch.holds(self.board, "demo"), {5: "label pr:hold"})

    def test_a_release_label_lifts_only_a_hold_a_label_set(self):
        pr_watch.hold(self.board, "demo", 5, "lane D lands first")
        self.label("release")
        line, = self.watch()
        self.assertEqual(line, "#5 held: lane D lands first; label pr:release: held by hand "
                               "(lane D lands first), a label cannot release it")
        self.assertEqual((pr_watch.holds(self.board, "demo"), self.fake.removed),
                         ({5: "lane D lands first"}, [(5, "pr:release")]))
        self.assertIn("a label cannot release it", self.fake.comments[-1][1])

    def test_a_read_label_the_guards_refuse_is_answered_and_taken_off_with_no_read(self):
        def hold():
            pr_watch.hold(self.board, "demo", 5, "lane D lands first")

        def draft():
            self.fake.pull["draft"] = True

        def unfetched():
            self.fake.pull["head"]["sha"] = "f" * 40

        def reviewed():
            first, = self.watch()
            self.answer(first.split()[3], [blocker(severity="concern")])
            self.watch()

        def pending():
            self.watch()

        cases = [("held", hold, "held (lane D lands first); release it first"),
                 ("a draft", draft, "a draft, which pr-watch skips"),
                 ("a head not in the clone", unfetched, f"{'f' * 12} is not in the clone"),
                 ("a reviewed head", reviewed, "already has a review"),
                 ("a read already queued", pending, "is open; only a failed, withdrawn or "
                                                    "unanswered read is replaced")]
        for name, setup, said in cases:
            with self.subTest(name):
                self.setUp()
                setup()
                before = (len(self.tasks()), len(self.fake.posted))
                self.label("reread")
                self.watch()
                self.assertEqual(self.fake.removed, [(5, "pr:reread")])
                self.assertIn(said, self.fake.comments[-1][1])
                self.assertEqual((len(self.tasks()), len(self.fake.posted)), before)

    def test_a_label_on_a_closed_pull_request_is_taken_off_with_a_comment(self):
        self.fake.closed = {"pr:hold": [{"number": 9, "pull_request": {"url": "u"}},
                                            {"number": 10}]}
        lines = self.watch()
        self.assertIn("#9 label pr:hold: the pull request is closed, so nothing was done",
                      lines)
        self.assertEqual((self.fake.removed, [n for n, _ in self.fake.comments]),
                         ([(9, "pr:hold")], [9]))
        self.assertEqual(pr_watch.holds(self.board, "demo"), {})

    def test_the_label_names_are_checked_when_the_project_loads(self):
        cases = [("an unknown action", {"merge": "x"}), ("an empty name", {"hold": ""}),
                 ("a name twice", {"hold": "a", "release": "a"}),
                 ("a full-read label", {"reread": "safety"}), ("not a mapping", ["hold"])]
        for name, value in cases:
            with self.subTest(name):
                self.configure(pr_labels=value)
                with self.assertRaisesRegex(ProjectError, "pr_labels"):
                    load_project("demo", self.projects)
        self.configure(pr_labels={"hold": "pr:hold"})
        self.assertEqual(load_project("demo", self.projects).pr_labels,
                         (("hold", "pr:hold"),))


if __name__ == "__main__":
    unittest.main()
