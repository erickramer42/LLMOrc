"""Tests of a project's host block and what dispatch needs of it: each refusal, a guarded git project, a github one as before."""
import clean_env  # noqa: F401  # isort: skip
import json
import subprocess
import tempfile
import unittest
from datetime import timedelta
from pathlib import Path

from tasks import code_host, dispatch_config, hook_probe
from tasks.dispatch_config import DispatchError
from tasks.projects import ProjectError, load_project

SSH = "git@git.example.org:acme/widget.git"
BASE = {"client": "agent", "settings_flag": "--settings", "worktree_root": "trees"}
RUN_IN = {"docker": {"wsl": "d", "image": "llmorc-job:1"}}


def git_host(**kw):
    return {"kind": "git", "remote": SSH, "server_guard": "hook", "land": "handoff", **kw}


def probe_record(remote, **kw):
    return {"format": hook_probe.FORMAT, "remote": remote, "at": hook_probe.now().isoformat(timespec="seconds"),
            "passed": True, "checks": [], "left": [], **kw}


class Case(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.root = self.dir / "repo"
        self.root.mkdir()
        subprocess.run(["git", "init", "-q", str(self.root)], check=True)
        for remote in (SSH, "/srv/widget.git"):
            hook_probe.write(self.dir, probe_record(remote))

    def origin(self, url, pushurl=""):
        subprocess.run(["git", "-C", str(self.root), "remote", "add", "origin", url], check=True)
        if pushurl:
            subprocess.run(["git", "-C", str(self.root), "remote", "set-url", "--push", "origin", pushurl], check=True)

    def load(self, entry):
        path = self.dir / "projects.json"
        path.write_text(json.dumps({"projects": {"demo": {"root": str(self.root), **entry}}}), encoding="utf-8")
        return load_project("demo", path)

    def config(self, project, dispatch=None):
        proj = self.load(project)
        return dispatch_config.parse({**BASE, "arm": "hold", **(dispatch or {})}, proj, self.dir, self.dir)


class LoadRefusals(Case):
    def test_each_bad_block_is_refused_at_load(self):
        rows = (
            ("an unknown kind", {"host": {"kind": "svn"}}, "host takes"),
            ("a block that is no object", {"host": "git"}, "host takes"),
            ("an unknown git key", {"host": git_host(branch="dev")}, "not branch"),
            ("a key on a github block", {"host": {"kind": "github", "remote": SSH}, "github": "acme/widget"},
             "takes kind alone"),
            ("a key on a gitlab block", {"host": {"kind": "gitlab", "land": "ff"}}, "takes kind alone"),
            ("a missing server_guard", {"host": {k: v for k, v in git_host().items() if k != "server_guard"}}, "server_guard"),
            ("an unknown server_guard", {"host": git_host(server_guard="trust")}, "server_guard"),
            ("a missing land", {"host": {k: v for k, v in git_host().items() if k != "land"}}, "land"),
            ("an unknown land", {"host": git_host(land="rebase")}, "land"),
            ("a missing remote", {"host": {k: v for k, v in git_host().items() if k != "remote"}}, "host.remote"),
            ("a token in an https remote", {"host": git_host(remote="https://u:t0k@git.example.org/r.git")}, "host.remote"),
            ("a transport helper", {"host": git_host(remote="ext::sh")}, "host.remote"),
            ("an unknown scheme", {"host": git_host(remote="gopher://h/r")}, "host.remote"),
            ("a git host naming a github repository", {"host": git_host(), "github": "acme/widget"}, "names no github"),
            ("a git host naming a github_host", {"host": git_host(), "github_host": "ghe.example.org"}, "names no github"),
            ("a review_host on a block not in hand-off mode", {"host": git_host(land="ff", review_host="gerrit")},
             "only with land handoff"),
            ("a review_host that is no text", {"host": git_host(review_host=["gerrit"])}, "takes text"),
            ("an empty review_host", {"host": git_host(review_host=" ")}, "takes text"),
        )
        for label, entry, says in rows:
            with self.subTest(label):
                with self.assertRaises(ProjectError) as caught:
                    self.load(entry)
                self.assertIn("project 'demo'", str(caught.exception))
                self.assertIn(says, str(caught.exception))
                self.assertNotIn("t0k", str(caught.exception))

    def test_a_missing_block_is_github_and_a_git_block_is_kept(self):
        self.assertEqual(self.load({"github": "acme/widget"}).host, code_host.GITHUB)
        self.assertEqual(self.load({"host": git_host()}).host, code_host.Host("git", SSH, "hook", "handoff"))
        self.assertEqual(self.load({"host": git_host(review_host="Gerrit at review.example.org")}).host.review_host,
                         "Gerrit at review.example.org")

    def test_a_remote_is_read_as_a_path_or_a_server_address(self):
        for url, path in (("file:///srv/r.git", True), ("FILE://C:/r.git", True), ("/srv/r.git", True), ("C:/r.git", True),
                          ("C:\\r.git", True), ("../r.git", True), ("\\\\nas\\share\\r.git", True), (SSH, False),
                          ("ssh://git@h/r.git", False), ("https://h/r.git", False), ("nas:r.git", False)):
            with self.subTest(url):
                self.assertEqual(code_host.is_path_remote(url), path)


class DispatchRefusals(Case):
    def test_each_unsafe_or_unmatched_block_is_refused(self):
        rows = (
            ("gitlab", "", {"host": {"kind": "gitlab"}}, {}, "no gitlab client"),
            ("no origin remote", "", {"host": git_host()}, {}, "origin remote cannot be read"),
            ("another origin", "git@git.example.org:acme/other.git", {"host": git_host()}, {}, "name the origin"),
            ("a pushurl elsewhere", (SSH, "/srv/widget.git"), {"host": git_host()}, {}, "pushes to '/srv/widget.git'"),
            ("an origin and a pushurl with a token",
             ("https://u:t0k@git.example.org/acme/widget.git", "ssh://p:t0k@git.example.org/acme/widget.git"),
             {"host": git_host()}, {}, "fetches from 'https://git.example.org/acme/widget.git' and pushes to "
                                       "'ssh://git.example.org/acme/widget.git'"),
            ("server_guard none without run_in", SSH, {"host": git_host(server_guard="none")}, {}, "needs dispatch.run_in"),
            ("a path remote without run_in", "/srv/widget.git", {"host": git_host(remote="/srv/widget.git")}, {},
             "needs dispatch.run_in"),
            ("a file:// remote without run_in", "file:///srv/widget.git",
             {"host": git_host(remote="file:///srv/widget.git")}, {}, "needs dispatch.run_in"),
            ("server_guard none with a secret", SSH, {"host": git_host(server_guard="none")},
             {"run_in": {"docker": {"wsl": "d", "image": "i", "secrets": {"GH_TOKEN": str(Path(tempfile.gettempdir()) / "t")}}}},
             "gives the job no secret"),
            ("arm auto", SSH, {"host": git_host()}, {"arm": "auto"}, "takes dispatch.arm hold"),
            ("a merge_method for handoff", SSH, {"host": git_host()}, {"merge_method": "merge"}, "takes no merge_method"),
            ("another merge_method than land's", SSH, {"host": git_host(land="squash")}, {"merge_method": "merge"},
             "takes merge_method squash"),
        )
        for label, origin, project, dispatch, says in rows:
            with self.subTest(label):
                subprocess.run(["git", "-C", str(self.root), "remote", "remove", "origin"], capture_output=True)
                if origin:
                    self.origin(*((origin,) if isinstance(origin, str) else origin))
                with self.assertRaises(DispatchError) as caught:
                    self.config(project, dispatch)
                self.assertIn("project 'demo'", str(caught.exception))
                self.assertIn(says, str(caught.exception))
                self.assertNotIn("t0k", str(caught.exception))

    def test_server_guard_hook_needs_a_passing_probe_of_its_own_remote(self):
        old = (hook_probe.now() - hook_probe.MAX_AGE - timedelta(days=1)).isoformat(timespec="seconds")
        rows = (
            ("no record", None, "no probe record"),
            ("a failed probe", probe_record(SSH, passed=False), "did not pass"),
            ("another remote's record", probe_record("git@git.example.org:acme/other.git"), "acme/other.git"),
            ("a stale probe", probe_record(SSH, at=old), "older than"),
        )
        self.origin(SSH)
        file = hook_probe.path(self.dir, SSH)
        for label, rec, says in rows:
            with self.subTest(label):
                file.unlink(missing_ok=True)
                if rec is not None:
                    file.write_text(json.dumps(rec), encoding="utf-8")
                for host, dispatch in ((git_host(), {}), (git_host(land="squash"), {"run_in": RUN_IN})):
                    with self.assertRaises(DispatchError) as caught:
                        self.config({"host": host}, dispatch)
                    self.assertIn(says, str(caught.exception))
                    self.assertIn("python -m tasks git-hook-probe --project demo", str(caught.exception))
        file.unlink()
        self.assertEqual(self.config({"host": git_host(server_guard="none", land="squash")}, {"run_in": RUN_IN}).land,
                         "squash", "server_guard none reads a probe record")

    def test_an_absent_arm_is_not_hold(self):
        self.origin(SSH)
        proj = self.load({"host": git_host()})
        with self.assertRaisesRegex(DispatchError, "takes dispatch.arm hold, and it is auto"):
            dispatch_config.parse(BASE, proj, self.dir, self.dir)

    def test_a_guarded_git_project_is_dispatched_with_its_kind_and_land(self):
        rows = (
            ("hook over ssh, hand-off", SSH, git_host(), {}, ("git", "handoff", "merge")),
            ("hook, ff takes rebase", SSH, git_host(land="ff"), {"merge_method": "rebase"}, ("git", "ff", "rebase")),
            ("none under run_in", SSH, git_host(server_guard="none", land="squash"), {"run_in": RUN_IN},
             ("git", "squash", "squash")),
            ("a path remote under run_in", "/srv/widget.git", git_host(remote="/srv/widget.git"), {"run_in": RUN_IN},
             ("git", "handoff", "merge")),
        )
        for label, origin, host, dispatch, want in rows:
            with self.subTest(label):
                subprocess.run(["git", "-C", str(self.root), "remote", "remove", "origin"], capture_output=True)
                self.origin(origin)
                cfg = self.config({"host": host}, dispatch)
                self.assertEqual((cfg.host_kind, cfg.land, cfg.merge_method, cfg.github), want + ("",))


class GithubConfig(Case):
    def test_a_github_project_reads_as_before_with_no_origin_read(self):
        dispatch = {"arm": "auto", "merge_method": "squash"}
        plain = self.config({"github": "acme/widget"}, dispatch)
        self.assertEqual(self.config({"github": "acme/widget", "host": {"kind": "github"}}, dispatch), plain)
        self.assertEqual((plain.host_kind, plain.land, plain.github, plain.arm, plain.merge_method),
                         ("github", "", "acme/widget", "auto", "squash"))
        with self.assertRaisesRegex(DispatchError, "needs the project's github repository"):
            self.config({"host": {"kind": "github"}})


if __name__ == "__main__":
    unittest.main()
