"""dispatch_secrets: each token shape against a passing neighbor, a known value, an allowed shape, the added-lines parser and the text scan."""

import clean_env  # noqa: F401  # isort: skip
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from agent_tools import state_scan  # noqa: E402
from tasks import dispatch_paths, dispatch_secrets  # noqa: E402

# trap: each token is built from parts so no scanner reads this file as holding one
A30 = "a" * 30
SHAPES = (
    ("a GitHub token", "ghp_" + A30, "ghp_" + "a" * 10),
    ("a GitHub token", "github_pat_" + "A" * 40, "github_pat_" + "A" * 10),
    ("an API key (sk-)", "sk-" + "b" * 32, "sk-" + "b" * 8),
    ("an AWS access key id", "AKIA" + "A" * 16, "AKIA" + "A" * 8),
    ("a Slack token", "xoxb-" + "1" * 12, "xoxb-" + "1" * 3),
    ("a Google API key", "AIza" + "c" * 35, "AIza" + "c" * 10),
    ("a private key block", "-----BEGIN RSA PRIVATE" + " KEY-----", "-----BEGIN PUBLIC" + " KEY-----"),
    ("a password in a URL", "https://user:" + "pw@host.example", "https://host.example/a@b"),
    ("a GitHub token", "ghs_" + "d" * 20, "ghs_" + "d" * 5),
)


class Result(SimpleNamespace):
    pass


def diff(text, code=0, err=""):
    return lambda *args: Result(returncode=code, stdout=text, stderr=err)


class Shapes(unittest.TestCase):
    def test_each_token_shape_is_found_and_its_short_neighbor_passes(self):
        for label, token, neighbor in SHAPES:
            with self.subTest(label=label, token=token[:6]):
                got = dispatch_secrets.scan([("a.py", 7, f"x = '{token}'")])
                self.assertEqual([(f.path, f.line, f.shape) for f in got], [("a.py", 7, label)])
                self.assertEqual(dispatch_secrets.scan([("a.py", 7, f"x = '{neighbor}'")]), [])

    def test_every_shape_of_state_scan_is_covered_by_the_table(self):
        self.assertEqual({label for label, _ in state_scan.TOKENS} - {label for label, _, _ in SHAPES}, set())

    def test_a_finding_names_the_place_and_the_shape_and_never_the_value(self):
        token = "sk-" + "b" * 32
        said = dispatch_secrets.scan([("a.py", 3, token)])[0].said()
        self.assertEqual(said, "a.py:3: an API key (sk-)")
        self.assertNotIn(token, said)

    def test_a_known_value_is_found_by_its_bytes_and_no_allowance_passes_it(self):
        known = [b"hunter2hunter2"]
        line = ("src/a.py", 4, "pw = hunter2hunter2")
        self.assertEqual([f.shape for f in dispatch_secrets.scan([line], known)], [dispatch_secrets.KNOWN])
        self.assertEqual([f.shape for f in dispatch_secrets.scan([line], known, allow=[("**", dispatch_secrets.KNOWN), ("src/*.py", "x")])],
                         [dispatch_secrets.KNOWN])
        self.assertEqual(dispatch_secrets.scan([("src/a.py", 4, "pw = hunter3")], known), [])

    def test_an_allowed_shape_passes_only_for_its_path_and_its_shape(self):
        slack = "xoxb-" + "1" * 12
        allow = [("tests/fixtures/*.txt", "a Slack token")]
        self.assertEqual(dispatch_secrets.scan([("tests/fixtures/a.txt", 1, slack)], allow=allow), [])
        self.assertEqual(dispatch_secrets.scan([("tests/fixtures/a.txt", 1, slack.upper())], allow=allow), [])
        self.assertEqual(len(dispatch_secrets.scan([("src/a.txt", 1, slack)], allow=allow)), 1)
        self.assertEqual(len(dispatch_secrets.scan([("tests/fixtures/a.txt", 1, "ghp_" + A30)], allow=allow)), 1)


class Added(unittest.TestCase):
    def test_added_lines_carry_path_and_line_number_from_the_hunk_header(self):
        text = "\n".join([
            "diff --git a/a.py b/a.py", "index 1..2 100644", "--- a/a.py", "+++ b/a.py",
            "@@ -3,0 +4,2 @@ def f():", "+one", "+two",
            "@@ -9 +11 @@", "-old", "+new",
            "diff --git a/new dir/b c.txt b/new dir/b c.txt", "new file mode 100644", "--- /dev/null", "+++ b/new dir/b c.txt\t",
            "@@ -0,0 +1 @@", "+++ looks like a header", ""])
        got = dispatch_secrets.added_lines(diff(text), "base", "tip")
        self.assertEqual(got, [("a.py", 4, "one"), ("a.py", 5, "two"), ("a.py", 11, "new"),
                               ("new dir/b c.txt", 1, "++ looks like a header")])

    def test_a_deleted_file_and_a_binary_file_add_no_lines(self):
        text = "\n".join(["diff --git a/a b/a", "deleted file mode 100644", "--- a/a", "+++ /dev/null", "@@ -1 +0,0 @@", "-x",
                          "diff --git a/b.bin b/b.bin", "Binary files differ", ""])
        self.assertEqual(dispatch_secrets.added_lines(diff(text), "base", "tip"), [])

    def test_a_failed_diff_is_an_error_not_an_empty_scan(self):
        with self.assertRaises(dispatch_paths.PathsError):
            dispatch_secrets.added_lines(diff("", 128, "bad object"), "base", "tip")


class Text(unittest.TestCase):
    def test_a_title_or_body_is_scanned_by_line_and_no_allowance_covers_it(self):
        token = "ghp_" + A30
        got = dispatch_secrets.scan_text("the body", f"fine\nhere is {token}\n")
        self.assertEqual([f.said() for f in got], ["the body:2: a GitHub token"])
        self.assertEqual(dispatch_secrets.scan_text("the title", "feat: add a thing"), [])
        self.assertEqual(dispatch_secrets.scan_text("the title", ""), [])
        self.assertEqual(len(dispatch_secrets.scan_text("the title", token)), 1)


if __name__ == "__main__":
    unittest.main()
