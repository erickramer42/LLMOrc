"""report-bug --export: a redacted defect report file an outside user reads and files; no key, login, coordinator or network."""

import clean_env  # noqa: F401  # isort: skip
import os
import re
import socket
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from agent_tools import report_export  # noqa: E402
from agent_tools.report_export import RULES, Machine, export, machine, redact  # noqa: E402
from tests.test_agent_lanes import call  # noqa: E402

BOX = Machine(homes=(r"D:\Profiles\zed",), users=("zed", "al"), hosts=("ZEDBOX",),
              projects=(("havne", r"E:\work\havne-src"), ("ledger", "/srv/ledger")),
              remotes=("https://git.example.org/zed/tools",), fold=True)
GOOD = {"title": "ui-run drops the port", "command": "agent_tools ui-run --port 80", "expected": "the app starts on port 80",
        "actual": "exit 2, no port in the output"}
TOKEN = "ghp_" + "a1b2c3" * 6
WIN, POSIX, IP = "\\".join, "/".join, ".".join
SHAPES = [
    ("Windows home", WIN(("C:", "Users", "ann", "app", "run.log")), WIN(("<home>", "app", "run.log")), "home-shape"),
    ("Windows home, JSON-escaped", "\\\\".join(("C:", "Users", "ann", "app")), "<home>\\\\app", "home-shape"),
    ("Windows home, forward slashes", POSIX(("c:", "users", "Ann", "app")), "<home>/app", "home-shape"),
    ("Linux home", POSIX(("", "home", "ann", "app", "run.log")), "<home>/app/run.log", "home-shape"),
    ("macOS home", POSIX(("", "Users", "ann", "Library", "x")), "<home>/Library/x", "home-shape"),
    ("WSL home", POSIX(("", "mnt", "c", "Users", "ann", "app")), "<home>/app", "home-shape"),
    ("Git Bash home", POSIX(("", "c", "Users", "ann", "app")), "<home>/app", "home-shape"),
    ("%USERPROFILE% outside Users", r"D:\Profiles\zed\tools", r"<home>\tools", "home"),
    ("%USERPROFILE% under WSL", "/mnt/d/Profiles/zed/tools", "<home>/tools", "home"),
    ("%USERPROFILE% in Git Bash", "/d/Profiles/zed", "<home>", "home"),
    ("home in another case on Windows or macOS", r"d:\PROFILES\ZED\tools", r"<home>\tools", "fold"),
    ("UNC path", r"\\fileserver\team\logs\a.txt", r"\\<host>\<share>\logs\a.txt", "unc"),
    ("UNC path, forward slashes", "//fileserver/team/logs", "//<host>/<share>/logs", "unc"),
    ("project root", r"E:\work\havne-src\tasks\x.py", r"<project-1>\tasks\x.py", "project-root"),
    ("project root, POSIX", "/srv/ledger/state.json", "<project-2>/state.json", "project-root"),
    ("project name", "the havne board", "the <project-1> board", "project-name"),
    ("git remote", "push to https://git.example.org/zed/tools.git failed", "push to <remote> failed", "remote"),
    ("scp remote", "git@github.com:ann/app.git", "<remote>", "remote-shape"),
    ("scp remote at a private address", f"t800@{IP(('192', '168', '7', '12'))}:git/llmorc.git", "<remote>", "remote-shape"),
    ("ssh remote", "ssh://git@host.lan/x.git", "<remote>", "remote-shape"),
    ("email", "mail ann.lee+bugs@example.com today", "mail <email> today", "email"),
    ("private IPv4 10/8", f"at {IP(('10', '0', '0', '5'))}:8080", "at <private-ip>:8080", "private-ip"),
    ("private IPv4 172.16/12", f"at {IP(('172', '20', '1', '1'))}", "at <private-ip>", "private-ip"),
    ("private IPv4 192.168/16", f"at {IP(('192', '168', '1', '9'))}", "at <private-ip>", "private-ip"),
    ("shared IPv4 100.64/10", f"tailnet {IP(('100', '101', '2', '3'))}", "tailnet <private-ip>", "private-ip"),
    ("private IPv6", "at fd12:3456::1 now", "at <private-ip> now", "private-ip"),
    ("host name", "ran on ZEDBOX overnight", "ran on <host> overnight", "host"),
    ("user name", "as zed, exit 2", "as <user>, exit 2", "user"),
    ("a URL path named users", "https://api.github.com/" + POSIX(("users", "octocat")),
     "https://api.github.com/" + POSIX(("users", "octocat")), None),
    ("a public address and loopback", f"{IP(('8',) * 4)} and {IP(('127', '0', '0', '1'))}",
     f"{IP(('8',) * 4)} and {IP(('127', '0', '0', '1'))}", None),
    ("a user name of two letters", "total al", "total al", None),
]


def args(fields: dict, path: str = "", **more) -> SimpleNamespace:
    return SimpleNamespace(export=path, **{report_export.DEST.get(k, k): fields.get(k) for k in report_export.LIMITS}, **more)


def argv(fields: dict, *more: str) -> list:
    return ["report-bug", *[x for key, value in fields.items() for x in (f"--{key}", value)], *more]


class Redaction(unittest.TestCase):
    def test_each_os_path_shape_and_placeholder_and_each_fails_without_its_rule(self):
        for name, text, want, rule in SHAPES:
            with self.subTest(name):
                self.assertEqual(redact(text, BOX), want)
                if rule:
                    self.assertIn(rule, RULES)
                    self.assertNotEqual(redact(text, BOX, frozenset({rule})), want, f"{name} passes without {rule}")

    def test_the_machine_values_come_from_the_environment_and_the_projects_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            projects = Path(tmp) / "projects.json"
            projects.write_text('{"projects": {"havne": {"root": "havne-src", "github": "o/havne"}, "x": {}, '
                                '"ent": {"github": "o/ent", "github_host": "Git.Corp.Example"}, '
                                '"bad": {"github": "o/bad", "github_host": "https://x"}}}', encoding="utf-8")
            env = {"USERPROFILE": r"D:\Profiles\zed", "USERNAME": "zed", "COMPUTERNAME": "ZEDBOX.corp.lan",
                   "LLMORCH_PROJECTS_FILE": str(projects)}
            with mock.patch.dict(os.environ, env):
                got = machine(Path(tmp))
            self.assertIn(r"D:\Profiles\zed", got.homes)
            self.assertIn("zed", got.users)
            self.assertTrue({"ZEDBOX.corp.lan", "ZEDBOX"} <= set(got.hosts))
            self.assertEqual(got.projects, (("havne", str((Path(tmp) / "havne-src").resolve())), ("x", ""), ("ent", ""), ("bad", "")))
            self.assertTrue({"https://github.com/o/havne", "https://git.corp.example/o/ent", "https://github.com/o/bad"}
                            <= set(got.remotes))
            with mock.patch.dict(os.environ, {"LLMORCH_PROJECTS_FILE": str(Path(tmp) / "absent.json")}):
                self.assertEqual(machine(Path(tmp)).projects, ())

    def test_the_key_is_the_same_on_two_machines_for_one_defect(self):
        keys = set()
        with tempfile.TemporaryDirectory() as tmp:
            for n, home in enumerate((WIN(("C:", "Users", "ann")), POSIX(("", "home", "bob")))):
                fields = {**GOOD, "command": f"agent_tools ui-run --root {home}/app"}
                with mock.patch.object(report_export, "environment", lambda m, sha: {}):
                    _, text, key = export(args(fields, str(Path(tmp) / f"{n}.md")), BOX)
                self.assertNotIn(home, text)
                keys.add(key)
        self.assertEqual(len(keys), 1)


class Export(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        (self.dir / "pyproject.toml").write_text('[project]\nname = "t"\n\n[project.urls]\nIssues = "https://tracker.example/new"\n',
                                                 encoding="utf-8")
        for patch in (mock.patch.object(report_export, "PYPROJECT", self.dir / "pyproject.toml"),
                      mock.patch.dict(os.environ, {"LLMORCH_PROJECTS_FILE": str(self.dir / "absent.json")})):
            patch.start()
            self.addCleanup(patch.stop)

    def test_each_refusal_names_the_field_and_writes_nothing(self):
        cases = [
            ("a GitHub token", {**GOOD, "actual": f"it printed {TOKEN}"}, "--actual holds what looks like a GitHub token: revoke it"),
            ("a password in a URL", {**GOOD, "command": "git clone https://ann:hunter22x@host.lan/r"}, "--command holds what looks like a password in a URL"),
            ("a private key block", {**GOOD, "expected": "-----BEGIN RSA PRIVATE KEY-----"}, "--expected holds what looks like a private key"),
            ("a diff header", {**GOOD, "actual": "diff --git a/x.py b/x.py"}, "--actual holds a diff line"),
            ("a diff hunk", {**GOOD, "expected": "@@ -1,2 +1,3 @@ def f():"}, "--expected holds a diff line"),
            ("a control character", {**GOOD, "actual": "one\ntwo"}, "--actual holds a control character"),
        ]
        for name, fields, want in cases:
            with self.subTest(name):
                path = self.dir / f"{name}.md"
                status, out, err = call(*argv(fields, "--export", str(path)))
                self.assertEqual(status, 1, out)
                self.assertIn(want, err)
                self.assertFalse(path.exists())
                for secret in (TOKEN, "hunter22x"):
                    self.assertNotIn(secret, out + err)
        (self.dir / "taken.md").write_text("mine", encoding="utf-8")
        status, _, err = call(*argv(GOOD, "--export", str(self.dir / "taken.md")))
        self.assertEqual((status, (self.dir / "taken.md").read_text(encoding="utf-8")), (1, "mine"))
        self.assertIn("is already there: name another --export PATH", err)

    def test_no_socket_opens_and_no_diff_or_transcript_text_gets_in(self):
        repo = self.dir / "repo"
        repo.mkdir()
        git = ["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@example.invalid"]
        subprocess.run([*git, "init", "-q"], check=True)
        (repo / "a.py").write_text("x = 1\n", encoding="utf-8")
        subprocess.run([*git, "add", "a.py"], check=True)
        subprocess.run([*git, "commit", "-qm", "a"], check=True)
        (repo / "a.py").write_text("x = 'DIFF-MARKER'\n", encoding="utf-8")
        transcript = self.dir / "records" / "transcript.jsonl"
        transcript.parent.mkdir()
        transcript.write_text('{"role": "assistant", "content": "TRANSCRIPT-MARKER"}\n', encoding="utf-8")

        def refuse(*_a, **_k):
            raise AssertionError("the export opened a socket")
        cwd = os.getcwd()
        os.chdir(repo)
        self.addCleanup(os.chdir, cwd)
        with mock.patch.object(socket, "socket", refuse), mock.patch.object(socket, "create_connection", refuse), \
                mock.patch.object(socket, "getaddrinfo", refuse), \
                mock.patch.dict(os.environ, {"LLMORCH_RECORDS_DIR": str(transcript.parent)}):
            status, out, err = call(*argv(GOOD, "--record", str(transcript), "--export"))
        self.assertEqual(status, 0, err)
        [written] = repo.glob("bug-report-*.md")
        text = written.read_bytes().decode("utf-8")
        self.assertNotIn("\r", text)
        for marker in ("DIFF-MARKER", "TRANSCRIPT-MARKER"):
            self.assertNotIn(marker, out + text)
        self.assertTrue(out.startswith(text), "the whole file is printed")
        key = re.search(r"^key: ([0-9a-f]{12})$", text, re.M).group(1)
        self.assertEqual(written.name, f"bug-report-{key}.md")
        self.assertIn("file it at https://tracker.example/new", out)

    def test_the_tracker_comes_from_configuration(self):
        for name, toml, want in (("a fork's own tracker", '[project.urls]\nIssues = "https://fork.example/issues"\n',
                                  "file it at https://fork.example/issues"),
                                 ("none", '[project]\nname = "t"\n', "no tracker is configured ([project.urls] Issues")):
            with self.subTest(name):
                (self.dir / "pyproject.toml").write_text(toml, encoding="utf-8")
                path = self.dir / f"{name}.md"
                status, out, err = call(*argv(GOOD, "--export", str(path)))
                self.assertEqual(status, 0, err)
                self.assertIn(want, out)

    def test_the_issue_form_has_the_export_fields_and_no_email_or_discussions_route(self):
        form = (REPO_ROOT / ".github" / "ISSUE_TEMPLATE" / "bug.yml").read_text(encoding="utf-8")
        _, text, _ = export(args({**GOOD, "record": "r.log"}, str(self.dir / "f.md")), Machine())
        lines = set(re.findall(r"^(\w+): ", text.split("```text\n", 1)[1], re.M))
        self.assertEqual(lines - {"title"}, set(re.findall(r"^    id: (\w+)$", form, re.M)) - {"export", "private"})
        self.assertIn("- label: I read this text and it holds no private data.\n          required: true", form)
        config = (REPO_ROOT / ".github" / "ISSUE_TEMPLATE" / "config.yml").read_text(encoding="utf-8")
        self.assertIn("blank_issues_enabled: false", config)
        self.assertIn("/security/advisories/new", config)
        for route in ("mailto:", "@", "discussions"):
            self.assertNotIn(route, config.lower())


if __name__ == "__main__":
    unittest.main()
