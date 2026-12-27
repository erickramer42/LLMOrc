"""dispatch.run_in (ADR-0184) through a fake wsl and a fake docker, and the job-side script against a local origin."""

import clean_env  # noqa: F401  # isort: skip
import json
import os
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

from tasks import dispatch_budget, dispatch_config, dispatch_iso, dispatch_job, dispatch_run, dispatch_state  # noqa: E402
from tasks.dispatch_config import DispatchError, Pool  # noqa: E402
from tasks.dispatch_env import Files  # noqa: E402
from tasks.dispatch_iso import IsoError, RunIn  # noqa: E402
from tasks.dispatch_unpushed import BODY_FILE  # noqa: E402
from tests.dispatch_fakes import FakeClient, FakeHub, completed, make_config, raw_pull, result, with_hooks  # noqa: E402
from tests.test_dispatch_unattended import Base  # noqa: E402

FAKE_WSL = '''
import json, os, sys
from pathlib import Path
here = Path(__file__).parent
args = sys.argv[1:]
step = next((a for a in ("prepare", "run", "push", "stop") if a in args), None)
data = sys.stdin.read() if step == "run" else ""
with open(here / "calls.jsonl", "a", encoding="utf-8") as f:
    f.write(json.dumps({"argv": args, "env": dict(os.environ), "stdin": data}) + "\\n")
if step == "prepare" and (here / "refuse").exists():
    sys.stderr.write("llmorc-job: /work holds uncommitted work of an earlier job\\n")
    sys.exit(3)
if step == "run":
    print(json.dumps({"type": "result", "total_cost_usd": 0.1, "usage": {"input_tokens": 7, "output_tokens": 3}}))
'''


def docker_block(secrets, **kw):
    return {"docker": {"wsl": "Ubuntu-26.04", "image": "llmorc-job:1", "secrets": secrets, **kw}}


class Parse(unittest.TestCase):
    def setUp(self):
        self.secrets = {"GH_TOKEN": str(Path(tempfile.gettempdir()) / "job-token")}

    def test_both_modes_take_their_defaults(self):
        got = dispatch_iso.parse(docker_block(self.secrets))
        self.assertEqual((got.mode, got.wsl, got.image, got.uid, got.root), ("docker", "Ubuntu-26.04", "llmorc-job:1", 1000, "/srv/llmorc/clones"))
        got = dispatch_iso.parse({"distro": {"wsl": "llmorc-job", "user": "job", "secrets": self.secrets}})
        self.assertEqual((got.mode, got.user, got.root), ("distro", "job", "/srv/llmorc/clones"))
        self.assertIsNone(dispatch_iso.parse({"docker": {"image": "llmorc-job:1", "secrets": self.secrets}}).wsl)
        self.assertIsNone(dispatch_iso.parse(None))

    def test_a_bad_block_is_refused_naming_the_shape(self):
        bad = (
            {**docker_block(self.secrets), "distro": {}},
            docker_block(self.secrets, mounts=["/mnt"]),
            docker_block({"OTHER": self.secrets["GH_TOKEN"]}),
            docker_block({"GH_TOKEN": "relative/token"}),
            docker_block({**self.secrets, "lower": self.secrets["GH_TOKEN"]}),
            docker_block(self.secrets, uid=0),
            docker_block(self.secrets, uid=True),
            docker_block(self.secrets, image="a b"),
            docker_block(self.secrets, root="clones"),
            docker_block(self.secrets, root="/srv/../mnt"),
            {"distro": {"user": "job", "secrets": self.secrets}},
            {"distro": {"wsl": "d", "user": "root", "secrets": self.secrets}},
            {"distro": {"wsl": "d", "user": "job", "image": "x", "secrets": self.secrets}},
            {"sandbox": {}},
        )
        for block in bad:
            with self.subTest(block=block), self.assertRaisesRegex(ValueError, "dispatch.run_in takes"):
                dispatch_iso.parse(block)

    def test_the_config_takes_the_block_and_names_the_project_for_a_bad_one(self):
        proj = mock.Mock(github="o/r", coordination=None, owner=None)
        proj.name = "demo"
        root = Path(tempfile.gettempdir())
        base = {"client": "agent", "settings_flag": "--settings", "worktree_root": "trees"}
        self.assertEqual(dispatch_config.parse({**base, "run_in": docker_block(self.secrets)}, proj, root, root).run_in.image, "llmorc-job:1")
        self.assertIsNone(dispatch_config.parse(base, proj, root, root).run_in)
        with self.assertRaisesRegex(DispatchError, "project 'demo': dispatch.run_in takes"):
            dispatch_config.parse({**base, "run_in": {"docker": {}}}, proj, root, root)


class Isolated(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        (self.root / "gh").write_text("job-token\n", encoding="utf-8")
        (self.root / "cc").write_text("client-token\n", encoding="utf-8")
        self.secrets = (("CLIENT_TOKEN", str(self.root / "cc")), ("GH_TOKEN", str(self.root / "gh")))
        self.tree = self.root / "trees" / "dispatch-pool.0"
        self.rec = {"item": "iso-spike", "round": 1, "branch": "dispatch/iso-spike", "model": "m", "effort": "low"}
        self.calls = []

    def cfg(self, mode="docker", wsl="Ubuntu-26.04"):
        run_in = (RunIn("docker", wsl, self.secrets, "/srv/llmorc/clones", image="llmorc-job:1") if mode == "docker"
                  else RunIn("distro", wsl, self.secrets, "/srv/llmorc/clones", user="job"))
        return make_config(self.root, run_in=run_in, mcp_flag="--mcp-config", warm_pool=Pool(1, ("build",)), client="C:/bin/agent.exe")

    def run_fake(self, code=0, err=""):
        def run(argv, *a, **kw):
            self.calls.append((argv, kw.get("env")))
            if argv[0] == "git":
                return completed("a" * 40 + "\n")
            return completed("", code, err)
        return run

    def command(self, cfg):
        return dispatch_job.argv(cfg, self.rec, Files(self.root / "settings.json", self.root / "mcp.json", self.root / "deny.json"))

    def test_docker_mounts_only_the_clone_and_passes_the_secrets_by_name(self):
        cfg = self.cfg()
        with mock.patch.dict("os.environ", {"GH_TOKEN": "owner-token", "LLMORCH_RECORDS_DIR": "X:/records", "WSLENV": "OWNER/u"}):
            job = dispatch_iso.start(cfg, self.rec, self.tree, self.command(cfg), self.run_fake())
        mkdir, prepare = [argv for argv, _ in self.calls if argv[0] != "git"]
        host = ["-d", "Ubuntu-26.04", "--cd", "/", "--exec"]
        self.assertEqual(mkdir[1:], [*host, "mkdir", "-p", "/srv/llmorc/clones/dispatch-pool.0"])
        self.assertEqual(prepare[-8:], ["llmorc-job:1", "llmorc-job", "prepare", "/work", "https://github.com/o/demo.git",
                                        "dispatch/iso-spike", "a" * 40, "build"])
        for argv in (prepare, job.argv):
            words = " ".join(argv)
            self.assertIn("--mount type=bind,src=/srv/llmorc/clones/dispatch-pool.0,dst=/work", words)
            self.assertEqual(words.count("--mount"), 1)
            self.assertNotIn("-v", argv)
            self.assertNotIn("docker.sock", words)
            self.assertNotIn("token", words)
            self.assertIn("--user 1000:1000 --cap-drop ALL --security-opt no-new-privileges", words)
            self.assertIn("-e CLIENT_TOKEN -e GH_TOKEN", words)
        self.assertEqual(job.argv[1:6], ["-d", "Ubuntu-26.04", "--cd", "/", "--exec"])
        run = job.argv[job.argv.index("llmorc-job:1"):]
        self.assertEqual(run[:5], ["llmorc-job:1", "llmorc-job", "run", "/work", "agent"])
        self.assertNotIn("--settings", run)
        self.assertNotIn("--mcp-config", run)
        self.assertNotIn(str(self.root / "settings.json"), run)
        self.assertIn("-i", job.argv)
        self.assertEqual(job.env["GH_TOKEN"], "job-token")
        self.assertEqual(job.env["CLIENT_TOKEN"], "client-token")
        self.assertEqual(job.env["WSLENV"], "CLIENT_TOKEN/u:GH_TOKEN/u")
        self.assertNotIn("LLMORCH_RECORDS_DIR", job.env)
        self.assertTrue(all(env == job.env for argv, env in self.calls if argv[0] != "git"))

    def test_the_fallback_distro_runs_as_its_user_with_no_docker(self):
        cfg = self.cfg("distro", "llmorc-job")
        job = dispatch_iso.start(cfg, self.rec, self.tree, self.command(cfg), self.run_fake())
        (prepare,) = [argv for argv, _ in self.calls if argv[0] != "git"]
        self.assertEqual(prepare[1:], ["-d", "llmorc-job", "-u", "job", "--cd", "/", "--exec", "llmorc-job", "prepare",
                                       "/srv/llmorc/clones/dispatch-pool.0", "https://github.com/o/demo.git", "dispatch/iso-spike",
                                       "a" * 40, "build"])
        self.assertEqual(job.argv[1:12], ["-d", "llmorc-job", "-u", "job", "--cd", "/", "--exec", "llmorc-job", "run",
                                          "/srv/llmorc/clones/dispatch-pool.0", "agent"])
        self.assertNotIn("docker", job.argv)

    def test_docker_off_windows_has_no_wsl_and_no_wslenv(self):
        cfg = self.cfg(wsl=None)
        job = dispatch_iso.start(cfg, self.rec, self.tree, self.command(cfg), self.run_fake())
        self.assertEqual(Path(job.argv[0]).stem, "docker")
        self.assertNotIn("WSLENV", job.env)
        mkdir = [argv for argv, _ in self.calls if argv[0] != "git"][0]
        self.assertEqual([Path(mkdir[0]).stem, *mkdir[1:]], ["mkdir", "-p", "/srv/llmorc/clones/dispatch-pool.0"])

    def test_a_missing_secret_or_a_refused_prepare_blocks_the_job_before_the_client(self):
        cfg = self.cfg()
        started = []
        files = Files(self.root / "s.json", None, self.root / "d.json")

        def client(run):
            iso = dispatch_iso.Isolate(cfg, self.rec, self.tree, lambda *a, **k: started.append(a), lambda proc: None, run)
            return dispatch_job.run_client(cfg, self.rec, "dispatch1", self.tree, "go", self.root / "log" / "x.log", files,
                                           run=run, poll_s=0.01, **iso.client_args())
        with self.assertRaisesRegex(IsoError, "uncommitted work"):
            client(self.run_fake(3, "llmorc-job: /work holds uncommitted work of an earlier job"))
        (self.root / "gh").unlink()
        with self.assertRaisesRegex(IsoError, "the GH_TOKEN file .* cannot be read"):
            client(self.run_fake())
        (self.root / "gh").write_text("  \n", encoding="utf-8")
        with self.assertRaisesRegex(IsoError, "is empty"):
            dispatch_iso.read_secrets(cfg.run_in)
        self.assertEqual(started, [])

    def test_push_and_stop_go_through_the_clone(self):
        for mode, stop in (("docker", ["docker", "kill", "llmorc-demo-iso-spike-1"]),
                           ("distro", ["llmorc-job", "stop", "/srv/llmorc/clones/dispatch-pool.0"])):
            with self.subTest(mode=mode):
                self.calls.clear()
                cfg = self.cfg(mode)
                job = dispatch_iso.Job(["wsl.exe"], {"GH_TOKEN": "job-token"}, dispatch_iso.clone_dir(cfg.run_in, self.tree),
                                       "llmorc-demo-iso-spike-1")
                self.assertTrue(dispatch_iso.push(cfg, job, "dispatch/iso-spike", self.run_fake()))
                self.assertEqual(self.calls[-1][0][-3:], ["push", job.clone if mode == "distro" else "/work", "dispatch/iso-spike"])
                if mode == "docker":
                    self.assertIn("llmorc-demo-iso-spike-1-push", self.calls[-1][0])
                killed = []
                dispatch_iso.killer(cfg, job, killed.append, self.run_fake())("proc")
                self.assertEqual(self.calls[-1][0][-len(stop):], stop)
                self.assertEqual(killed, ["proc"])
                self.assertFalse(dispatch_iso.push(cfg, job, "dispatch/iso-spike", self.run_fake(1)))

    def test_an_isolate_with_no_started_job_pushes_nothing_and_kills_as_the_runner(self):
        killed = []
        iso = dispatch_iso.Isolate(self.cfg(), self.rec, self.tree, None, killed.append, self.run_fake())
        self.assertFalse(iso.push())
        iso.kill("proc")
        self.assertEqual((killed, self.calls), (["proc"], []))

    def test_a_client_runs_through_a_fake_wsl_with_only_the_job_credentials(self):
        fake = self.root / "fake" / "wsl.py"
        fake.parent.mkdir()
        fake.write_text(FAKE_WSL, encoding="utf-8")
        self.tree.mkdir(parents=True)
        cfg = self.cfg()
        files = Files(self.root / "s.json", None, self.root / "d.json")

        def run(argv, *a, **kw):
            return completed("b" * 40 + "\n") if argv[0] == "git" else subprocess.run(argv, *a, **kw)
        with mock.patch.object(dispatch_iso, "WSL", (sys.executable, str(fake))), \
                mock.patch.dict("os.environ", {"GH_TOKEN": "owner-token", "LLMORCH_RECORDS_DIR": "X:/records"}):
            iso = dispatch_iso.Isolate(cfg, self.rec, self.tree, subprocess.Popen, dispatch_budget.kill_tree, run)
            out = dispatch_job.run_client(cfg, self.rec, "dispatch1", self.tree, "the brief", self.root / "log" / "x.log", files,
                                          run=run, poll_s=0.01, **iso.client_args())
        calls = [json.loads(line) for line in (fake.parent / "calls.jsonl").read_text(encoding="utf-8").splitlines()]
        self.assertEqual([c["argv"][c["argv"].index("llmorc-job:1") + 2] for c in calls if "llmorc-job:1" in c["argv"]], ["prepare", "run"])
        ran = calls[-1]
        self.assertEqual(ran["stdin"], "the brief")
        self.assertEqual(ran["env"]["GH_TOKEN"], "job-token")
        self.assertNotIn("LLMORCH_RECORDS_DIR", ran["env"])
        self.assertNotIn("owner-token", json.dumps(calls))
        self.assertEqual((out.code, out.stop), (0, None))
        self.assertIn('"type": "result"', (self.root / "log" / "x.log").read_text(encoding="utf-8"))
        (fake.parent / "refuse").touch()
        with mock.patch.object(dispatch_iso, "WSL", (sys.executable, str(fake))), \
                self.assertRaisesRegex(IsoError, "exit 3.*uncommitted work"):
            dispatch_job.run_client(cfg, self.rec, "dispatch1", self.tree, "the brief", self.root / "log" / "y.log", files,
                                    run=run, poll_s=0.01, **iso.client_args())


HOST, CLONE = "a" * 40, "c" * 40
NOTHING = "Nothing needed changing."


class CloneEnds(Base):
    """A job's end under run_in reads its clone, as the host tree stays at the job's start: work the clone holds and origin's
    branch lacks blocks the job naming the clone, where the clean host tree alone would end it as done with no change."""

    def go(self, state, ancestor=False, body=""):
        (self.root / "gh").write_text("job-token\n", encoding="utf-8")
        cfg = self.cfg._replace(run_in=RunIn("docker", "Ubuntu-26.04", (("GH_TOKEN", str(self.root / "gh")),), "/srv/llmorc/clones",
                                             image="llmorc-job:1"))
        cfg.repo.mkdir(parents=True, exist_ok=True)
        self.calls = []

        def run(args, *a, **kw):
            self.calls.append(args)
            if args[0] != "git":
                return completed(state if "state" in args else body if "body" in args else "")
            if "add" in args:
                Path(args[args.index("add") + 3]).mkdir(parents=True, exist_ok=True)
            if args[3:] == ["rev-parse", "HEAD"]:
                return completed(HOST + "\n")
            if "merge-base" in args:
                return completed("", 0 if ancestor else 1)
            return completed("0\n" if "rev-list" in args else "")
        rec = dispatch_state.new_record("x", "task", "do x", "sonnet", "high", False, None)
        rec["lane"] = "dispatch1"
        with mock.patch("tasks.dispatch_job.footer", return_value="You are dispatch1.\n\nTask: x"), \
                mock.patch("tasks.dispatch_budget.kill_tree", lambda p: None), mock.patch("tasks.dispatch_env.guard"), \
                mock.patch("tasks.dispatch_run._pushed", return_value=None):
            return dispatch_run.run_job(cfg, mock.Mock(profile=None), rec, FakeHub(raw_pull(branch="dispatch/other")), self.notify,
                                        run=with_hooks(run, cfg.repo / "hooks"),
                                        popen=lambda *a, **k: FakeClient([{**result(), "result": NOTHING}]), fill=lambda: None)

    def removed(self):
        return any(c[0] == "git" and "worktree" in c and "remove" in c for c in self.calls)

    def test_a_commit_left_unpushed_in_the_clone_blocks_the_job_naming_the_clone(self):
        out = self.go(f"{CLONE}\n")
        self.assertEqual(out["state"], "blocked")
        self.assertIn("the job's clone /srv/llmorc/clones/", out["note"])
        self.assertIn(f"in Ubuntu-26.04 holds commit {CLONE[:7]}, which origin's branch lacks", out["note"])
        self.assertFalse(self.removed())
        self.assertTrue(any("state" in c for c in self.calls if c[0] != "git"))

    def test_uncommitted_work_or_an_unreadable_clone_blocks_it_too(self):
        for name, state, said in (("a changed path", f"{HOST}\n M src/a.py\n", "uncommitted work in 1 path(s) (src/a.py)"),
                                  ("no state", "", "could not be read (no HEAD): look there")):
            with self.subTest(name):
                out = self.go(state, ancestor=True)
                self.assertEqual(out["state"], "blocked")
                self.assertIn(said, out["note"])
                self.assertFalse(self.removed())

    def test_a_clone_with_nothing_left_ends_as_no_change_with_its_body_file_brought_over(self):
        out = self.go(f"{HOST}\n?? {BODY_FILE}\n", ancestor=True, body="the body\n")
        self.assertEqual((out["state"], out["note"]), ("done", f"no change: {NOTHING}"))
        self.assertEqual((Path(out["worktree"]) / BODY_FILE).read_text(encoding="utf-8"), "the body\n")
        self.assertTrue(self.removed())


@unittest.skipUnless(shutil.which("sh") and shutil.which("git"), "needs sh and git")
class JobScript(unittest.TestCase):
    """deploy/llmorc-job.sh against a local origin: the clone made and moved, cleaned but for its build folders, refused with
    uncommitted work, and pushed."""

    def git(self, cwd, *args):
        return subprocess.run(["git", "-C", str(cwd), *args], capture_output=True, text=True, check=True).stdout.strip()

    def step(self, *args):
        env = {**os.environ, "MSYS_NO_PATHCONV": "1"}  # trap: Git Bash turns the script's "/build/" into a Windows path
        return subprocess.run(["sh", str(REPO_ROOT / "deploy" / "llmorc-job.sh"), *args], capture_output=True, text=True, check=False,
                              env=env)

    def test_prepare_push_and_the_refusal(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            seed, origin, clone = root / "seed", root / "origin.git", (root / "clones" / "dispatch-pool.0").as_posix()
            subprocess.run(["git", "init", "-q", "-b", "dev", str(seed)], check=True)
            for key, value in (("user.name", "t"), ("user.email", "t@example.com")):
                self.git(seed, "config", key, value)
            (seed / "a.txt").write_text("a\n", encoding="utf-8")
            self.git(seed, "add", "a.txt")
            self.git(seed, "commit", "-q", "-m", "a")
            sha = self.git(seed, "rev-parse", "HEAD")
            subprocess.run(["git", "clone", "-q", "--bare", str(seed), str(origin)], check=True)
            url = origin.as_posix()
            self.assertEqual(self.step("prepare", clone, url, "dispatch/x", sha, "build").returncode, 0)
            self.assertEqual((self.git(clone, "rev-parse", "--abbrev-ref", "HEAD"), self.git(clone, "rev-parse", "HEAD")), ("dispatch/x", sha))
            Path(clone, "build").mkdir()
            Path(clone, "build", "kept.o").write_text("o", encoding="utf-8")
            Path(clone, "junk.txt").write_text("j", encoding="utf-8")
            self.assertEqual(self.step("prepare", clone, url, "dispatch/y", sha, "build").returncode, 0)
            self.assertTrue(Path(clone, "build", "kept.o").exists())
            self.assertFalse(Path(clone, "junk.txt").exists())
            Path(clone, "a.txt").write_text("changed\n", encoding="utf-8")
            refused = self.step("prepare", clone, url, "dispatch/z", sha, "build")
            self.assertEqual(refused.returncode, 3)
            self.assertIn("uncommitted work", refused.stderr)
            self.assertEqual(self.git(clone, "rev-parse", "--abbrev-ref", "HEAD"), "dispatch/y")
            for key, value in (("user.name", "t"), ("user.email", "t@example.com")):
                self.git(clone, "config", key, value)
            self.git(clone, "commit", "-q", "-am", "b")
            self.assertEqual(self.step("push", clone, "dispatch/y").returncode, 0)
            self.assertEqual(self.git(origin, "rev-parse", "dispatch/y"), self.git(clone, "rev-parse", "HEAD"))
            Path(clone, ".dispatch-body.md").write_text("the body\n", encoding="utf-8")
            state = self.step("state", clone)
            self.assertEqual(state.returncode, 0)
            self.assertEqual(state.stdout.splitlines()[0], self.git(clone, "rev-parse", "HEAD"))
            self.assertIn("?? .dispatch-body.md", state.stdout.splitlines()[1:])
            self.assertEqual(self.step("body", clone, ".dispatch-body.md").stdout, "the body\n")
            self.assertEqual((self.step("body", clone, "absent.md").returncode, self.step("body", clone, "absent.md").stdout), (0, ""))
            self.assertEqual(self.step("prepare", clone, url, "dispatch/w", "f" * 40).returncode, 4)


if __name__ == "__main__":
    unittest.main()
