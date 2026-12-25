"""The owner's precheck skip: when it holds, what it skips and prints, what the pass store keeps, who can set it."""

import clean_env  # noqa: F401  # isort: skip
import io
import json
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from agent_tools import cli_precheck, parity, precheck, precheck_hook, precheck_pass, precheck_skip  # noqa: E402
from plugin.hooks import deny_rules  # noqa: E402

NOW = datetime(2026, 12, 25, 1, 0).astimezone()
LATER = (NOW + timedelta(hours=1)).isoformat()
EARLIER = (NOW - timedelta(minutes=1)).isoformat()
PARITY = {"mode": "warn", "steps": ["coverage"], "paths": ["^core/"]}
LIVE = {"on": True, "until": LATER, "why": "CI is the gate tonight"}


def git(repo, *args):
    return subprocess.run(["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@t", *args],
                          check=True, capture_output=True, text=True).stdout.strip()


class Switch(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.repo = Path(self.dir.name) / "r"
        subprocess.run(["git", "init", "-q", "-b", "main", str(self.repo)], check=True)
        (self.repo / "a").write_text("a", encoding="utf-8")
        git(self.repo, "add", "a")
        git(self.repo, "commit", "-q", "-m", "a")
        git(self.repo, "update-ref", "refs/remotes/origin/main", "HEAD")
        git(self.repo, "checkout", "-q", "-b", "feat")
        (self.repo / "b").write_text("b", encoding="utf-8")
        git(self.repo, "add", "b")
        git(self.repo, "commit", "-q", "-m", "b")
        self.head = git(self.repo, "rev-parse", "HEAD")
        self.common = precheck_skip.common_dir(str(self.repo))
        self.state = precheck_skip.path(self.common)

    def write(self, body):
        if body is None:
            self.state.unlink(missing_ok=True)
        else:
            self.state.write_text(body if isinstance(body, str) else json.dumps(body), encoding="utf-8")

    def push(self, cheap):
        """One pre-push run through the guarded store with the cli's checks: a cheap check and the parity steps."""
        lines = [f"refs/heads/feat {self.head} refs/heads/feat {precheck_hook.ZERO}"]
        built = []

        def check(*args, **kw):
            cheap.append(args[1])
            return [precheck.Result("docs_size check", "pass", [])]

        def parity_steps(*args, **kw):
            built.append(args[2])
            return [precheck.Result("affected-suites", "pass", [])]

        with mock.patch.object(parity, "for_range", parity_steps), \
                mock.patch.object(precheck_skip, "datetime", mock.Mock(now=lambda: NOW, fromisoformat=datetime.fromisoformat)):
            _, extra, _, _ = cli_precheck._checks(None, {"parity": PARITY}, str(self.repo))
            status, out = precheck_pass.guarded(str(self.repo), lines, lambda pushed: precheck_hook.pre_push(
                str(self.repo), pushed, check=check, extra=extra), clock=lambda: NOW.timestamp())
        stored = precheck_pass.where(str(self.repo), lines)
        return status, out, built, stored is not None and precheck_pass.fresh(stored, NOW.timestamp())

    def test_a_live_switch_skips_the_build_and_test_steps_runs_the_cheap_ones_says_so_and_stores_no_pass(self):
        cases = [("on and unexpired", LIVE, True),
                 ("expired", LIVE | {"until": EARLIER}, False),
                 ("off", LIVE | {"on": False}, False),
                 ("on as a string", LIVE | {"on": "true"}, False),
                 ("no expiry", {"on": True, "why": "x"}, False),
                 ("an expiry that does not parse", LIVE | {"until": "02:00"}, False),
                 ("an expiry with no offset", LIVE | {"until": LATER[:16]}, False),
                 ("no why", LIVE | {"why": " "}, False),
                 ("not json", "{on: true", False),
                 ("a list", "[]", False),
                 ("missing", None, False)]
        for name, body, skipped in cases:
            with self.subTest(name):
                self.write(body)
                cheap = []
                status, out, built, stored = self.push(cheap)
                self.assertEqual(status, 0)
                self.assertEqual(len(cheap), 1)
                self.assertEqual(built, [] if skipped else [f"origin/main..{self.head}"])
                self.assertEqual(stored, not skipped, "a skipped run is never stored as a pass")
                said = [line for line in out if line.startswith("owner-skip: ")]
                self.assertEqual(len(said), 1 if skipped else 0, out)
                if skipped:
                    self.assertIn("build and test steps not checked", said[0])
                    self.assertIn("CI is the gate tonight", said[0])
                    self.assertIn(LATER[:16], said[0])

    def test_setting_needs_a_console_a_typed_yes_a_why_and_a_later_time(self):
        cases = [("no console", False, "yes", "02:00", "why", "stdin is not a terminal"),
                 ("not confirmed", True, "y", "02:00", "why", "not confirmed"),
                 ("no why", True, "yes", "02:00", " ", "needs --why"),
                 ("a past time", True, "yes", EARLIER, "why", "is not after now"),
                 ("not a time", True, "yes", "tonight", "why", "HH:MM or an ISO time"),
                 ("a person at a console", True, "yes", "02:00", "why", "")]
        for name, tty, answer, until, why, refused in cases:
            with self.subTest(name):
                self.write(None)
                asked = []
                err, out = io.StringIO(), io.StringIO()
                with redirect_stderr(err), redirect_stdout(out):
                    code = precheck_skip.command(str(self.repo), until, why, False, now=NOW, tty=tty,
                                                 ask=lambda q, seen=asked, said=answer: seen.append(q) or said)
                self.assertEqual(code, 1 if refused else 0)
                self.assertIn(refused, err.getvalue())
                self.assertEqual(asked != [], tty and refused in ("", "not confirmed"))
                got = precheck_skip.read(self.common, NOW)
                self.assertEqual(got is not None, not refused)
                if got:
                    self.assertEqual(got.until, NOW.replace(hour=2, minute=0))

    def test_the_command_refuses_a_null_or_piped_stdin_before_it_asks(self):
        for name, feed in (("null device", {"stdin": subprocess.DEVNULL}), ("a piped yes", {"input": b"yes\n"})):
            with self.subTest(name):
                done = subprocess.run([sys.executable, "-m", "agent_tools", "precheck", "--repo", str(self.repo),
                                       "--owner-skip", "02:00", "--why", "x"], cwd=REPO_ROOT, capture_output=True, **feed)
                self.assertEqual(done.returncode, 1, done.stderr)
                self.assertIn(b"stdin is not a terminal", done.stderr)
                self.assertFalse(self.state.exists())

    def test_clearing_needs_no_console_and_restores_every_step(self):
        self.write(LIVE)
        with redirect_stdout(io.StringIO()):
            self.assertEqual(precheck_skip.command(str(self.repo), None, "", True, now=NOW, tty=False), 0)
            self.assertEqual(precheck_skip.command(str(self.repo), None, "", True, now=NOW, tty=False), 0)
        self.assertFalse(self.state.exists())

    def test_hh_mm_is_its_next_time_and_an_iso_time_without_an_offset_is_local(self):
        for text, want in (("02:00", NOW.replace(hour=2)), ("00:30", NOW.replace(hour=0, minute=30) + timedelta(days=1)),
                           ("2026-12-25T03:15", NOW.replace(hour=3, minute=15))):
            with self.subTest(text):
                self.assertEqual(precheck_skip.until_time(text, NOW), want)


class LaneDeny(unittest.TestCase):
    def test_a_lanes_rule_sets_refuse_setting_the_skip_and_naming_its_file_and_pass_clearing_it(self):
        files = [REPO_ROOT / "plugin" / "hooks" / "deny.example.json", REPO_ROOT / "profiles" / "havne" / "coordination-deny.json"]
        shell = [("python -m agent_tools precheck --owner-skip 02:00 --why x", True),
                 ("PYTHONPATH=X:/o python -m agent_tools precheck --project havne --owner-skip=02:00", True),
                 ("cat .git/precheck-owner-skip.json", True),
                 ("python -m agent_tools precheck --owner-skip-clear", False),
                 ("python -m agent_tools precheck origin/main..HEAD", False)]
        edits = [("E:/h/.git/precheck-owner-skip.json", True), ("E:/h/agent_tools/precheck_skip.py", False)]
        for path in files:
            rules = deny_rules.load_rules(path)
            for command, hit in shell:
                with self.subTest(path.name, command=command):
                    found = [r.id for r in deny_rules.hits(rules, {"tool_name": "Bash", "tool_input": {"command": command}})]
                    self.assertEqual("owner-precheck-skip" in found, hit)
            for target, hit in edits:
                with self.subTest(path.name, target=target):
                    found = [r.id for r in deny_rules.hits(rules, {"tool_name": "Write", "tool_input": {"file_path": target}})]
                    self.assertEqual("owner-precheck-skip-file" in found, hit)


if __name__ == "__main__":
    unittest.main()
