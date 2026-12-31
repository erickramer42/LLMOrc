"""The secrets taken out of a job's stream before its log is written (ADR-0222)."""

import clean_env  # noqa: F401  # isort: skip
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from agent_tools import state_scan  # noqa: E402
from tasks import dispatch_job, dispatch_run, dispatch_scrub  # noqa: E402
from tasks.dispatch_env import Files  # noqa: E402
from tests.dispatch_fakes import FakeClient, assistant, make_config  # noqa: E402

GITHUB = "ghp_" + "A1b2C3d4E5" * 4
SHORT_GITHUB = "ghs_" + "Z9y8X7w6V5" * 2
SK_KEY = "sk-ant-" + "q" * 40
AWS = "AKIA" + "ABCDEFGH12345678"[:16]
SLACK = "xoxb-" + "1234567890-abcdef"
PASSWORD_URL = "https://deploy:hunter2hunter2@example.com/repo.git"
KEY_BLOCK = "-----BEGIN RSA PRIVATE KEY-----\\nMIIEowIBAAKCAQEA0123456789\\n-----END RSA PRIVATE KEY-----"
OWN_VALUE = "plain-value-with-no-shape-9f3"


class Scrubbing(unittest.TestCase):
    def test_each_credential_shape_is_replaced_and_other_text_is_kept(self):
        cases = {
            "a GitHub token": (GITHUB, GITHUB),
            "a GitHub token under the backup scan's length": (SHORT_GITHUB, SHORT_GITHUB),
            "an sk- key": (SK_KEY, SK_KEY),
            "an AWS key id": (AWS, AWS),
            "a Slack token": (SLACK, SLACK),
            "a password in a URL": (PASSWORD_URL, "hunter2hunter2"),
            "a private key block, body and all": (KEY_BLOCK, "MIIEow"),
        }
        for label, (secret, core) in cases.items():
            with self.subTest(label):
                line = f'{{"type":"user","text":"the value is {secret} and then more"}}\n'.encode()
                got = dispatch_scrub.Scrubber().clean(line)
                self.assertNotIn(core.encode(), got)
                self.assertIn(dispatch_scrub.PLACEHOLDER, got)
                self.assertIsNone(state_scan.content_reason(got))
                self.assertTrue(got.startswith(b'{"type":"user","text":"the value is '))
        plain = b'{"type":"assistant","text":"ghp_ is a prefix, and sk-1 is short"}\n'
        self.assertEqual(dispatch_scrub.Scrubber().clean(plain), plain)

    def test_a_password_url_stops_at_a_json_quote_in_the_scrub_and_in_the_leftover_check(self):
        # trap: the user and password parts crossed `","email":"` and the scrub cut the JSON structure between a URL and an @
        kept = b'{"url":"https://foo.com","email":"bob@x.com"}\n'
        for label, line, scrubbed in (
            ("a URL, then an email in the next field", kept, kept),
            ("a colon in the next field's name", b'{"a":"http://h","b":"c:d@e"}\n', b'{"a":"http://h","b":"c:d@e"}\n'),
            ("a real password URL in a JSON string", b'{"cmd":"git clone ' + PASSWORD_URL.encode() + b'","n":1}\n',
             b'{"cmd":"git clone [scrubbed]example.com/repo.git","n":1}\n'),
        ):
            with self.subTest(label):
                self.assertEqual(dispatch_scrub.Scrubber().clean(line), scrubbed)
                self.assertEqual(json.loads(dispatch_scrub.Scrubber().clean(line)), json.loads(scrubbed))
                self.assertEqual(state_scan.content_reason(line) is None, line == scrubbed)

    def test_a_known_value_is_replaced_as_written_and_as_json_writes_it(self):
        tricky = 'pa"ss\\word-with-quote'
        for value in (OWN_VALUE, tricky, "naïve-secret-value"):
            with self.subTest(value):
                scrubber = dispatch_scrub.for_job({"MY_API_TOKEN": value})
                line = (json.dumps({"text": f"x {value} y"}) + "\n").encode()
                line += (json.dumps({"text": f"x {value} y"}, ensure_ascii=False) + "\n").encode()
                got = scrubber.clean(line)
                self.assertEqual(got.count(dispatch_scrub.PLACEHOLDER), 2)
                self.assertNotIn(json.dumps(value)[1:-1].encode(), got)

    def test_which_variables_name_a_secret_and_which_values_are_too_short(self):
        env = {
            "GH_TOKEN": "t" * 12, "SOME_SECRET": "s" * 12, "DB_PASSWORD": "p" * 12, "OPENAI_API_KEY": "a" * 12, "DEPLOY_KEY": "d" * 12,
            "GITHUB_PAT": "g" * 12, "PATH": "/usr/bin:/bin:/usr/local/bin", "HOME": "/home/someone-long", "KEYBOARD": "k" * 12,
            "SHORT_TOKEN": "abc1234",
        }
        got = {v.decode() for v in dispatch_scrub.known_values(env)}
        self.assertEqual(got, {c * 12 for c in "tspadg"})
        self.assertEqual(dispatch_scrub.known_values({"A_TOKEN": "  " + "z" * 10 + " \n"}), [b"z" * 10])

    def test_a_longer_value_is_taken_before_one_it_contains(self):
        scrubber = dispatch_scrub.for_job({"A_TOKEN": "secret-value-1", "B_TOKEN": "secret-value-1-and-more"})
        self.assertEqual(scrubber.clean(b"x secret-value-1-and-more y"), b"x [scrubbed] y")

    def test_a_leftover_raises_and_names_what_it_was_without_the_secret(self):
        for label, planted, scrubber in (
            ("a token shape", GITHUB, dispatch_scrub.Scrubber()),
            ("a known value", OWN_VALUE, dispatch_scrub.for_job({"MY_API_TOKEN": OWN_VALUE})),
        ):
            with self.subTest(label), mock.patch.object(dispatch_scrub.Scrubber, "_scrub", lambda self, line: line):
                with self.assertRaises(dispatch_scrub.SecretLeft) as caught:
                    scrubber.clean(f'{{"text":"{planted}"}}\n'.encode())
                self.assertNotIn(planted, str(caught.exception))


class StreamLog(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.log = self.root / "log" / "x.log"

    def run_client(self, events, env=None, **kw):
        proc = FakeClient(events)
        files = Files(self.root / "s.json", None, self.root / "d.json")
        with mock.patch.dict("os.environ", env or {}):
            out = dispatch_job.run_client(make_config(self.root), {"model": "m", "effort": "low", "branch": "dispatch/x"},
                                          "dispatch1", self.root, "go", self.log, files, popen=lambda *a, **k: proc,
                                          kill=lambda p: setattr(p, "killed", True), poll_s=0.01, **kw)
        return out, proc

    def planted(self, secret):
        return [assistant("m1", 5, "Bash", {"command": f"echo {secret}"}), assistant("m2", 5)]

    def test_a_planted_value_or_shape_is_absent_from_the_log_and_the_other_lines_stay(self):
        cases = {
            "the client's own secret variable": (OWN_VALUE, {"MY_API_TOKEN": OWN_VALUE}, ()),
            "the review token": (OWN_VALUE, {"LLMORC_GH_TOKEN": OWN_VALUE}, ()),
            "a run_in job's secret": (OWN_VALUE, {}, (OWN_VALUE,)),
            "a token shape no variable holds": (GITHUB, {}, ()),
        }
        for label, (secret, env, given) in cases.items():
            with self.subTest(label):
                out, proc = self.run_client(self.planted(secret), env, secrets=lambda given=given: list(given))
                text = self.log.read_text(encoding="utf-8")
                self.assertNotIn(secret, text)
                self.assertEqual(text.count("\n"), 2)
                self.assertEqual((out.code, out.stop, proc.killed), (0, None, False))

    def test_a_review_token_only_stored_is_a_known_value(self):
        with mock.patch.object(dispatch_job.dispatch_env, "stored_review_token", return_value=OWN_VALUE):
            self.run_client(self.planted(OWN_VALUE))
        text = self.log.read_text(encoding="utf-8")
        self.assertNotIn(OWN_VALUE, text)
        self.assertEqual((text.count("\n"), dispatch_scrub.PLACEHOLDER.decode() in text), (2, True))

    def test_a_secret_the_scrub_missed_fails_the_write_ends_the_client_and_writes_nothing_of_it(self):
        events = [assistant("m0", 5), *self.planted(GITHUB)]
        with mock.patch.object(dispatch_scrub.Scrubber, "_scrub", lambda self, line: line), \
                mock.patch.object(dispatch_job, "keep_tail") as tail, mock.patch.object(FakeClient, "wait", return_value=0) as waited:
            with self.assertRaises(dispatch_scrub.SecretLeft) as caught:
                self.run_client(events)
        tail.assert_called_once_with(self.log)
        waited.assert_called_once()
        change = dispatch_run._unrun(make_config(self.root), caught.exception, None, mock.Mock())
        self.assertEqual((change["state"], change["note"].startswith("the job could not run: a secret was left")), ("blocked", True))
        text = self.log.read_text(encoding="utf-8")
        self.assertNotIn(GITHUB, text)
        self.assertEqual(text.count("\n"), 1)
        self.assertNotIn(GITHUB, str(caught.exception))
        self.assertIn("a secret was left", str(caught.exception))


if __name__ == "__main__":
    unittest.main()
