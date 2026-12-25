"""A job's push guard with real git against a bare remote, and the deny rules that hold what its hook cannot see."""

import clean_env  # noqa: F401  # isort: skip
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from plugin.hooks import deny_commands  # noqa: E402
from tasks import dispatch_deny, dispatch_env, dispatch_job, dispatch_push_guard, dispatch_state  # noqa: E402
from tests.dispatch_fakes import make_config  # noqa: E402

SH = shutil.which("sh")
OWN = "dispatch/x"
TAG_PROBES = [
    ("--tag", "git push --tag origin"),
    ("--follow-tag", "git push --follow-tag origin HEAD:refs/heads/dispatch/x"),
    ("push.followTags", "git -c push.followTags=true push origin HEAD:refs/heads/dispatch/x"),
    ("--mir", "git push --mir origin"),
    ("--al", "git branch -f feature HEAD && git push --al origin"),
]
TRUNK_PROBES = [
    ("a local trunk branch", "git checkout -q --ignore-other-worktrees -B dev && git push origin HEAD"),
    ("a push refspec in the config",
     "printf '[remote \"origin\"]\\n\\tpush = HEAD:refs/heads/dev\\n' >> \"$(git rev-parse --git-common-dir)/config\" && git push"),
    ("a word-split variable", 'a="origin HEAD:dev"; git push $a'),
    ("a variable refspec", "S=HEAD:dev; git push origin   $S"),
    ("a refspec from a file", "echo HEAD:dev > spec.txt && git push origin $(cat spec.txt)"),
    ("xargs", "echo HEAD:dev | xargs git push origin"),
    ("another branch", "git push origin HEAD:refs/heads/feature"),
    ("a deletion of the own branch", "git push origin HEAD:refs/heads/dispatch/x && git push origin :refs/heads/dispatch/x"),
]
SPELLED = [
    ('git send-pack "$(git remote get-url origin)" HEAD:refs/heads/dev', "job-no-raw-push"),
    ("git push --no-verify origin HEAD:dev", "job-no-no-verify"),
    ("git -c core.hooksPath=/x push origin HEAD:dev", "job-no-hookspath"),
    ("env -u GIT_CONFIG_COUNT git push origin HEAD:dev", "job-no-git-config-env"),
    ("unset GIT_CONFIG_COUNT; git push origin HEAD:dev", "job-no-git-config-env"),
    ("rm -rf $DEMO_STATE/job-files", "job-no-job-files-shell"),
    ("gh release create v9", "job-no-release-write"),
    ("gh -R o/r release delete v1 --yes", "job-no-release-write"),
    ("gh repo sync o/r --branch dev", "job-no-repo-write"),
    ("gh api repos/o/r/git/refs/heads/dev --method=PATCH -f sha=abc", "job-no-api-ref-write"),
    ("gh api repos/o/r/git/refs -f ref=refs/heads/dev -f sha=abc", "job-no-api-ref-write"),
    ("gh api -XPOST repos/o/r/merges -f base=dev -f head=x", "job-no-api-ref-write"),
]
PASSES = ["gh release list", "gh release view v1", "gh api repos/o/r/git/refs/heads/dev", "gh repo view o/r",
          "git push -u origin HEAD:refs/heads/dispatch/x", "grep -rn GIT_CONFIG_COUNT tasks"]


def git(cwd, env, *args):
    return subprocess.run(["git", *args], cwd=cwd, env=env, capture_output=True, text=True, check=True).stdout.strip()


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

    def job_env(self, report=False):
        cfg = make_config(self.root, repo=self.root / "repo")
        rec = dict(dispatch_state.new_record("x", "task", "t", "sonnet", "low", False, None), report=report)
        files = dispatch_env.build(cfg, rec)
        return dispatch_job.env(cfg, "lane", files, self.base)

    def remote(self):
        out = git(self.root / "remote.git", self.base, "for-each-ref", "--format=%(refname) %(objectname)")
        return dict(line.split(" ") for line in out.splitlines() if line)

    def sh(self, command, env):
        return subprocess.run([SH, "-c", command], cwd=self.tree, env=env, capture_output=True, text=True)

    def own_hook(self, name, body):
        path = self.hooks / name
        path.write_text("#!/bin/sh\n" + body + "\n", encoding="utf-8", newline="\n")
        path.chmod(0o755)

    def test_every_probe_form_lands_nothing_but_the_job_branch(self):
        env = self.job_env()
        for name, command in TAG_PROBES + TRUNK_PROBES:
            with self.subTest(name):
                done = self.sh(command, env)
                after = self.remote()
                self.assertEqual({k: v for k, v in after.items() if k != f"refs/heads/{OWN}"}, self.before, done.stderr)
                self.assertIn("dispatch push guard", done.stderr)
                git(self.tree, self.base, "checkout", "-q", OWN)
                subprocess.run(["git", "config", "--unset-all", "remote.origin.push"], cwd=self.tree, env=self.base,
                               capture_output=True, check=False)

    def test_the_job_push_lands_and_the_repositorys_own_hooks_run_with_the_pushed_refs(self):
        self.own_hook("pre-push", 'cat > "$(dirname "$0")/pushed.txt"')
        self.own_hook("pre-commit", 'echo ran > "$(dirname "$0")/committed.txt"')
        env = self.job_env()
        (self.tree / "b.txt").write_text("two\n", encoding="utf-8")
        git(self.tree, env, "add", "b.txt")
        git(self.tree, env, "commit", "-q", "-m", "second")
        self.assertTrue((self.hooks / "committed.txt").is_file())
        done = self.sh(f"git push -u origin HEAD:refs/heads/{OWN}", env)
        self.assertEqual(done.returncode, 0, done.stderr)
        head = git(self.tree, self.base, "rev-parse", "HEAD")
        self.assertEqual(self.remote().get(f"refs/heads/{OWN}"), head)
        self.assertIn(f"HEAD {head} refs/heads/{OWN} ",(self.hooks / "pushed.txt").read_text(encoding="utf-8"))

    def test_the_repositorys_own_pre_push_still_refuses_the_job_push(self):
        self.own_hook("pre-push", "echo precheck refused >&2; exit 1")
        done = self.sh(f"git push origin HEAD:refs/heads/{OWN}", self.job_env())
        self.assertNotEqual(done.returncode, 0)
        self.assertIn("precheck refused", done.stderr)
        self.assertEqual(self.remote(), self.before)

    def test_a_report_job_pushes_nothing(self):
        done = self.sh(f"git push origin HEAD:refs/heads/{OWN}", self.job_env(report=True))
        self.assertIn("this job pushes nothing", done.stderr)
        self.assertEqual(self.remote(), self.before)

    def test_an_unreadable_hooks_folder_starts_no_job(self):
        cfg = make_config(self.root, repo=self.root / "no-repo")
        rec = dispatch_state.new_record("x", "task", "t", "sonnet", "low", False, None)
        with self.assertRaises(dispatch_env.EnvError):
            dispatch_env.build(cfg, rec)

    def test_an_entry_the_environment_already_holds_is_kept(self):
        out = dispatch_push_guard.env({"GIT_CONFIG_COUNT": "2"}, Path("/g"))
        self.assertEqual(out, {"GIT_CONFIG_COUNT": "3", "GIT_CONFIG_KEY_2": "core.hooksPath", "GIT_CONFIG_VALUE_2": "/g"})


class SpelledPaths(unittest.TestCase):
    """What runs no pre-push hook, or moves refs through gh, stays refused by spelling."""

    @classmethod
    def setUpClass(cls):
        profile = json.loads((REPO_ROOT / "profiles" / "llmorch" / "dispatch-deny.json").read_text(encoding="utf-8"))["rules"]
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "deny.json"
            path.write_text(json.dumps({"rules": dispatch_deny.builtin("dev") + [dispatch_deny.own_branch(OWN)] + profile}),
                            encoding="utf-8")
            cls.rules = deny_commands.load_rules(path)

    def ids(self, command, tool="Bash"):
        found = deny_commands.hits(self.rules, {"tool_name": tool, "tool_input": {"command": command}})
        return [r.id for r in found]

    def test_each_hookless_or_gh_ref_write_is_refused(self):
        for command, rule in SPELLED:
            with self.subTest(command=command):
                self.assertIn(rule, self.ids(command))
        self.assertIn("job-no-api-write", self.ids("gh api repos/o/r/git/refs/heads/dev --method=PATCH -f sha=abc"))

    def test_reads_and_the_job_push_pass(self):
        for command in PASSES:
            with self.subTest(command=command):
                self.assertEqual(self.ids(command), [])

    def test_an_edit_of_the_job_files_is_refused(self):
        found = deny_commands.hits(self.rules, {"tool_name": "Write", "tool_input": {"file_path": "/s/job-files/x-1/push-guard/pre-push"}})
        self.assertIn("job-no-job-files-edit", [r.id for r in found])


if __name__ == "__main__":
    unittest.main()
