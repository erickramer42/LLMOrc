"""The precheck in a run_in job's clone (ADR-0184): the reduced projects file the runner writes, the run it allows, the brief's line."""

import clean_env  # noqa: F401  # isort: skip
import json
import os
import shlex
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from tasks import dispatch_clone_precheck, dispatch_iso, dispatch_relay  # noqa: E402
from tasks.dispatch_iso import Job, RunIn  # noqa: E402
from tests.dispatch_fakes import make_config  # noqa: E402

PARITY = {"mode": "block", "paths": ["^src/"], "queue": "Q:/queue", "src_env": "SRC", "sync": ["sync"], "wsl": ["wsl"],
          "build": "build", "judge": ["judge"]}
WORKFLOW = "jobs:\n  comments:\n    steps:\n      - run: python scripts/comment_check.py check\n"
PASSING = "import unittest\n\n\nclass T(unittest.TestCase):\n    def test_it(self):\n        self.assertTrue(True)\n"
FAILING = PASSING.replace("assertTrue(True)", "assertTrue(False)")


class Fixture(unittest.TestCase):
    """A host checkout holding agent_tools and a tracked profile, and a projects file full of the host's own values."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.host = self.root / "host"
        env = mock.patch.dict(os.environ, clean_env.GIT_WITHOUT_BACKGROUND_WORK)
        env.start()
        self.addCleanup(env.stop)
        subprocess.run(["git", "init", "-q", "-b", "dev", str(self.host)], check=True)
        for key, value in (("user.name", "Owner"), ("user.email", "owner@example.com")):
            self.git(self.host, "config", key, value)
        self.put(self.host, "agent_tools/precheck.py", "")
        self.put(self.host, "profiles/llmorch/lanes.json", json.dumps({"precheck": {"parity": PARITY}}))
        self.put(self.host, ".github/workflows/ci.yml", WORKFLOW)
        self.put(self.host, "scripts/comment_check.py", "")
        self.commit(self.host, "base")
        self.projects = self.root / "private" / "projects.json"
        entry = {"root": str(self.host), "profile": str(self.host / "profiles" / "llmorch"), "github": "owner/private",
                 "github_host": "git.internal.example", "denylist": "C:/Users/owner/deny.txt",
                 "coordination": {"lane_prefix": "lane", "coordinator": "lane1", "state_dir": "C:/Users/owner/state"}}
        self.put(self.root, "private/projects.json", json.dumps({"projects": {"llmorch": entry}}))
        self.cfg = make_config(self.root, project="llmorch", repo=self.host, trunk="dev", projects_file=self.projects,
                               run_in=RunIn("distro", None, (), str(self.root / "clones"), user="job"))

    def git(self, cwd, *args):
        return subprocess.run(["git", "-C", str(cwd), *args], capture_output=True, text=True, check=True).stdout.strip()

    def put(self, top, rel, text):
        path = top / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")

    def commit(self, top, message):
        self.git(top, "add", "-A")
        self.git(top, "commit", "-q", "-m", message)


class Reduced(Fixture):
    def test_the_file_holds_these_keys_and_nothing_of_the_host(self):
        written = dispatch_clone_precheck.reduced(self.cfg, self.host)
        self.assertEqual(set(written), {"projects"})
        self.assertEqual(set(written["projects"]), {"llmorch"})
        self.assertEqual(written["projects"]["llmorch"],
                         {"root": "../..", "clone_trunk": "dev", "profile": "../../profiles/llmorch"})

    def test_the_brief_names_the_command_or_says_that_none_runs(self):
        note = dispatch_clone_precheck.note(self.cfg, self.host)
        self.assertIn("`LLMORCH_PROJECTS_FILE=.git/llmorc/projects.json python3 -m agent_tools precheck "
                      "origin/dev..HEAD --project llmorch`", note)
        self.assertNotIn("profile's precheck settings are not in the clone", note)
        (self.host / "profiles" / "llmorch" / "lanes.json").unlink()
        self.assertNotIn("profile", dispatch_clone_precheck.reduced(self.cfg, self.host)["projects"]["llmorch"])
        self.assertIn("profile's precheck settings are not in the clone", dispatch_clone_precheck.note(self.cfg, self.host))
        (self.host / "agent_tools" / "precheck.py").unlink()
        self.assertIn("does not run in this clone", dispatch_clone_precheck.note(self.cfg, self.host))
        self.assertIsNone(dispatch_clone_precheck.write(self.cfg, self.host, None, self.fail))


@unittest.skipUnless(shutil.which("sh") and shutil.which("timeout"), "the job-side script needs sh and timeout")
class InTheClone(Fixture):
    def start_job(self):
        """The clone at the host's head, its client started through Isolate, the runner's step run by the job-side script."""
        self.clone = self.root / "clones" / "dispatch-pool.0"
        subprocess.run(["git", "clone", "-q", str(self.host), str(self.clone)], check=True)
        self.git(self.clone, "remote", "remove", "origin")
        self.git(self.clone, "update-ref", "refs/remotes/origin/dev", "HEAD")
        for key, value in (("user.name", "Owner"), ("user.email", "owner@example.com")):
            self.git(self.clone, "config", key, value)

        def run(argv, **kw):
            kw.pop("env")
            step = argv[argv.index("inside"):]
            return subprocess.run(["sh", str(REPO_ROOT / "deploy" / "llmorc-job.sh"), *step], **kw)

        job = Job(["client"], {}, self.clone.as_posix(), "job")
        client = mock.Mock(**{"poll.return_value": 0})
        with mock.patch.object(dispatch_iso, "start", return_value=job), mock.patch.object(dispatch_relay, "Relay"):
            dispatch_iso.Isolate(self.cfg, {}, self.host, lambda argv, **kw: client, None, run).popen(["client"])

    def precheck(self):
        words = shlex.split(dispatch_clone_precheck.command(self.cfg))
        name, value = words[0].split("=", 1)
        env = {**os.environ, name: value, "PYTHONPATH": str(REPO_ROOT), "LLMORCH_RECORDS_DIR": str(self.root / "records")}
        out = subprocess.run([sys.executable, *words[2:]], cwd=self.clone, env=env, capture_output=True, text=True, check=False)
        return out.returncode, out.stdout + out.stderr

    def change(self, files):
        for rel, text in files.items():
            self.put(self.clone, rel, text)
        self.commit(self.clone, "change")

    def test_the_precheck_runs_in_the_clone_with_the_written_file(self):
        self.start_job()
        self.assertEqual(self.git(self.clone, "status", "--porcelain", "--untracked-files=all"), "")
        self.change({"tests/test_good.py": PASSING, "mod.py": "x = 1\n"})
        code, out = self.precheck()
        self.assertEqual(code, 0, out)
        for line in ("comment_check check: pass", "compile: pass", "changed-tests: pass", "clone: not run here",
                     "the parity suites"):
            self.assertIn(line, out)

    def test_a_broken_file_or_test_fails_and_a_test_this_python_cannot_load_is_named(self):
        self.start_job()
        self.change({"tests/test_absent.py": "import not_installed_here\n"})
        code, out = self.precheck()
        self.assertEqual(code, 0, out)
        self.assertIn("changed-tests: warn", out)
        self.assertIn("tests/test_absent.py: not run, this clone's python3 has no module not_installed_here", out)
        self.change({"tests/test_bad.py": FAILING, "mod.py": "def (:\n"})
        (self.clone / "mod.py").unlink()
        code, out = self.precheck()
        self.assertEqual(code, 1, out)
        for line in ("compile: fail", "mod.py:1:", "changed-tests: fail", "tests/test_bad.py: exit 1"):
            self.assertIn(line, out)


if __name__ == "__main__":
    unittest.main()
