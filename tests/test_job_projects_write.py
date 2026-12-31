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
from typing import Optional
from unittest import mock

TESTS = Path(__file__).resolve().parent
for p in (TESTS.parent, TESTS):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from plugin import __main__ as plugin_main  # noqa: E402
from plugin import install  # noqa: E402
from tasks import dispatch_job, job_guard, profile_init  # noqa: E402
from tasks.__main__ import main as tasks_main  # noqa: E402
from tasks.dispatch_env import Files  # noqa: E402
from test_plugin_install import TOY, _git_repo  # noqa: E402
from tests.dispatch_fakes import make_config  # noqa: E402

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

    def run_writer(self, writer: str, file: Path, job: bool, scratch: Optional[Path] = None, cwd: Optional[Path] = None):
        """(exit code, what it printed) of one writer whose environment names the projects file, under a job or not, with
        the scratch folder variable `scratch` names (none: unset) and the working directory `cwd` (default: the repository)."""
        argv = {"profile-init": ["profile-init", str(TOY), "--name", "probe"]}.get(writer)
        env = {"LLMORCH_PROJECTS_FILE": str(file), **({job_guard.ENV: str(self.tmp / "deny.json")} if job else {}),
               **({job_guard.SCRATCH_ENV: str(scratch)} if scratch else {})}
        here = os.getcwd()
        self.addCleanup(os.chdir, here)
        os.chdir(cwd or self.repo)
        with mock.patch.dict(os.environ, env), mock.patch.object(profile_init, "PROFILES_DIR", self.profiles), \
                contextlib.redirect_stdout(io.StringIO()) as out, contextlib.redirect_stderr(io.StringIO()) as err:
            if scratch is None:
                os.environ.pop(job_guard.SCRATCH_ENV, None)
            code = tasks_main(argv) if argv else plugin_main.main(["install", str(self.repo), "--name", "probe"])
        os.chdir(here)
        return code, out.getvalue() + err.getvalue()

    def test_each_writer_refuses_the_inherited_file_and_writes_a_scratch_file_in_a_job_only(self):
        """The scratch folder is the variable's, wherever the working directory is: the repository, the scratch folder
        (outside any repository) or a worktree nested there; the live file stays refused from each."""
        nested = _git_repo(self.scratch / "nested")
        outside = self.tmp / "elsewhere"
        outside.mkdir()
        cases = (("outside a job, the live file", False, self.live, self.scratch, None, True),
                 ("in a job, the inherited file", True, self.live, self.scratch, None, False),
                 ("in a job, a scratch file", True, self.scratch / "projects.json", self.scratch, None, True),
                 ("working in the scratch folder, a scratch file", True, self.scratch / "projects.json", self.scratch, self.scratch, True),
                 ("working in the scratch folder, the live file", True, self.live, self.scratch, self.scratch, False),
                 ("working in a nested worktree, a scratch file", True, self.scratch / "projects.json", self.scratch, nested, True),
                 ("working in a nested worktree, the live file", True, self.live, self.scratch, nested, False),
                 ("working outside any repository, a scratch file", True, self.scratch / "projects.json", self.scratch, outside, True),
                 ("no variable, a scratch file", True, self.scratch / "projects.json", None, None, False),
                 ("no variable, the live file", True, self.live, None, self.scratch, False))
        for writer in ("profile-init", "plugin install"):
            for where, job, file, scratch, cwd, wrote in cases:
                with self.subTest(writer=writer, case=where):
                    file.write_text(LISTED, encoding="utf-8")
                    shutil.rmtree(self.profiles / "probe", ignore_errors=True)
                    code, said = self.run_writer(writer, file, job, scratch, cwd)
                    self.assertEqual(code, 0 if wrote else 1, said)
                    self.assertEqual("probe" in json.loads(file.read_text(encoding="utf-8"))["projects"], wrote)
                    self.assertEqual((self.profiles / "probe").exists(), wrote)
                    if not wrote:
                        self.assertEqual(file.read_text(encoding="utf-8"), LISTED)
                        named = self.scratch.as_posix() + "/projects.json" if scratch else "a file in your scratch folder"
                        for part in (REFUSED, "LLMORCH_PROJECTS_FILE", named):
                            self.assertIn(part, said)

    def test_the_runner_gives_the_job_its_own_worktrees_scratch_folder_in_its_environment(self):
        tree = self.tmp / "wt" / "dispatch-x-0"
        files = Files(self.tmp / "s.json", None, self.tmp / "d.json")
        cfg = make_config(self.tmp)
        stale = {job_guard.SCRATCH_ENV: "elsewhere"}
        for given, base, want in ((tree, {}, str(tree.parent / ".scratch" / tree.name)), (tree, stale, str(tree.parent / ".scratch" / tree.name)),
                                  (None, stale, ""), (None, {}, "")):
            with self.subTest(tree=given, base=base):
                got = dispatch_job.env(cfg, "dispatch1", files, base, tree=given)
                self.assertEqual(got.get(job_guard.SCRATCH_ENV), want)
                self.assertEqual(got[job_guard.ENV], str(files.deny))
        got = dispatch_job.env(cfg, "dispatch1", files, {}, tree=tree)
        self.assertEqual(job_guard.scratch_folder(got), tree.parent / ".scratch" / tree.name)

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
        with mock.patch.dict(os.environ, {job_guard.ENV: "x", job_guard.SCRATCH_ENV: " "}):
            with self.assertRaisesRegex(job_guard.JobRefused, "a file in your scratch folder"):
                job_guard.refuse_projects_write(self.scratch / "projects.json", "a test")
        with mock.patch.dict(os.environ, {job_guard.ENV: "x", job_guard.SCRATCH_ENV: str(self.scratch)}):
            job_guard.refuse_projects_write(self.scratch / "projects.json", "a test")


if __name__ == "__main__":
    unittest.main()
