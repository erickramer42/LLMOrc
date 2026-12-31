"""Tests that a dispatcher job never changes the live projects file: profile-init and plugin install (which calls it) refuse it, naming the way to try one, and write a file in the job's scratch folder."""

import clean_env  # noqa: F401  # isort: skip
import contextlib
import io
import json
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

TESTS = Path(__file__).resolve().parent
for p in (TESTS.parent, TESTS):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from plugin import __main__ as plugin_main  # noqa: E402
from plugin import install  # noqa: E402
from tasks import job_guard, profile_init  # noqa: E402
from tasks.__main__ import main as tasks_main  # noqa: E402
from test_plugin_install import TOY, _git_repo  # noqa: E402

REFUSED = "is a person's, never a dispatcher job's"
LISTED = json.dumps({"projects": {"listed": {"root": "."}}})


class ProjectsWriteTests(unittest.TestCase):

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.profiles = self.tmp / "profiles"
        self.profiles.mkdir()
        self.live = self.tmp / "main" / "projects.json"
        self.live.parent.mkdir()
        self.scratch = self.tmp / ".scratch" / "job"
        self.scratch.mkdir(parents=True)
        self.repo = _git_repo(self.tmp / "repo")

    def run_writer(self, writer: str, file: Path, job: bool):
        """(exit code, what it printed) of one writer whose environment names the projects file, under a job or not."""
        argv = {"profile-init": ["profile-init", str(TOY), "--name", "probe"]}.get(writer)
        env = {"LLMORCH_PROJECTS_FILE": str(file), **({job_guard.ENV: str(self.tmp / "deny.json")} if job else {})}
        with mock.patch.dict(os.environ, env), mock.patch.object(profile_init, "PROFILES_DIR", self.profiles), \
                mock.patch.object(job_guard, "scratch_folder", return_value=self.scratch), \
                contextlib.redirect_stdout(io.StringIO()) as out, contextlib.redirect_stderr(io.StringIO()) as err:
            code = tasks_main(argv) if argv else plugin_main.main(["install", str(self.repo), "--name", "probe"])
        return code, out.getvalue() + err.getvalue()

    def test_each_writer_refuses_the_inherited_file_and_writes_a_scratch_file_in_a_job_only(self):
        cases = (("outside a job, the live file", False, self.live, True),
                 ("in a job, the inherited file", True, self.live, False),
                 ("in a job, a scratch file", True, self.scratch / "projects.json", True))
        for writer in ("profile-init", "plugin install"):
            for where, job, file, wrote in cases:
                with self.subTest(writer=writer, case=where):
                    file.write_text(LISTED, encoding="utf-8")
                    shutil.rmtree(self.profiles / "probe", ignore_errors=True)
                    code, said = self.run_writer(writer, file, job)
                    self.assertEqual(code, 0 if wrote else 1, said)
                    self.assertEqual("probe" in json.loads(file.read_text(encoding="utf-8"))["projects"], wrote)
                    self.assertEqual((self.profiles / "probe").exists(), wrote)
                    if not wrote:
                        self.assertEqual(file.read_text(encoding="utf-8"), LISTED)
                        for part in (REFUSED, "LLMORCH_PROJECTS_FILE", self.scratch.as_posix() + "/projects.json"):
                            self.assertIn(part, said)

    def test_a_job_whose_entry_exists_writes_no_projects_file_and_is_not_refused(self):
        self.live.write_text(json.dumps({"projects": {"repo": {"root": "../repo"}}}), encoding="utf-8")
        with mock.patch.dict(os.environ, {job_guard.ENV: "x"}):
            got = install.install(str(self.repo), projects_file=self.live, profiles_dir=self.profiles)
        self.assertEqual(got["entry"], "unchanged")

    def test_the_scratch_folder_is_the_only_place_a_job_may_write(self):
        for path, allowed in ((self.scratch / "projects.json", True), (self.scratch / "a" / "b" / "p.json", True),
                              (self.live, False), (self.scratch.parent / "projects.json", False),
                              (self.tmp / ".scratch" / "job-2" / "projects.json", False),
                              (self.scratch / ".." / "job-2" / "projects.json", False)):
            with self.subTest(path=str(path)), mock.patch.dict(os.environ, {job_guard.ENV: "x"}):
                if allowed:
                    job_guard.refuse_projects_write(path, "a test", self.scratch)
                else:
                    with self.assertRaisesRegex(job_guard.JobRefused, REFUSED):
                        job_guard.refuse_projects_write(path, "a test", self.scratch)
        with mock.patch.dict(os.environ, {job_guard.ENV: "x"}), mock.patch.object(job_guard, "scratch_folder", return_value=None):
            with self.assertRaisesRegex(job_guard.JobRefused, "a file in your scratch folder"):
                job_guard.refuse_projects_write(self.live, "a test")


if __name__ == "__main__":
    unittest.main()
