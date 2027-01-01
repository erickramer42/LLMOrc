"""Real git pushes from a linked worktree through the precheck hook and the push guard, whose children git init a scratch folder."""

import clean_env  # noqa: F401  # isort: skip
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

from agent_tools import precheck_hook  # noqa: E402
from tasks import dispatch_push_guard  # noqa: E402

SH = shutil.which("sh")
BRANCH = "dispatch/x"
STAND_IN = """import os, subprocess, sys
from pathlib import Path
scratch = Path(os.environ["STAND_IN_ROOT"]) / "precheck"
scratch.mkdir(parents=True, exist_ok=True)
subprocess.run(["git", "init", "-q"], cwd=scratch, check=False)
subprocess.run(["git", "config", "user.name", "stand-in"], cwd=scratch, check=False)
(scratch / "seen.txt").write_text(os.environ.get("GIT_DIR", ""), encoding="utf-8")
sys.exit(0)
"""
GATE = """scratch="$STAND_IN_ROOT/{name}"
mkdir -p "$scratch" && cd "$scratch" || exit 1
git init -q
git config user.name stand-in
printf %s "$GIT_DIR" > seen.txt
"""


def git(cwd, env, *args):
    return subprocess.run(["git", *args], cwd=cwd, env=env, capture_output=True, text=True, check=True).stdout.strip()


@unittest.skipUnless(SH and shutil.which("git"), "needs git and sh")
class HookEnv(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        cfg = self.root / "gitconfig"
        cfg.write_text("[user]\n\tname = t\n\temail = t@example.invalid\n[init]\n\tdefaultBranch = dev\n", encoding="utf-8")
        self.env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
        self.env.update(GIT_CONFIG_GLOBAL=str(cfg), GIT_CONFIG_NOSYSTEM="1", GIT_TERMINAL_PROMPT="0",
                        STAND_IN_ROOT=str(self.root / "scratch"), LLMORC_DIR=self.fake_llmorc().as_posix())
        seed = self.root / "seed"
        seed.mkdir()
        git(seed, self.env, "init", "-q", "-b", "dev")
        (seed / "a.txt").write_text("one\n", encoding="utf-8")
        git(seed, self.env, "add", "a.txt")
        git(seed, self.env, "commit", "-q", "-m", "first")
        git(self.root, self.env, "clone", "-q", "--bare", "seed", "remote.git")
        git(self.root, self.env, "clone", "-q", "remote.git", "repo")
        self.repo = self.root / "repo"
        git(self.repo, self.env, "worktree", "add", "-q", "-b", BRANCH, "../wt", "origin/dev")
        self.tree = self.root / "wt"
        (self.tree / "b.txt").write_text("two\n", encoding="utf-8")
        git(self.tree, self.env, "add", "b.txt")
        git(self.tree, self.env, "commit", "-q", "-m", "second")
        self.hooks = Path(git(self.repo, self.env, "rev-parse", "--path-format=absolute", "--git-path", "hooks"))
        precheck_hook.install_hook(str(self.repo), "proj", True, root=(self.root / "llmorc").as_posix())

    def fake_llmorc(self) -> Path:
        """An llmOrchestrator checkout whose precheck is the suite stand-in; the hook takes it from LLMORC_DIR."""
        tools = self.root / "llmorc" / "agent_tools"
        tools.mkdir(parents=True)
        for name in ("__init__.py", "precheck.py", "precheck_hook.py"):
            (tools / name).write_text("", encoding="utf-8")
        (tools / "__main__.py").write_text(STAND_IN, encoding="utf-8")
        return tools.parent

    def shared_config(self) -> bytes:
        return (self.repo / ".git" / "config").read_bytes()

    def push(self, *options):
        before = self.shared_config()
        done = subprocess.run(["git", *options, "push", "-q", "origin", f"HEAD:refs/heads/{BRANCH}"], cwd=self.tree,
                              env=self.env, capture_output=True, text=True)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(self.shared_config(), before)
        head = git(self.tree, self.env, "rev-parse", "HEAD")
        self.assertEqual(git(self.root / "remote.git", self.env, "rev-parse", f"refs/heads/{BRANCH}"), head)
        self.assertEqual(git(self.tree, self.env, "rev-parse", "--is-bare-repository"), "false")

    def ran(self, *names):
        for name in names:
            scratch = self.root / "scratch" / name
            self.assertEqual((scratch / "seen.txt").read_text(encoding="utf-8"), "", name)
            self.assertEqual(git(scratch, self.env, "config", "--local", "user.name"), "stand-in", name)

    def test_the_precheck_hook_under_a_hooks_path_passed_by_git_c(self):
        """The runner's own pushes (dispatch_batch_run, dispatch_relay) name the guard folder with git -c, which git
        hands the hook as GIT_CONFIG_PARAMETERS: git's push still runs that folder's hook and lands."""
        self.push("-c", f"core.hooksPath={self.hooks.as_posix()}")
        self.ran("precheck")

    def test_the_push_guard_gates_and_the_chained_precheck_hook(self):
        folder = self.root / "guard"
        dispatch_push_guard.write(folder, BRANCH, self.hooks)
        dispatch_push_guard.install(self.repo, self.tree, folder)
        for name in (dispatch_push_guard.GATE, dispatch_push_guard.TABLE_GATE):
            (folder / name).write_text(GATE.format(name=name), encoding="utf-8", newline="\n")
        self.push()
        self.ran("precheck", dispatch_push_guard.GATE, dispatch_push_guard.TABLE_GATE)


if __name__ == "__main__":
    unittest.main()
