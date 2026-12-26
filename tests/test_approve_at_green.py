"""Tests of scripts/approve_at_green.py (ADR-0044, ADR-0063) against a fake gh, a real git project and a rule repository signed with throwaway keys."""

import clean_env  # noqa: F401  # isort: skip
import contextlib
import importlib.util
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

TESTS = Path(__file__).resolve().parent
for p in (TESTS.parent, TESTS):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from tasks import post_text, pr_hand_check, pr_review, pr_watch  # noqa: E402
from tasks.__main__ import main as tasks_main  # noqa: E402
from tasks.pr_review import APPROVE, COMMENT, REQUEST_CHANGES  # noqa: E402
from test_pr_review import PullTestCase, blocker  # noqa: E402
from test_tasks import _git  # noqa: E402

aag = importlib.import_module("scripts.approve_at_green")

BODY = "Hand-checked: the change only moves lines."
ERRORS = "ci-result: FAILED test_tick"
RULE = "rules/demo.md"
RE_CHECK = "re-check the change from"


def keygen(folder: Path, name: str):
    """A throwaway ed25519 key: (private key path, public key text)."""
    key = folder / name
    subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", name, "-f", str(key)],
                   check=True, capture_output=True)
    return key, " ".join((folder / f"{name}.pub").read_text(encoding="utf-8").split()[:2])


def push(clone: Path, steps) -> None:
    """Commits each step to main and pushes it: (the rule's text, or None to
    delete it; the private key that signs the commit, or None)."""
    (clone / "rules").mkdir(exist_ok=True)
    for n, (text, key) in enumerate(steps):
        if text is None:
            _git(clone, "rm", "-q", RULE)
        else:
            (clone / RULE).write_text(text, encoding="utf-8")
            _git(clone, "add", RULE)
        sign = (["-c", "gpg.format=ssh", "-c", f"user.signingkey={key}", "commit", "-S"] if key
                else ["commit"])
        _git(clone, *sign, "-q", "-m", f"rule step {n}")
    _git(clone, "push", "-q", "origin", "HEAD:main")


def rule_repo(folder: Path, steps, pushed_later=()) -> Path:
    """A clone whose origin's main has an unsigned first commit and then the
    steps; another clone pushes the pushed_later steps after them."""
    origin, own = folder / "origin.git", folder / "own"
    folder.mkdir(parents=True, exist_ok=True)
    _git(folder, "init", "-q", "--bare", str(origin))
    _git(folder, "clone", "-q", str(origin), str(own))
    (own / "README.md").write_text("Rules.\n", encoding="utf-8")
    _git(own, "add", "README.md")
    _git(own, "commit", "-q", "-m", "start")
    push(own, steps)
    if pushed_later:
        _git(folder, "clone", "-q", "-b", "main", str(origin), str(folder / "later"))
        push(folder / "later", pushed_later)
    return own


class ApproveAtGreenTests(PullTestCase):
    """The demo project under an approval rule signed by a throwaway pinned key."""

    @classmethod
    def setUpClass(cls):
        keys = tempfile.TemporaryDirectory()
        cls.addClassCleanup(keys.cleanup)
        cls.keys = Path(keys.name)
        (cls.pinned, cls.pinned_pub), (cls.other, _) = (keygen(cls.keys, "pinned"),
                                                        keygen(cls.keys, "other"))
        cls.signed = rule_repo(cls.keys, [("The rule.\n", cls.pinned)])

    def setUp(self):
        super().setUp()
        self.configure(approval_rule=RULE)
        self.patch("RULE_KEY", self.pinned_pub)
        self.patch("RULE_REPO", self.signed)
        self.body = self.tmp / "body.md"
        self.body.write_text(BODY + "\n", encoding="utf-8")
        self.session, self.author = self.tmp / "reviewer.json", self.tmp / "author.json"
        self.sent, self.watches, self.on_watch = [], 0, []
        pr_hand_check.record(self.board, "owner/demo", 5, self.head, BODY, [])

    def patch(self, name, value):
        patch = mock.patch.object(aag, name, value)
        patch.start()
        self.addCleanup(patch.stop)

    def wait(self, repo, number):
        self.watches += 1
        if self.on_watch:
            self.on_watch.pop(0)()

    def send(self, inbox, text):
        self.sent.append((inbox.name, text))
        return ""

    def go(self, *extra):
        with contextlib.redirect_stdout(io.StringIO()):
            return aag.main(["5", "--head", self.head, "--body-file", str(self.body),
                             "--session", str(self.session), "--project", "demo", *extra],
                            board=self.board, gh=self.gh, wait=self.wait,
                            errors=lambda repo, number: ERRORS, send=self.send)

    def called_back(self, said):
        self.assertEqual(self.go(), 1)
        self.assertEqual(self.fake.posted, [])
        [(to, text)] = self.sent
        self.assertEqual(to, "reviewer.json")
        self.assertIn(said, text)

    def status(self, state):
        self.fake.status = {"statuses": [{"context": "ci-result", "state": state}]}

    def move(self, sha, state="success"):
        def moved():
            self.fake.pull["head"]["sha"] = sha
            self.status(state)
        return moved

    def record(self, head):
        path = pr_review.record_path(self.board, "owner/demo", 5, head)
        return json.loads(path.read_text(encoding="utf-8"))

    def test_a_recorded_hand_check_green_and_unmoved_under_the_signed_rule_is_approved(self):
        pr_hand_check.path(self.board, "owner/demo", 5, self.head).unlink()
        env = {"LLMORCH_RECORDS_DIR": str(self.board.dir.parent),
               "LLMORCH_PROJECTS_FILE": str(self.projects)}
        with mock.patch.dict(os.environ, env), contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(tasks_main(["pr-hand-check", "--project", "demo", "--pr", "5",
                                         "--head", self.head, "--body-file", str(self.body)]), 0)
        self.assertEqual(self.go(), 0)
        [posted] = self.fake.posted
        self.assertEqual((posted["commit_id"], posted["event"], posted["body"]),
                         (self.head, APPROVE, BODY))
        record = self.record(self.head)
        self.assertEqual(record["review"]["event"], APPROVE)
        self.assertEqual(record["approved_at_green"],
                         {"checked_head": self.head,
                          "rule_commit": _git(self.signed, "rev-parse", "HEAD"),
                          "checks": "every check at this head passed (1 check)"})
        self.assertEqual((self.sent, self.watches), ([], 1))

    def test_a_rule_absent_or_not_signed_by_the_pinned_key_at_a_fetched_main_calls_back(self):
        signed = [("The rule.\n", self.pinned)]
        cases = {
            "no file": ([], (), "is not on origin/main"),
            "unsigned": ([("The rule.\n", None)], (), "does not verify"),
            "signed by another key": ([("The rule.\n", self.other)], (), "does not verify"),
            "deleted after a signed add": (signed, [(None, self.pinned)], "is not on origin/main"),
            "signed, then edited unsigned": (signed, [("Any pull request.\n", None)],
                                             "does not verify"),
        }
        for n, (name, (steps, later, said)) in enumerate(cases.items()):
            with self.subTest(name):
                self.setUp()
                self.patch("RULE_REPO", rule_repo(self.tmp / f"case{n}", steps, later))
                self.called_back(said)

    def test_no_approval_rule_or_a_verify_that_cannot_run_calls_back(self):
        def unconfigured():
            data = json.loads(self.projects.read_text(encoding="utf-8"))
            del data["projects"]["demo"]["approval_rule"]
            self.projects.write_text(json.dumps(data), encoding="utf-8")

        cases = {
            "no approval_rule": (unconfigured, "names no approval_rule"),
            "no ssh-keygen": (lambda: self.patch("SSH_KEYGEN", "no-such-keygen"),
                              "does not verify"),
        }
        for name, (prepare, said) in cases.items():
            with self.subTest(name):
                self.setUp()
                prepare()
                self.called_back(said)

    def test_no_clean_hand_check_of_the_head_with_the_body_calls_back_before_any_watch(self):
        def record(body=BODY, blockers=()):
            return lambda: pr_hand_check.record(self.board, "owner/demo", 5, self.head, body,
                                                list(blockers))

        def held(*rows):
            def prepare():
                path = pr_hand_check.path(self.board, "owner/demo", 5, self.head)
                check = json.loads(path.read_text(encoding="utf-8"))
                check["held"] = [{"finding": 0, "file": "core/a.cpp", "quote": "q", "claim": "c"}]
                check["findings"] = [{"finding": 0, "verdict": v} for v in rows]
                path.write_text(json.dumps(check), encoding="utf-8")
            return prepare

        cases = {
            "no record": (lambda: pr_hand_check.path(self.board, "owner/demo", 5,
                                                     self.head).unlink(), "no hand check"),
            "a held blocker unchecked": (held(), "not refuted by hand: findings 0"),
            "a held blocker confirmed": (held(pr_hand_check.CONFIRMED), "findings 0"),
            "an open blocker": (record(blockers=["core/a.cpp:2 never resets"]),
                                "core/a.cpp:2 never resets"),
            "another body": (record(body="Hand-checked: something else."), "not the body"),
        }
        for name, (prepare, said) in cases.items():
            with self.subTest(name):
                self.setUp()
                prepare()
                self.called_back(said)
                self.assertEqual(self.watches, 0)

    def test_red_sends_the_ci_errors_to_the_author_else_calls_back(self):
        for extra, inbox, code in (
                (["--author-session", str(self.tmp / "author.json")], "author.json", 0),
                ([], "reviewer.json", 1)):
            with self.subTest(inbox=inbox):
                self.status("failure")
                self.sent = []
                self.assertEqual(self.go(*extra), code)
                self.assertEqual(self.fake.posted, [])
                [(to, text)] = self.sent
                self.assertEqual(to, inbox)
                self.assertIn("ci-result=failure", text)
                self.assertIn(ERRORS, text)

    def test_checks_still_running_get_another_watch(self):
        self.on_watch = [lambda: self.status("pending"), lambda: self.status("success")]
        self.assertEqual(self.go(), 0)
        self.assertEqual(self.watches, 2)
        self.assertEqual([p["commit_id"] for p in self.fake.posted], [self.head])
        self.assertEqual(self.sent, [])

    def test_checks_pending_through_every_watch_call_back(self):
        self.status("pending")
        self.called_back("pending")
        self.assertEqual(self.watches, aag.MAX_WATCHES)

    def test_any_head_move_even_a_clean_merge_of_main_calls_back_for_a_delta_check(self):
        root = self.tmp / "proj"
        merged = _git(root, "commit-tree", _git(root, "merge-tree", "--write-tree", self.head,
                                                self.main_tip),
                      "-p", self.head, "-p", self.main_tip, "-m", "merge main")
        moves = {"a new commit": self.unchecked_out(self.head), "a clean merge of main": merged}
        for name, sha in moves.items():
            with self.subTest(name):
                self.fake.pull["head"]["sha"], self.sent = self.head, []
                self.on_watch = [self.move(sha)]
                self.called_back(f"{RE_CHECK} {self.head[:12]} to {sha[:12]}")

    def test_unknown_states_and_errors_call_back_and_approve_nothing(self):
        def raises():
            raise RuntimeError("gh exploded")

        def moved_at_post(*args):
            self.fake.pull["head"]["sha"] = self.unchecked_out(self.head)
            return ""

        def changes_requested():
            pr_review._save(pr_review.record_path(self.board, "owner/demo", 5, self.head),
                            {"head": self.head, "review": {"event": REQUEST_CHANGES}})

        def nothing():
            return None

        cases = {
            "an error in the watch": (nothing, raises, None, "gh exploded"),
            "a REQUEST_CHANGES at the head": (changes_requested, nothing, None, REQUEST_CHANGES),
            "an empty body": (lambda: self.body.write_text(" \n", encoding="utf-8"), nothing,
                              None, "empty"),
            "a move before the post": (nothing, nothing, moved_at_post, RE_CHECK),
        }
        for name, (prepare, on_watch, attribution, said) in cases.items():
            with self.subTest(name):
                self.setUp()
                prepare()
                self.on_watch = [on_watch]
                patch = (mock.patch.object(aag, "check_attribution", side_effect=attribution)
                         if attribution else contextlib.nullcontext())
                with patch:
                    self.called_back(said)

    def test_a_comment_at_the_head_is_kept_under_the_approval(self):
        path = pr_review.record_path(self.board, "owner/demo", 5, self.head)
        pr_review._save(path, {"repo": "owner/demo", "pr": 5, "head": self.head,
                               "base": self.base, "task_id": "task_x",
                               "review": {"event": COMMENT, "id": 3}})
        self.assertEqual(self.go(), 0)
        record = self.record(self.head)
        self.assertEqual(record["task_id"], "task_x")
        self.assertEqual(record["earlier"], [{"event": COMMENT, "id": 3}])
        self.assertEqual(record["review"]["event"], APPROVE)

    def test_a_body_the_text_check_holds_calls_back_held_and_posts_once_released_while_the_rule_stands(self):
        wordy = "Hand-checked: a robust change that only moves lines."
        self.body.write_text(wordy + "\n", encoding="utf-8")
        pr_hand_check.record(self.board, "owner/demo", 5, self.head, wordy, [])
        self.called_back("held for a person")
        self.assertIn("pr-hold --project demo --pr 5 --release", self.sent[0][1])
        self.assertIn("text check: the APPROVE review", pr_watch.holds(self.board, "demo")[5])
        self.assertFalse(pr_review.record_path(self.board, "owner/demo", 5, self.head).is_file())
        pr_watch.hold(self.board, "demo", 5, None)
        self.configure(approval_rule=None)
        self.assertEqual((self.go(), self.fake.posted), (1, []))
        self.assertIn("names no approval_rule", self.sent[-1][1])
        self.configure(approval_rule=RULE)
        self.assertEqual(self.go(), 0)
        self.assertEqual([(p["event"], p["body"]) for p in self.fake.posted], [(APPROVE, wordy)])
        self.assertIsNone(post_text.entry(self.board.dir.parent, "demo", 5))

    def test_a_request_for_changes_held_over_a_posted_comment_stops_the_approval(self):
        self.fake.pull["labels"] = [{"name": "safety"}]
        first, = pr_watch.watch_once(self.board, "demo", self.gh)
        self.answer(first.split()[3], [blocker(severity="concern")])
        with mock.patch.object(pr_review, "_label_holds", return_value=(COMMENT, "Held for this test.", [], [])):
            self.assertIn("posted: COMMENT", pr_watch.watch_once(self.board, "demo", self.gh)[0])
        text = "A robust blocker."
        held = post_text.TextHeld(f"the REQUEST_CHANGES review at {self.head[:12]}", text,
                                  post_text.prose_tells.check_review(text))
        held.event, held.standing = REQUEST_CHANGES, {"event": REQUEST_CHANGES, "id": 99, "posted_utc": "x",
                                                      "body": post_text.fixed(5)}
        pr_watch._text_held(self.board, pr_review.github_project(self.board, "demo"),
                            {"number": 5, "head": self.head}, held)
        self.assertEqual((self.go(), [p["event"] for p in self.fake.posted]), (1, [COMMENT]))
        self.assertIn("REQUEST_CHANGES review at", self.sent[-1][1])

    def test_a_head_whose_comment_is_held_is_not_approved_until_that_comment_posts(self):
        self.fake.pull["labels"] = [{"name": "safety"}]
        first, = pr_watch.watch_once(self.board, "demo", self.gh)
        self.answer(first.split()[3], [blocker(severity="concern", claim="A robust counter.")])
        held = mock.patch.object(pr_review, "_label_holds", return_value=(COMMENT, "Held for this test.", [], []))
        with held:
            self.assertIn("held: text check: the COMMENT review", pr_watch.watch_once(self.board, "demo", self.gh)[0])
        self.assertEqual((self.go(), self.fake.posted), (1, []))
        self.assertIn(f"the COMMENT review at {self.head[:12]} is held for its text", self.sent[-1][1])
        pr_watch.hold(self.board, "demo", 5, None)
        records = self.board.dir.parent
        with held:
            self.assertIn("posted: COMMENT", pr_watch.watch_once(self.board, "demo", self.gh)[0])
        self.assertEqual(self.go(), 0)
        self.assertEqual((post_text.entry(records, "demo", 5), post_text.holding(records, "demo", 5, self.head)),
                         (None, None))
        self.assertEqual([p["event"] for p in self.fake.posted], [COMMENT, APPROVE])


if __name__ == "__main__":
    unittest.main()
