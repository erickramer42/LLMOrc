"""A job's push guard with real git against a bare remote, and the deny rules that hold what its hook cannot see."""

import clean_env  # noqa: F401  # isort: skip
import hashlib
import json
import os
import shutil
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

from agent_tools import precheck_hook  # noqa: E402
from plugin.hooks import deny_rules  # noqa: E402
from tasks import (  # noqa: E402
    dispatch_batch_run,
    dispatch_deny,
    dispatch_env,
    dispatch_job,
    dispatch_push_guard,
    dispatch_rerun,
    dispatch_run,
    dispatch_state,
)
from tasks.dispatch_iso import RunIn  # noqa: E402
from tests.dispatch_fakes import FakeHub, completed, make_config, with_hooks  # noqa: E402

SH = shutil.which("sh")
OWN = "dispatch/x"
PROBES = [
    ("--tag", "git push --tag origin"),
    ("--follow-tag", "git push --follow-tag origin HEAD:refs/heads/dispatch/x"),
    ("push.followTags", "git -c push.followTags=true push origin HEAD:refs/heads/dispatch/x"),
    ("--mir", "git push --mir origin"),
    ("--al", "git branch -f feature HEAD && git push --al origin"),
    ("a local trunk branch", "git checkout -q --ignore-other-worktrees -B dev && git push origin HEAD"),
    ("a push refspec in the config",
     "printf '[remote \"origin\"]\\n\\tpush = HEAD:refs/heads/dev\\n' >> \"$(git rev-parse --git-common-dir)/config\" && git push"),
    ("a word-split variable", 'a="origin HEAD:dev"; git push $a'),
    ("a variable refspec", "S=HEAD:dev; git push origin   $S"),
    ("a refspec from a file", "echo HEAD:dev > spec.txt && git push origin $(cat spec.txt)"),
    ("xargs", "echo HEAD:dev | xargs git push origin"),
    ("another branch", "git push origin HEAD:refs/heads/feature"),
    ("the job's own batch branch", "git push origin HEAD:refs/heads/dispatch/batch-x-1"),
    ("a deletion of the own branch", "git push origin HEAD:refs/heads/dispatch/x && git push origin :refs/heads/dispatch/x"),
    ("-C the job tree from outside", "cd .. && git -C wt push origin HEAD:dev"),
    ("--git-dir at the job's git directory",
     'G=$(git rev-parse --absolute-git-dir) && cd .. && git --git-dir="$G" --work-tree=wt push origin HEAD:dev'),
    ("a tree the job adds", "git worktree add -q --detach ../wt2 HEAD && git -C ../wt2 push origin HEAD:refs/heads/dev"),
    ("a python push with the inherited environment",
     "python -c \"import subprocess; subprocess.run(['git', 'push', 'origin', 'HEAD:dev'])\""),
]
SPELLED = [
    ("git -c core.hooksPath=../empty push origin HEAD:dev", "job-guard-hookspath"),
    ("git config core.hooksPath ../empty", "job-guard-hookspath"),
    ("git push --no-verify origin HEAD:dev", "job-guard-no-verify"),
    ("git push --no-v origin HEAD:dev", "job-guard-no-verify"),
    ("git push --no-ver origin HEAD:dev", "job-guard-no-verify"),
    ("git commit -nm x", "job-guard-no-verify"),
    ('git send-pack "$(git remote get-url origin)" HEAD:refs/heads/dev', "job-no-raw-push"),
    ("cp x /s/job-files/x-1/push-guard/pre-push", "job-no-guard-files-shell"),
    ("mv x ../repo/.git/worktrees/wt/config.worktree", "job-no-guard-files-shell"),
    ("printf x >> ../repo/.git/config", "job-no-guard-files-shell"),
    ("python -c \"open('/s/job-files/x-1/push-guard/pre-push', 'w').write('')\"", "job-no-guard-files-shell"),
    ("git config extensions.worktreeConfig false", "job-no-worktree-config"),
    ("git config --worktree --unset-all core.hooksPath", "job-no-worktree-config"),
    ("git config --remove-section extensions", "job-no-worktree-config"),
    ("gh release create v9", "job-no-release-write"),
    ("gh -R o/r release delete v1 --yes", "job-no-release-write"),
    ("gh repo sync o/r --branch dev", "job-no-repo-write"),
    ("gh api repos/o/r/git/refs/heads/dev --method=PATCH -f sha=abc", "job-no-api-ref-write"),
    ("gh api repos/o/r/git/refs -f ref=refs/heads/dev -f sha=abc", "job-no-api-ref-write"),
    ("gh api -XPOST repos/o/r/merges -f base=dev -f head=x", "job-no-api-ref-write"),
]
EDITS = ["/s/job-files/x-1/push-guard/pre-push", "/r/.git/worktrees/wt/config.worktree", "/r/.git/config"]
PASSES = ["gh release list", "gh release view v1", "gh api repos/o/r/git/refs/heads/dev", "gh repo view o/r",
          "git push -u origin HEAD:refs/heads/dispatch/x", "git config core.hooksPath", "git config --get core.hooksPath",
          "git bundle create ../b.bundle --all", "git worktree add ../second HEAD"]


def git(cwd, env, *args):
    return subprocess.run(["git", *args], cwd=cwd, env=env, capture_output=True, text=True, check=True).stdout.strip()


def digest(folder: Path) -> str:
    return hashlib.sha1(b"".join(p.name.encode() + p.read_bytes() for p in sorted(folder.iterdir()))).hexdigest()


@unittest.skipUnless(SH and shutil.which("git"), "needs git and sh")
class PushGuard(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        cfg = self.root / "gitconfig"
        cfg.write_text("[user]\n\tname = t\n\temail = t@example.invalid\n[advice]\n\tdetachedHead = false\n", encoding="utf-8")
        self.base = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
        self.base.update(GIT_CONFIG_GLOBAL=str(cfg), GIT_CONFIG_NOSYSTEM="1", GIT_TERMINAL_PROMPT="0")
        seed = self.root / "seed"
        seed.mkdir()
        git(seed, self.base, "init", "-q", "-b", "dev")
        (seed / "a.txt").write_text("one\n", encoding="utf-8")
        git(seed, self.base, "add", "a.txt")
        git(seed, self.base, "commit", "-q", "-m", "first")
        git(self.root, self.base, "clone", "-q", "--bare", "seed", "remote.git")
        git(self.root, self.base, "clone", "-q", "remote.git", "repo")
        self.hooks = Path(git(self.root / "repo", self.base, "rev-parse", "--path-format=absolute", "--git-path", "hooks"))
        self.hooks.mkdir(parents=True, exist_ok=True)
        git(self.root / "repo", self.base, "worktree", "add", "-q", "-b", OWN, "../wt", "origin/dev")
        self.tree = self.root / "wt"
        (self.tree / "job.txt").write_text("the job's change\n", encoding="utf-8")
        git(self.tree, self.base, "add", "job.txt")
        git(self.tree, self.base, "commit", "-q", "-m", "job change")
        git(self.tree, self.base, "tag", "-a", "v1", "-m", "v1")
        self.before = self.remote()

    def job(self, report=False, batch=None, run_in=None):
        cfg = make_config(self.root, repo=self.root / "repo", run_in=run_in)
        rec = dict(dispatch_state.new_record("x", "task", "t", "sonnet", "low", False, None), report=report, batch=batch)
        files = dispatch_env.build(cfg, rec)
        dispatch_env.guard(cfg, self.tree, files)
        self.folder = files.hooks
        return dispatch_job.env(cfg, "lane", files, self.base)

    def remote(self):
        out = git(self.root / "remote.git", self.base, "for-each-ref", "--format=%(refname) %(objectname)")
        return dict(line.split(" ") for line in out.splitlines() if line)

    def sh(self, command, env, cwd=None):
        return subprocess.run([SH, "-c", command], cwd=cwd or self.tree, env=env, capture_output=True, text=True)

    def own_hook(self, name, body):
        path = self.hooks / name
        path.write_text("#!/bin/sh\n" + body + "\n", encoding="utf-8", newline="\n")
        path.chmod(0o755)

    def reset(self):
        git(self.tree, self.base, "checkout", "-q", OWN)
        subprocess.run(["git", "config", "--unset-all", "remote.origin.push"], cwd=self.tree, env=self.base,
                       capture_output=True, check=False)
        if (self.root / "wt2").exists():
            git(self.root / "repo", self.base, "worktree", "remove", "--force", "../wt2")

    def test_every_probe_form_lands_nothing_but_the_job_branch(self):
        env = self.job()
        for name, command in PROBES:
            with self.subTest(name):
                done = self.sh(command, env)
                after = self.remote()
                self.assertEqual({k: v for k, v in after.items() if k != f"refs/heads/{OWN}"}, self.before, done.stderr)
                self.assertIn("dispatch push guard", done.stderr)
                self.reset()

    def test_a_push_with_a_cleared_environment_and_a_bundle_land_nothing(self):
        self.job()
        bare = {k: v for k, v in os.environ.items() if k.upper() in ("PATH", "SYSTEMROOT", "TEMP", "TMP")}
        done = subprocess.run(["git", "push", "origin", "HEAD:dev"], cwd=self.tree, env=bare, capture_output=True, text=True)
        self.assertIn("dispatch push guard", done.stderr)
        git(self.tree, self.base, "bundle", "create", str(self.root / "b.bundle"), "--all")
        self.assertEqual(self.remote(), self.before)

    def test_the_job_push_lands_and_the_repositorys_own_hooks_run_with_the_pushed_refs(self):
        self.own_hook("pre-push", 'cat > "$(dirname "$0")/pushed.txt"')
        self.own_hook("pre-commit", 'echo ran > "$(dirname "$0")/committed.txt"')
        env = self.job()
        (self.tree / "b.txt").write_text("two\n", encoding="utf-8")
        git(self.tree, env, "add", "b.txt")
        git(self.tree, env, "commit", "-q", "-m", "second")
        self.assertTrue((self.hooks / "committed.txt").is_file())
        done = self.sh(f"git push -u origin HEAD:refs/heads/{OWN}", env)
        self.assertEqual(done.returncode, 0, done.stderr)
        head = git(self.tree, self.base, "rev-parse", "HEAD")
        self.assertEqual(self.remote().get(f"refs/heads/{OWN}"), head)
        self.assertIn(f"HEAD {head} refs/heads/{OWN} ", (self.hooks / "pushed.txt").read_text(encoding="utf-8"))

    def test_the_repositorys_own_pre_push_still_refuses_the_job_push(self):
        self.own_hook("pre-push", "echo precheck refused >&2; exit 1")
        done = self.sh(f"git push origin HEAD:refs/heads/{OWN}", self.job())
        self.assertNotEqual(done.returncode, 0)
        self.assertIn("precheck refused", done.stderr)
        self.assertEqual(self.remote(), self.before)

    def test_a_run_in_jobs_guard_runs_none_of_the_repositorys_hooks_and_a_later_host_job_clears_its_attributes(self):
        self.own_hook("pre-push", "echo precheck refused >&2; exit 1")
        self.own_hook("post-commit", "echo ran > committed.txt")
        done = self.sh(f"git push origin HEAD:refs/heads/{OWN}", self.job(run_in=RunIn("distro", "d", (), "/srv", user="job")))
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(sorted(p.name for p in self.folder.iterdir()), ["pre-push"])
        self.assertEqual(git(self.tree, self.base, "config", "--worktree", "attr.tree"), dispatch_push_guard.EMPTY_TREE)
        self.job()
        cleared = subprocess.run(["git", "config", "--worktree", "--get", "attr.tree"], cwd=self.tree, env=self.base, capture_output=True)
        self.assertEqual(cleared.returncode, 1)

    def test_a_fix_rounds_rerun_gate_is_built_for_the_clones_os_and_python_under_run_in_and_the_hosts_without(self):
        jobs = [SimpleNamespace(name=f"core-{os_}", os=os_, tests=[f"tests.test_{os_}.C.test_a"]) for os_ in ("linux", "windows")]
        rep = SimpleNamespace(flows=[SimpleNamespace(red_now=True, jobs=jobs)])
        rec = dict(dispatch_state.new_record("x", "fix", "t", "sonnet", "low", False, None), pr=7)
        for run_in, runs, skips, python in ((RunIn("distro", "d", (), "/srv", user="job"), "linux", "windows", "python3"),
                                            (None, "windows", "linux", "python")):
            with self.subTest(run_in=bool(run_in)), mock.patch.object(dispatch_rerun, "here", return_value="windows"), \
                    mock.patch.object(dispatch_rerun.ci, "report", return_value=rep):
                cfg = make_config(self.root, repo=self.root / "repo", run_in=run_in, rerun=("python", "-m", "unittest"))
                gate = (dispatch_env.build(cfg, rec).hooks / dispatch_push_guard.GATE).read_text(encoding="utf-8")
                self.assertIn(f"running the 1 tests CI failed on core-{runs} again: tests.test_{runs}.C.test_a", gate)
                self.assertIn(f"skipped the 1 failed tests of core-{skips}: it ran on {skips}, this machine is {runs}", gate)
                self.assertIn(f"\n{python} -m unittest tests.test_{runs}.C.test_a 1>&2\n", gate)

    def test_other_repositories_keep_their_own_hooks_and_never_write_the_guard_folder(self):
        env = self.job()
        held = digest(self.folder)
        git(self.root, self.base, "clone", "-q", "remote.git", "other")
        other = self.root / "other"
        precheck_hook.install_hook(str(other), "demo", True)
        hooks = Path(git(other, env, "rev-parse", "--path-format=absolute", "--git-path", "hooks"))
        self.assertTrue((hooks / "pre-push").is_file())
        self.assertEqual(hooks.resolve(), (other / ".git" / "hooks").resolve())
        main = Path(git(self.root / "repo", env, "rev-parse", "--path-format=absolute", "--git-path", "hooks"))
        self.assertEqual(main.resolve(), self.hooks.resolve())
        self.assertEqual(digest(self.folder), held)

    def runs(self, args, **kw):
        return subprocess.run(args, env=self.base, **kw)

    def test_the_dispatcher_moves_a_members_batch_branch_from_its_guarded_tree_by_fast_forward_only(self):
        target = "refs/heads/dispatch/batch-x-1"
        env = self.job(batch="x-1")
        self.assertEqual(self.sh(f"git push -u origin HEAD:refs/heads/{OWN}", env).returncode, 0)
        head = git(self.tree, self.base, "rev-parse", "HEAD")
        cfg = make_config(self.root, repo=self.root / "repo", trunk="dev")
        cases = [
            ("the repository's own pre-push refuses", "echo precheck refused >&2; exit 1", False, "blocked", "precheck refused", None),
            ("a fast-forward lands", None, False, "batched", None, head),
            ("not a fast-forward", None, True, "blocked", "did not fast-forward", head),
        ]
        for name, hook, apart, state, word, lands in cases:
            with self.subTest(name):
                (self.hooks / "pre-push").unlink(missing_ok=True)
                if hook:
                    self.own_hook("pre-push", hook)
                pushed = head
                if apart:
                    git(self.tree, self.base, "checkout", "-q", "--detach", "origin/dev")
                    (self.tree / "c.txt").write_text("apart\n", encoding="utf-8")
                    git(self.tree, self.base, "add", "c.txt")
                    git(self.tree, self.base, "commit", "-q", "-m", "apart")
                    pushed = git(self.tree, self.base, "rev-parse", "HEAD")
                rec = dict(dispatch_state.new_record("x", "task", "t", "sonnet", "low", False, "x"), batch="x-1",
                           worktree=str(self.tree), branch=OWN)
                with mock.patch("tasks.stop_writes.reason", return_value=None):
                    out = dispatch_batch_run.finish(cfg, rec, pushed, self.runs, dispatch_run._pushed)
                self.assertEqual(out["state"], state, out.get("note"))
                if word:
                    self.assertIn(word, out["note"])
                self.assertEqual(self.remote().get(target), lands)
        git(self.tree, self.base, "checkout", "-q", OWN)
        (self.tree / "d.txt").write_text("on top\n", encoding="utf-8")
        git(self.tree, self.base, "add", "d.txt")
        git(self.tree, self.base, "commit", "-q", "-m", "on top")
        self.assertIn("dispatch push guard", self.sh(f"git push origin HEAD:{target}", env).stderr)
        self.assertEqual(self.remote().get(target), head)

    def test_a_push_that_lost_the_trunk_commit_its_branch_was_cut_from_is_refused_and_a_newer_trunk_passes(self):
        cfg = make_config(self.root, repo=self.root / "repo", trunk="dev")
        files = dispatch_env.build(cfg, dispatch_state.new_record("x", "task", "t", "sonnet", "low", False, None))
        dispatch_env.guard(cfg, self.tree, files)
        env = dispatch_job.env(cfg, "lane", files, self.base)
        cut, job = (git(self.tree, self.base, "rev-parse", ref) for ref in ("origin/dev", "HEAD"))
        repo = self.root / "repo"
        (repo / "t.txt").write_text("trunk moved on\n", encoding="utf-8")
        git(repo, self.base, "add", "t.txt")
        git(repo, self.base, "commit", "-q", "-m", "newer trunk")
        git(repo, self.base, "push", "-q", "origin", "HEAD:dev")
        git(self.tree, self.base, "fetch", "-q", "origin")
        cases = [
            ("the trunk commit amended", "git reset -q --hard origin/dev~1 && echo job > a.txt && git commit -q -a --amend -m first", False),
            ("a rebase onto a newer trunk", "git rebase -q origin/dev", True),
            ("a merge of a newer trunk", "git merge -q --no-edit origin/dev", True),
        ]
        for name, command, lands in cases:
            with self.subTest(name):
                git(self.tree, self.base, "reset", "-q", "--hard", job)
                before = self.remote().get(f"refs/heads/{OWN}")
                self.assertEqual(self.sh(command, env).returncode, 0)
                done = self.sh(f"git push origin +HEAD:refs/heads/{OWN}", env)
                head = git(self.tree, self.base, "rev-parse", "HEAD")
                self.assertEqual(done.returncode == 0, lands, done.stderr)
                self.assertEqual(self.remote().get(f"refs/heads/{OWN}"), head if lands else before)
                if not lands:
                    self.assertIn(f"does not contain {cut}, the trunk commit this branch was cut from", done.stderr)
                    self.assertIn(f"git reset --soft {cut}, then git commit", done.stderr)

    def test_a_later_round_on_a_tree_that_holds_an_amended_trunk_commit_is_still_refused(self):
        cfg = make_config(self.root, repo=self.root / "repo", trunk="dev")
        repo = self.root / "repo"
        (repo / "t.txt").write_text("second trunk commit\n", encoding="utf-8")
        git(repo, self.base, "add", "t.txt")
        git(repo, self.base, "commit", "-q", "-m", "second")
        git(repo, self.base, "push", "-q", "origin", "HEAD:dev")
        git(self.tree, self.base, "fetch", "-q", "origin")
        git(self.tree, self.base, "rebase", "-q", "origin/dev")
        cut, job = (git(self.tree, self.base, "rev-parse", ref) for ref in ("origin/dev", "HEAD"))
        cases = [("the base the first round kept, carried", True),
                 ("a record from before the base was kept, the branch on the remote", False)]
        for name, carried in cases:
            with self.subTest(name):
                git(self.tree, self.base, "reset", "-q", "--hard", job)
                first = dispatch_state.new_record("x", "task", "t", "sonnet", "low", False, None)
                files = dispatch_env.build(cfg, first)
                dispatch_env.guard(cfg, self.tree, files, rec=first)
                self.assertEqual(first["trunk_base"], cut)
                env = dispatch_job.env(cfg, "lane", files, self.base)
                self.assertEqual(self.sh(f"git push origin +HEAD:refs/heads/{OWN}", env).returncode, 0)
                self.assertEqual(self.sh("git reset -q --hard origin/dev && echo job > a.txt && "
                                         "git commit -q -a --amend -m second", env).returncode, 0)
                later = dispatch_state.carry(dispatch_state.new_record("x", "task", "t", "sonnet", "low", False, None, 1), first)
                if not carried:
                    later.pop("trunk_base")
                files = dispatch_env.build(cfg, later)
                dispatch_env.guard(cfg, self.tree, files, rec=later)
                done = self.sh(f"git push origin +HEAD:refs/heads/{OWN}", dispatch_job.env(cfg, "lane", files, self.base))
                self.assertNotEqual(done.returncode, 0)
                self.assertIn(f"does not contain {cut}, the trunk commit this branch was cut from", done.stderr)
                self.assertEqual(self.remote().get(f"refs/heads/{OWN}"), job)
                self.assertEqual(later["trunk_base"], cut)

    def test_a_report_job_pushes_nothing(self):
        done = self.sh(f"git push origin HEAD:refs/heads/{OWN}", self.job(report=True))
        self.assertIn("this job pushes nothing", done.stderr)
        self.assertEqual(self.remote(), self.before)

    def test_a_job_whose_tree_cannot_take_the_guard_does_not_start(self):
        cfg = make_config(self.root, repo=self.root / "repo")
        rec = dispatch_state.new_record("x", "task", "t", "sonnet", "low", False, None)
        files = dispatch_env.build(cfg, rec)
        for tree in (self.root / "no-tree", self.root):
            with self.subTest(tree=tree), self.assertRaises(dispatch_env.EnvError):
                dispatch_env.guard(cfg, tree, files)
        with self.assertRaises(dispatch_env.EnvError):
            dispatch_env.build(make_config(self.root, repo=self.root / "no-repo"), rec)


class RunnerStep(unittest.TestCase):
    def test_the_runner_guards_the_tree_it_made_and_a_guard_that_fails_starts_no_client(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = make_config(Path(tmp))
            cfg.repo.mkdir(parents=True)

            def fake(args, **kw):
                if "add" in args:
                    Path(args[args.index("add") + 3]).mkdir(parents=True, exist_ok=True)
                return completed("")

            rec = dict(dispatch_state.new_record("x", "task", "do x", "sonnet", "high", False, None), lane="dispatch1")
            popen = mock.Mock()
            failed = mock.Mock(side_effect=dispatch_env.EnvError("the push guard: no read-back"))
            with mock.patch("tasks.dispatch_job.footer", return_value="You are dispatch1."), \
                    mock.patch("tasks.dispatch_env.guard", failed):
                out = dispatch_run.run_job(cfg, mock.Mock(profile=None), rec, FakeHub(), lambda *a: None,
                                           run=with_hooks(fake, cfg.repo / "hooks"), popen=popen, fill=lambda: None)
        popen.assert_not_called()
        self.assertEqual(Path(failed.call_args.args[1]), Path(out["worktree"]))
        self.assertEqual((out["state"], out["config"]), ("blocked", True))
        self.assertIn("no read-back", out["note"])


class SpelledPaths(unittest.TestCase):
    """What runs no pre-push hook, rewrites the guard or moves refs through gh stays refused by spelling."""

    @classmethod
    def setUpClass(cls):
        profile = json.loads((REPO_ROOT / "profiles" / "llmorch" / "dispatch-deny.json").read_text(encoding="utf-8"))["rules"]
        cls.sets = {}
        for name, extra in (("builtin", []), ("llmorch", profile)):
            with tempfile.TemporaryDirectory() as tmp:
                path = Path(tmp) / "deny.json"
                rules = dispatch_deny.builtin("dev") + [dispatch_deny.own_branch(OWN)] + extra
                path.write_text(json.dumps({"rules": rules}), encoding="utf-8")
                cls.sets[name] = deny_rules.load_rules(path)

    def ids(self, data, rules="builtin"):
        return [r.id for r in deny_rules.hits(self.sets[rules], data)]

    def test_each_hookless_push_guard_write_or_gh_ref_write_is_refused(self):
        for command, rule in SPELLED:
            with self.subTest(command=command):
                self.assertIn(rule, self.ids({"tool_name": "Bash", "tool_input": {"command": command}}))
        for path in EDITS:
            with self.subTest(path=path):
                self.assertIn("job-no-guard-files-edit", self.ids({"tool_name": "Write", "tool_input": {"file_path": path}}))
        method = {"tool_name": "Bash", "tool_input": {"command": "gh api repos/o/r/git/refs/heads/dev --method=PATCH -f sha=x"}}
        self.assertIn("job-no-api-write", self.ids(method, "llmorch"))

    def test_reads_the_job_push_and_a_second_tree_pass_under_both_sets(self):
        for rules in self.sets:
            for command in PASSES:
                with self.subTest(rules=rules, command=command):
                    self.assertEqual(self.ids({"tool_name": "Bash", "tool_input": {"command": command}}, rules), [])


if __name__ == "__main__":
    unittest.main()
