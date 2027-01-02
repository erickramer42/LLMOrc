"""dispatch.run_in (ADR-0184) through a fake wsl and a fake docker, and the job-side script against a local origin."""

import clean_env  # noqa: F401  # isort: skip
import contextlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from tasks import (  # noqa: E402
    dispatch_budget,
    dispatch_clone_aids,
    dispatch_config,
    dispatch_env,
    dispatch_iso,
    dispatch_job,
    dispatch_run,
    dispatch_state,
)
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
step = next((a for a in ("prepare", "run", "have", "request", "stop") if a in args), None)
data = sys.stdin.read() if step in ("run", "prepare") else ""
with open(here / "calls.jsonl", "a", encoding="utf-8") as f:
    f.write(json.dumps({"argv": args, "env": dict(os.environ), "stdin": data}) + "\\n")
if step == "prepare" and (here / "refuse").exists():
    sys.stderr.write("llmorc-job: /work holds uncommitted work of an earlier job\\n")
    sys.exit(3)
if step == "run":
    print(json.dumps({"type": "assistant", "message": {"id": "m1", "model": "m-opus-5", "content": [], "usage": {"input_tokens": 7, "output_tokens": 3}}}))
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
        self.assertEqual((got.max_bundle_mb, got.inputs, got.max_inputs_mb), (dispatch_iso.BUNDLE_MB, (), dispatch_iso.INPUTS_MB))
        listed = dispatch_iso.parse({"distro": {"wsl": "d", "user": "job", "inputs": ["X:/records", "Y:/data"], "max_inputs_mb": 2}})
        self.assertEqual((listed.inputs, listed.max_inputs_mb), (("X:/records", "Y:/data"), 2))

    def test_no_secret_is_needed_and_a_project_may_still_name_one(self):
        for block in ({"docker": {"wsl": "d", "image": "i"}}, docker_block({}), {"distro": {"wsl": "d", "user": "job"}}):
            with self.subTest(block=block):
                self.assertEqual(dispatch_iso.parse(block).secrets, ())
        named = dispatch_iso.parse(docker_block({"OTHER": self.secrets["GH_TOKEN"]}, max_bundle_mb=8))
        self.assertEqual((named.secrets, named.max_bundle_mb), ((("OTHER", self.secrets["GH_TOKEN"]),), 8))
        self.assertEqual(dispatch_iso.environ(dispatch_iso.parse({"docker": {"wsl": "d", "image": "i"}}), {}, {"PATH": "p", "WSLENV": "x"}),
                         {"PATH": "p"})

    def test_a_bad_block_is_refused_naming_the_shape(self):
        bad = (
            {**docker_block(self.secrets), "distro": {}},
            docker_block(self.secrets, mounts=["/mnt"]),
            docker_block(["GH_TOKEN"]),
            docker_block(self.secrets, max_bundle_mb=0),
            docker_block(self.secrets, max_bundle_mb=True),
            docker_block(self.secrets, max_inputs_mb=0),
            docker_block(self.secrets, inputs="X:/records"),
            docker_block(self.secrets, inputs=["records"]),
            docker_block(self.secrets, inputs=["X:/a/records", "Y:/Records"]),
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

    def test_a_rerun_command_the_linux_clone_cannot_run_is_refused_at_the_load_only_under_run_in(self):
        proj = mock.Mock(github="o/r", coordination=None, owner=None)
        proj.name = "demo"
        root = Path(tempfile.gettempdir())
        base = {"client": "agent", "settings_flag": "--settings", "worktree_root": "trees"}
        runs_in = docker_block(self.secrets)
        for command, refused in ((["python", "-m", "unittest"], False), (["python3", "-m", "unittest"], False),
                                 (["sh", "tests/run.sh"], False), (["./run_tests.sh"], False),
                                 (["python.exe", "-m", "unittest"], True), (["C:/Python/python", "-m", "unittest"], True),
                                 ([".venv\\Scripts\\python", "-m", "unittest"], True), (["py", "-3", "-m", "unittest"], True),
                                 (["pwsh", "-File", "t.ps1"], True), (["run_tests.BAT"], True), ([".venv/Scripts/python.exe"], True)):
            with self.subTest(command=command):
                entry = {**base, "rerun": command}
                self.assertEqual(dispatch_config.parse(entry, proj, root, root).rerun, tuple(command))
                if refused:
                    with self.assertRaisesRegex(DispatchError, "project 'demo': dispatch.rerun runs in the job's Linux clone"):
                        dispatch_config.parse({**entry, "run_in": runs_in}, proj, root, root)
                else:
                    self.assertEqual(dispatch_config.parse({**entry, "run_in": runs_in}, proj, root, root).rerun, tuple(command))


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
            self.calls.append((argv, kw.get("env"), kw.get("input")))
            if argv[0] == "git" and "config" in argv:
                return completed("Owner\n" if "user.name" in argv else "owner@example.com\n")
            if argv[0] == "git" and "bundle" in argv:
                return completed("BUNDLE")
            if argv[0] == "git":
                return completed("a" * 40 + "\n")
            return completed("", code, err)
        return run

    def command(self, cfg):
        return dispatch_job.argv(cfg, self.rec, Files(self.root / "settings.json", self.root / "mcp.json", self.root / "deny.json"))

    def non_git(self):
        return [call for call in self.calls if call[0][0] != "git"]

    def test_docker_mounts_only_the_clone_and_passes_the_secrets_by_name(self):
        cfg = self.cfg()
        with mock.patch.dict("os.environ", {"GH_TOKEN": "owner-token", "LLMORCH_RECORDS_DIR": "X:/records", "WSLENV": "OWNER/u"}):
            job = dispatch_iso.start(cfg, self.rec, self.tree, self.command(cfg), self.run_fake())
        (mkdir, _, _), (have, _, _), (prepare, _, bundle) = self.non_git()
        host = ["-d", "Ubuntu-26.04", "--cd", "/", "--exec"]
        self.assertEqual(mkdir[1:], [*host, "mkdir", "-p", "/srv/llmorc/clones/dispatch-pool.0"])
        self.assertEqual(have[-5:], ["llmorc-job", "have", "/work", "a" * 40, "a" * 40])
        self.assertEqual(prepare[prepare.index("prepare"):], ["prepare", "/work", "dispatch/iso-spike", "a" * 40, "refs/remotes/origin/main", "a" * 40,
                                                              "Owner", "owner@example.com", "build"])
        self.assertNotIn("github.com", " ".join(prepare))
        self.assertIn("-i", prepare)
        self.assertEqual(bundle, b"BUNDLE")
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
        self.assertTrue(all(env == job.env for _, env, _ in self.non_git()))

    def test_an_armed_jobs_aids_are_written_in_the_clone_with_no_mount_secret_or_network_more_and_a_failed_write_drops_them(self):
        self.rec.update(multi_read=True, light_start=True)
        for mode, top, code in (("docker", "/work", 0), ("distro", "/srv/llmorc/clones/dispatch-pool.0", 0), ("docker", "/work", 1)):
            with self.subTest(mode=mode, code=code):
                self.calls.clear()
                cfg = self.cfg(mode)
                plain, aid = self.run_fake(), self.run_fake(code, "no room")
                run = lambda argv, *a, aid=aid, plain=plain, **kw: (aid if "inside" in argv else plain)(argv, *a, **kw)  # noqa: E731
                with contextlib.redirect_stderr(io.StringIO()) as err:
                    job = dispatch_iso.start(cfg, self.rec, self.tree, self.command(cfg), run)
                prepare, (aids, env, script) = self.non_git()[-2][0], self.non_git()[-1]
                step = aids[aids.index("inside"):]
                self.assertEqual(step[:3], ["inside", top, str(dispatch_clone_aids.WRITE_S)])
                self.assertEqual(env, job.env)
                self.assertIn(dispatch_clone_aids.FOLDER, script.decode("utf-8"))
                self.assertEqual([w for w in aids[:aids.index("inside")] if w != f"{job.name}-aids"],
                                 [w for w in prepare[:prepare.index("prepare")] if w != f"{job.name}-prepare"])
                self.assertEqual(job.argv[-2:] == ["--settings", f"{top}/{dispatch_clone_aids.SETTINGS}"], code == 0)
                self.assertEqual("were not written" in err.getvalue(), code != 0)

    def test_the_fallback_distro_runs_as_its_user_with_no_docker(self):
        cfg = self.cfg("distro", "llmorc-job")
        job = dispatch_iso.start(cfg, self.rec, self.tree, self.command(cfg), self.run_fake())
        (have, _, _), (prepare, _, _) = self.non_git()
        self.assertEqual(have[1:], ["-d", "llmorc-job", "-u", "job", "--cd", "/", "--exec", "llmorc-job", "have",
                                    "/srv/llmorc/clones/dispatch-pool.0", "a" * 40, "a" * 40])
        self.assertEqual(prepare[1:], ["-d", "llmorc-job", "-u", "job", "--cd", "/", "--exec", "llmorc-job", "prepare",
                                       "/srv/llmorc/clones/dispatch-pool.0", "dispatch/iso-spike", "a" * 40, "refs/remotes/origin/main",
                                       "a" * 40, "Owner", "owner@example.com", "build"])
        self.assertEqual(job.argv[1:12], ["-d", "llmorc-job", "-u", "job", "--cd", "/", "--exec", "llmorc-job", "run",
                                          "/srv/llmorc/clones/dispatch-pool.0", "agent"])
        self.assertNotIn("docker", job.argv)

    def test_docker_off_windows_has_no_wsl_and_no_wslenv(self):
        cfg = self.cfg(wsl=None)
        job = dispatch_iso.start(cfg, self.rec, self.tree, self.command(cfg), self.run_fake())
        self.assertEqual(Path(job.argv[0]).stem, "docker")
        self.assertNotIn("WSLENV", job.env)
        mkdir = self.non_git()[0][0]
        self.assertEqual([Path(mkdir[0]).stem, *mkdir[1:]], ["mkdir", "-p", "/srv/llmorc/clones/dispatch-pool.0"])

    def test_a_clone_that_holds_the_head_and_the_trunk_gets_no_bundle_and_one_that_lags_gets_the_difference(self):
        cfg = self.cfg("distro", "llmorc-job")
        inner = self.run_fake()

        def run(argv, *a, **kw):
            if argv[0] != "git" and "have" in argv:
                return completed(self.have)
            return inner(argv, *a, **kw)
        for self.have, bundled, edge in (("c" * 40 + "\nyes\nyes\n", False, None), ("c" * 40 + "\nyes\nno\n", True, "^" + "c" * 40),
                                         ("c" * 40 + "\nno\nyes\n", True, "^" + "c" * 40), ("\nno\nno\n", True, None)):
            with self.subTest(have=self.have):
                self.calls.clear()
                dispatch_iso.start(cfg, self.rec, self.tree, self.command(cfg), run)
                made = [argv for argv, _, _ in self.calls if argv[0] == "git" and "bundle" in argv]
                self.assertEqual(bool(made), bundled)
                self.assertEqual(bool(made) and made[0][6:8], bool(made) and ["HEAD", "refs/remotes/origin/main"])
                self.assertEqual(bool(made) and made[0][-1].startswith("^") and made[0][-1], edge or False)
                self.assertEqual(self.non_git()[-1][2], b"BUNDLE" if bundled else b"")

    def test_a_host_without_a_git_name_and_email_or_an_origin_trunk_starts_no_job(self):
        cfg = self.cfg("distro", "llmorc-job")
        inner = self.run_fake()
        for word, said in (("config", "user.name and user.email are not both set"), ("refs/remotes/origin/main^{commit}", "has no origin/main")):
            with self.subTest(said):
                self.calls.clear()
                run = lambda argv, *a, w=word, **kw: completed("", 1) if argv[0] == "git" and w in argv else inner(argv, *a, **kw)  # noqa: E731
                with self.assertRaisesRegex(IsoError, said):
                    dispatch_iso.start(cfg, self.rec, self.tree, self.command(cfg), run)
                self.assertEqual(self.non_git(), [])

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

    def test_stop_goes_through_the_clone_and_the_job_has_no_push_step(self):
        for mode, stop in (("docker", ["docker", "kill", "llmorc-demo-iso-spike-1"]),
                           ("distro", ["llmorc-job", "stop", "/srv/llmorc/clones/dispatch-pool.0"])):
            with self.subTest(mode=mode):
                self.calls.clear()
                cfg = self.cfg(mode)
                job = dispatch_iso.Job(["wsl.exe"], {"GH_TOKEN": "job-token"}, dispatch_iso.clone_dir(cfg.run_in, self.tree),
                                       "llmorc-demo-iso-spike-1")
                killed = []
                dispatch_iso.killer(cfg, job, killed.append, self.run_fake())("proc")
                self.assertEqual(self.calls[-1][0][-len(stop):], stop)
                self.assertEqual(killed, ["proc"])
        self.assertFalse(hasattr(dispatch_iso, "push"))
        self.assertNotIn("push)", (REPO_ROOT / "deploy" / "llmorc-job.sh").read_text(encoding="utf-8"))
        self.assertNotIn("origin", (REPO_ROOT / "deploy" / "llmorc-job.sh").read_text(encoding="utf-8").replace("origin's", ""))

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
        steps = [c["argv"][c["argv"].index("llmorc-job:1") + 2] for c in calls if "llmorc-job:1" in c["argv"]]
        self.assertEqual([s for s in steps if s != "request"], ["have", "prepare", "run"])
        ran = next(c for c in calls if "llmorc-job:1" in c["argv"] and c["argv"][c["argv"].index("llmorc-job:1") + 2] == "run")
        self.assertEqual(ran["stdin"], "the brief")
        self.assertEqual(ran["env"]["GH_TOKEN"], "job-token")
        self.assertNotIn("LLMORCH_RECORDS_DIR", ran["env"])
        self.assertNotIn("owner-token", json.dumps(calls))
        self.assertEqual((out.code, out.stop), (0, None))
        self.assertIn('"type": "result"', (self.root / "log" / "x.log").read_text(encoding="utf-8"))
        ledger = [json.loads(line) for line in (self.root / "log" / "x.usage.jsonl").read_text(encoding="utf-8").splitlines()]
        self.assertEqual([(m["id"], m["model"], m["usage"]["output_tokens"]) for m in ledger], [("m1", "m-opus-5", 3)])
        self.assertEqual(out.ledger_error, "")
        (fake.parent / "refuse").touch()
        with mock.patch.object(dispatch_iso, "WSL", (sys.executable, str(fake))), \
                self.assertRaisesRegex(IsoError, "exit 3.*uncommitted work"):
            dispatch_job.run_client(cfg, self.rec, "dispatch1", self.tree, "the brief", self.root / "log" / "y.log", files,
                                    run=run, poll_s=0.01, **iso.client_args())


HOST, CLONE = "a" * 40, "c" * 40
TRUNK = "refs/remotes/origin/dev"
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
            if "config" in args:
                return completed("Owner\n" if "user.name" in args else "owner@example.com\n")
            if "bundle" in args:
                return completed("BUNDLE")
            if "add" in args:
                Path(args[args.index("add") + 3]).mkdir(parents=True, exist_ok=True)
            if args[3:] == ["rev-parse", "HEAD"] or args[-1].startswith("refs/remotes/origin/"):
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
        self.assertIn("the runner did not take it: nothing new on the job's branch", out["note"])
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
    """deploy/llmorc-job.sh against a local repository: the clone made from a bundle with no remote and the owner's identity,
    moved, cleaned but for its build folders, refused with uncommitted work, its commits read out as a bundle, and its requests
    asked and answered."""

    def git(self, cwd, *args):
        return subprocess.run(["git", "-C", str(cwd), *args], capture_output=True, text=True, check=True).stdout.strip()

    def step(self, *args, data=None, wait=None):
        env = {**os.environ, "MSYS_NO_PATHCONV": "1"}  # trap: Git Bash turns the script's "/build/" into a Windows path
        if wait is not None:
            env["LLMORC_ASK_WAIT_S"] = str(wait)
        return subprocess.run(["sh", str(REPO_ROOT / "deploy" / "llmorc-job.sh"), *args], capture_output=True, check=False, env=env,
                              input=data if data is not None else b"")

    def text(self, out):
        return out.stdout.decode("utf-8")

    def test_prepare_from_a_bundle_the_bundle_out_the_refusals_and_the_requests(self):
        with mock.patch.dict(os.environ, clean_env.GIT_WITHOUT_BACKGROUND_WORK), tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            root = Path(tmp)
            seed, clone = root / "seed", (root / "clones" / "dispatch-pool.0").as_posix()
            subprocess.run(["git", "init", "-q", "-b", "dev", str(seed)], check=True)
            for key, value in (("user.name", "Owner"), ("user.email", "owner@example.com")):
                self.git(seed, "config", key, value)
            (seed / "a.txt").write_text("a\n", encoding="utf-8")
            self.git(seed, "add", "a.txt")
            self.git(seed, "commit", "-q", "-m", "a")
            sha = self.git(seed, "rev-parse", "HEAD")
            bundle = subprocess.run(["git", "-C", str(seed), "bundle", "create", "-", "HEAD"], capture_output=True, check=True).stdout
            self.assertEqual(self.text(self.step("have", clone, sha)), "\nno\n")
            self.assertEqual(self.step("prepare", clone, "dispatch/x", sha, TRUNK, sha, "Owner", "owner@example.com", "build", data=bundle).returncode, 0)
            self.assertEqual((self.git(clone, "rev-parse", "--abbrev-ref", "HEAD"), self.git(clone, "rev-parse", "HEAD")), ("dispatch/x", sha))
            self.assertEqual(self.git(clone, "rev-parse", TRUNK), sha)
            self.assertEqual((self.git(clone, "config", "user.name"), self.git(clone, "config", "user.email")), ("Owner", "owner@example.com"))
            self.assertEqual(self.git(clone, "remote"), "")
            self.assertEqual(self.text(self.step("have", clone, sha)), f"{sha}\nyes\n")
            Path(clone, "build").mkdir()
            Path(clone, "build", "kept.o").write_text("o", encoding="utf-8")
            Path(clone, "junk.txt").write_text("j", encoding="utf-8")
            self.assertEqual(self.step("prepare", clone, "dispatch/y", sha, TRUNK, sha, "Owner", "owner@example.com", "build").returncode, 0)
            self.assertTrue(Path(clone, "build", "kept.o").exists())
            self.assertFalse(Path(clone, "junk.txt").exists())
            Path(clone, "a.txt").write_text("changed\n", encoding="utf-8")
            refused = self.step("prepare", clone, "dispatch/z", sha, TRUNK, sha, "Owner", "owner@example.com")
            self.assertEqual(refused.returncode, 3)
            self.assertIn("uncommitted work", refused.stderr.decode("utf-8"))
            self.assertEqual(self.git(clone, "rev-parse", "--abbrev-ref", "HEAD"), "dispatch/y")
            self.git(clone, "commit", "-q", "-am", "b")
            tip = self.git(clone, "rev-parse", "HEAD")
            self.assertEqual((self.git(clone, "log", "-1", "--format=%an <%ae> %cn <%ce>"), ), ("Owner <owner@example.com> Owner <owner@example.com>",))
            made = self.step("bundle", clone, sha, "dispatch/y")
            self.assertEqual(made.returncode, 0)
            (root / "out.bundle").write_bytes(made.stdout)
            self.assertEqual(self.git(seed, "bundle", "list-heads", str(root / "out.bundle")), f"{tip} refs/heads/dispatch/y")
            self.assertNotEqual(self.step("bundle", clone, tip, "dispatch/y").returncode, 0)
            Path(clone, ".dispatch-body.md").write_bytes(b"the body\n")
            state = self.text(self.step("state", clone)).splitlines()
            self.assertEqual(state[0], tip)
            self.assertIn("?? .dispatch-body.md", state[1:])
            self.assertEqual(self.text(self.step("body", clone, ".dispatch-body.md")), "the body\n")
            absent = self.step("body", clone, "absent.md")
            self.assertEqual((absent.returncode, absent.stdout), (0, b""))
            for head, trunk in (("f" * 40, sha), (sha, "f" * 40)):
                self.assertEqual(self.step("prepare", clone, "dispatch/w", head, TRUNK, trunk, "Owner", "owner@example.com").returncode, 4)

    def test_ask_waits_for_the_runner_answer_and_ends_with_its_verdict(self):
        env = {**os.environ, **clean_env.GIT_WITHOUT_BACKGROUND_WORK, "MSYS_NO_PATHCONV": "1", "LLMORC_ASK_WAIT_S": "60"}
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            clone = Path(tmp) / "c"
            subprocess.run(["git", "init", "-q", str(clone)], check=True, env=env)
            script = str(REPO_ROOT / "deploy" / "llmorc-job.sh")
            for verdict, code in (("ok", 0), ("refused", 1)):
                with self.subTest(verdict=verdict):
                    asking = subprocess.Popen(["sh", script, "ask", clone.as_posix(), "text", "feat(x): a title"], stdout=subprocess.PIPE,
                                              stderr=subprocess.PIPE, env=env)
                    seen = b""
                    for _ in range(150):
                        seen = self.step("request", clone.as_posix()).stdout
                        if seen:
                            break
                        time.sleep(0.2)
                    rid, kind, *args = seen.decode("utf-8").splitlines()
                    self.assertEqual((kind, args), ("text", ["feat(x): a title"]))
                    self.assertEqual(self.step("answer", clone.as_posix(), rid, data=f"{verdict}\nthe answer\n".encode()).returncode, 0)
                    out, _ = asking.communicate(timeout=60)
                    self.assertEqual((asking.returncode, out.decode("utf-8")), (code, "the answer\n"))
                    self.assertEqual(self.step("request", clone.as_posix()).stdout, b"")
            self.assertEqual(self.step("answer", clone.as_posix(), "../x", data=b"ok\n").returncode, 2)
            silent = self.step("ask", clone.as_posix(), "push", wait=0)
            self.assertEqual(silent.returncode, 124)

    def test_a_second_ask_made_before_the_first_is_answered_keeps_its_request_and_gets_its_own_answer(self):
        """#620, #621: the job's shell call cut off the first ask while the runner waited on CI, the job asked again, and the
        runner's answer to the first took the second's request with it; an answer no ask reads is not kept either."""
        env = {**os.environ, **clean_env.GIT_WITHOUT_BACKGROUND_WORK, "MSYS_NO_PATHCONV": "1", "LLMORC_ASK_WAIT_S": "30"}
        script = str(REPO_ROOT / "deploy" / "llmorc-job.sh")
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            clone = Path(tmp) / "c"
            subprocess.run(["git", "init", "-q", str(clone)], check=True, env=env)
            box = clone / ".git" / "llmorc"
            box.mkdir()
            (box / "answer.1-1").write_bytes(b"ok\nfor an ask that was ended\n")

            def ask():
                return subprocess.Popen(["sh", script, "ask", clone.as_posix(), "wait"], stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env)

            def asked(other=""):
                for _ in range(150):
                    rid = self.text(self.step("request", clone.as_posix())).partition("\n")[0]
                    if rid and rid != other:
                        return rid
                    time.sleep(0.2)
                self.fail("no request came")

            first = ask()
            one = asked()
            second = ask()
            two = asked(one)
            self.assertEqual(self.step("answer", clone.as_posix(), one, data=b"ok\nCI is green at abc1234\n").returncode, 0)
            self.assertEqual(first.communicate(timeout=60)[0], b"CI is green at abc1234\n")
            self.assertEqual(asked(), two)
            (box / "answer.2-2").write_bytes(b"ok\nleft over\n")
            self.assertEqual(self.step("answer", clone.as_posix(), two, data=b"ok\nCI is green at abc1234 again\n").returncode, 0)
            self.assertEqual(second.communicate(timeout=60)[0], b"CI is green at abc1234 again\n")
            self.assertEqual((first.returncode, second.returncode), (0, 0))
            self.assertEqual(sorted(p.name for p in box.iterdir()), [f"read.{two}"],
                             "no request and no answer left, answer.1-1 and answer.2-2 included, and the last ask's read mark alone")

    def test_run_gives_the_client_the_runners_shell_call_ceiling_unless_set(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            clone = Path(tmp) / "c"
            (clone / ".git").mkdir(parents=True)
            ceiling = str(dispatch_env.CLIENT_TOOL_CEILING_MIN * 60_000)
            for given, want in ((None, ceiling), ("1000", "1000")):
                with self.subTest(given=given), mock.patch.dict(os.environ, {"BASH_MAX_TIMEOUT_MS": given} if given else {}):
                    if not given:
                        os.environ.pop("BASH_MAX_TIMEOUT_MS", None)
                    out = self.step("run", clone.as_posix(), "sh", "-c", 'echo "$BASH_MAX_TIMEOUT_MS"')
                    self.assertEqual(self.text(out).strip(), want)

    def test_check_names_each_thing_the_machine_has_or_lacks(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = subprocess.run(["sh", str(REPO_ROOT / "deploy" / "llmorc-job.sh"), "check", Path(tmp).as_posix(), "no-such-client-xyz"],
                                 capture_output=True, text=True, check=False, env={**os.environ, "MSYS_NO_PATHCONV": "1"})
            lines = out.stdout.splitlines()
            self.assertIn("ok: git on the path", lines)
            self.assertIn("missing: the client no-such-client-xyz on the path", lines)
            self.assertTrue(any(x.startswith("ok: the clones folder") for x in lines))
            self.assertEqual(out.returncode, 1)
            self.assertTrue(all(x.startswith(("ok: ", "missing: ")) for x in lines))


if __name__ == "__main__":
    unittest.main()
