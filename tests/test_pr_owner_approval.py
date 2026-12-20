"""Tests of signed owner approval (ADR-0108): one verified approval per head is recorded, and a wrong key, namespace, repo, pull request or commit, a stale head, a tampered line or a replay is not."""

import clean_env  # noqa: F401  # isort: skip
import importlib.util
import io
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

TESTS = Path(__file__).resolve().parent
for p in (TESTS.parent, TESTS):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from tasks import pr_owner_approval as poa  # noqa: E402
from tasks import pr_watch  # noqa: E402
from tasks.board import TaskError  # noqa: E402
from tasks.projects import load_project  # noqa: E402
from test_pr_review import PullTestCase  # noqa: E402

_spec = importlib.util.spec_from_file_location(
    "sign_approval", TESTS.parent / "scripts" / "sign_approval.py")
sign_approval = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(sign_approval)

OWNER = "the-owner"
REPO = "owner/demo"
OTHER_HEAD = "b" * 40


def keypair(folder: Path, name: str) -> tuple:
    where = folder / name
    subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(where)], check=True)
    return str(where), " ".join(where.with_suffix(".pub").read_text(encoding="utf-8").split()[:2])


def comment(n: int, body: str, who: str = OWNER) -> dict:
    return {"id": n, "user": {"login": who}, "created_at": f"2099-01-0{n}T00:00:00Z", "body": body}


class ApprovalCase(PullTestCase):

    @classmethod
    def setUpClass(cls):
        cls.keys = tempfile.TemporaryDirectory()
        folder = Path(cls.keys.name)
        cls.owner_key, cls.owner_pub = keypair(folder, "owner")
        cls.other_key, _ = keypair(folder, "other")

    @classmethod
    def tearDownClass(cls):
        cls.keys.cleanup()

    def setUp(self):
        super().setUp()
        self.configure(owner=OWNER)
        self.fake.pull["user"] = {"login": "dev-a"}
        self.proj = load_project("demo", self.projects)
        self.pull = {"number": 5, "head": self.head, "author": "dev-a"}

    def say(self, *comments):
        self.fake.threads["issues/5/comments"] += list(comments)

    def body(self, key=None, repo=REPO, number=5, head=None):
        return poa.sign(repo, number, head or self.head, key or self.owner_key)

    def step(self, pull=None):
        return poa.step(self.board, self.proj, self.gh, pull or self.pull, key=self.owner_pub)

    def recorded(self, head=None):
        return poa.read(self.board, REPO, 5, head or self.head)


class AcceptTests(ApprovalCase):

    def test_a_signed_comment_for_the_head_is_recorded_once(self):
        self.say(comment(1, self.body()))
        self.assertRegex(self.step(), rf"owner approval recorded at {self.head[:12]} from comment c1")
        first = self.recorded()
        self.assertEqual((first["comment"], first["author"], first["head"]), ("c1", OWNER, self.head))
        self.assertEqual(self.step(), "")

    def test_a_replayed_comment_adds_no_second_approval(self):
        self.say(comment(1, self.body()))
        self.step()
        self.say(comment(2, self.body()))
        self.assertEqual(self.step(), "")
        self.assertEqual(self.recorded()["comment"], "c1")

    def test_a_body_with_windows_line_ends_verifies(self):
        self.say(comment(1, self.body().replace("\n", "\r\n")))
        self.assertIn("recorded", self.step())

    def test_the_pass_line_carries_the_record(self):
        self.say(comment(1, "Looks fine.\n\n" + self.body()))
        with mock.patch.object(poa, "PINNED_KEY", self.owner_pub):
            lines = pr_watch.watch_once(self.board, "demo", self.gh)
        self.assertTrue(any("owner approval recorded" in line for line in lines), lines)
        self.assertIsNotNone(self.recorded())

    def test_the_pinned_key_is_the_one_adr_0063_names(self):
        fingerprint = subprocess.run(["ssh-keygen", "-lf", "-"], input=poa.PINNED_KEY.encode(),
                                     capture_output=True, check=True).stdout.decode()
        self.assertIn("SHA256:bLvFS0ZpRExVQUM5ODmuEIvSS3Gp/yaInQsp3ghn7+I", fingerprint)


class RefusalTests(ApprovalCase):

    def other_namespace(self, line):
        out = subprocess.run(["ssh-keygen", "-Y", "sign", "-n", "git", "-f", self.owner_key],
                             input=line.encode(), capture_output=True, check=True).stdout
        return f"{line}\n\n{out.decode().strip()}\n"

    def test_each_wrong_signature_or_target_is_refused_and_records_nothing(self):
        line = poa.message(REPO, 5, self.head)
        good = self.body()
        cases = {
            "wrong key": (self.body(key=self.other_key), "signature does not verify"),
            "wrong namespace": (self.other_namespace(line), "signature does not verify"),
            "tampered line": (good.replace(self.head, OTHER_HEAD), "signature does not verify"),
            "wrong repo": (self.body(repo="owner/other"), "signed for owner/other, not owner/demo"),
            "wrong pull request": (self.body(number=6), "signed for #6, not #5"),
            "another commit": (self.body(head=OTHER_HEAD), f"signed for {OTHER_HEAD[:12]}, not the head"),
        }
        for name, (text, why) in cases.items():
            with self.subTest(name):
                self.say(comment(len(self.fake.threads["issues/5/comments"]) + 1, text))
                self.assertIn(why, self.step())
                self.assertIsNone(self.recorded())

    def test_an_approval_of_an_earlier_head_does_not_carry_to_a_moved_head(self):
        self.say(comment(1, self.body()))
        self.step()
        moved = {**self.pull, "head": OTHER_HEAD}
        self.assertIn(f"signed for {self.head[:12]}, not the head {OTHER_HEAD[:12]}", self.step(moved))
        self.assertIsNone(self.recorded(OTHER_HEAD))

    def test_a_signature_that_cannot_be_checked_refuses(self):
        self.say(comment(1, self.body()))
        out = poa.step(self.board, self.proj, self.gh, self.pull, key=self.owner_pub,
                       keygen="no-such-ssh-keygen")
        self.assertIn("does not verify", out)
        self.assertIsNone(self.recorded())

    def test_an_unsigned_comment_and_a_stranger_approve_nothing(self):
        self.say(comment(1, poa.message(REPO, 5, self.head)),
                 comment(2, self.body(), who="stranger"))
        self.assertEqual(self.step(), "")
        self.assertIsNone(self.recorded())

    def test_a_valid_comment_after_a_refused_one_still_records(self):
        self.say(comment(1, self.body(key=self.other_key)), comment(2, self.body()))
        self.assertIn("recorded", self.step())

    def test_an_unreadable_thread_does_not_hide_the_pass_line(self):
        def refuse(*_a, **_k):
            raise TaskError("gh is down")
        self.gh.comments = refuse
        line = pr_watch._signed(self.board, self.proj, self.gh, self.pull)
        self.assertEqual(line, "; owner approval not read: gh is down")


class SignTests(ApprovalCase):

    def test_the_body_names_the_line_then_the_signature(self):
        lines = self.body().splitlines()
        self.assertEqual(lines[0], f"approve {REPO}#5 {self.head}")
        self.assertEqual(lines[2], "-----BEGIN SSH SIGNATURE-----")

    def test_a_short_head_or_missing_key_is_an_error(self):
        with self.assertRaisesRegex(TaskError, "full 40-character"):
            poa.sign(REPO, 5, self.head[:12], self.owner_key)
        with self.assertRaisesRegex(TaskError, "did not sign"):
            poa.sign(REPO, 5, self.head, str(Path(self.keys.name) / "absent"))

    def test_the_command_prints_the_comment_body(self):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = sign_approval.main(["--repo", REPO, "--pr", "5", "--head", self.head,
                                       "--key", self.owner_key])
        self.assertEqual((code, err.getvalue()), (0, ""))
        self.say(comment(1, out.getvalue()))
        self.assertIn("recorded", self.step())

    def test_the_command_fails_with_a_line_on_a_bad_head(self):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = sign_approval.main(["--repo", REPO, "--pr", "5", "--head", "abc", "--key", self.owner_key])
        self.assertEqual((code, out.getvalue()), (1, ""))
        self.assertIn("error: the head takes a full", err.getvalue())


if __name__ == "__main__":
    unittest.main()
