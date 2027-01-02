"""dispatch.adapter and dispatch.client_env: an unknown adapter is refused at parse, and a gateway's variables reach the client natively and under run_in without reaching an argv or the stream log."""

import clean_env  # noqa: F401  # isort: skip
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from agent_tools import turn_touched  # noqa: E402
from tasks import client_adapter, dispatch_budget, dispatch_client_env, dispatch_config, dispatch_iso, dispatch_job  # noqa: E402
from tasks.dispatch_env import EnvError, Files  # noqa: E402
from tasks.dispatch_iso import IsoError  # noqa: E402
from tests.dispatch_fakes import FakeClient, assistant, completed, make_config  # noqa: E402

KEY = "gw-secret-value-7f3a91"
ADDRESS = "https://gateway.example/v1"
FILE_TEXT = f"# the gateway\nGW_KEY={KEY}\n\nexport GW_URL=\"{ADDRESS}\"\n"
MODEL = "gw-sonnet-5-5"
SCRUBBED = (
    ("ANTHROPIC_MODEL", MODEL, True),
    ("ANTHROPIC_DEFAULT_SONNET_MODEL", "gw-sonnet-default-5-5", True),
    ("GW_KEY", KEY, False),
    ("GW_URL", ADDRESS, False),
    ("GW_AUTH", "gw-odd-named-credential", False),
    ("GW_MODEL_API_KEY", "gw-model-key-4e9b2c", False),
)
FAKE_WSL = '''
import json, os, sys
from pathlib import Path
here = Path(__file__).parent
args = sys.argv[1:]
step = next((a for a in ("prepare", "run", "have", "request", "stop") if a in args), None)
data = sys.stdin.read() if step in ("run", "prepare") else ""
with open(here / "calls.jsonl", "a", encoding="utf-8") as f:
    f.write(json.dumps({"argv": args, "env": dict(os.environ), "stdin": data}) + "\\n")
if step == "run":
    names = [n.split("/")[0] for n in os.environ.get("WSLENV", "").split(":") if n]
    said = "key " + os.environ.get("GW_KEY", "") + " at " + os.environ.get("GW_URL", "") + "".join(" " + os.environ.get(n, "") for n in names)
    print(json.dumps({"type": "assistant", "message": {"id": "m1", "usage": {"output_tokens": 1}, "content": [{"type": "text", "text": said}]}}))
    print(json.dumps({"type": "result", "total_cost_usd": 0.1, "usage": {"input_tokens": 7, "output_tokens": 3},
                      "modelUsage": {os.environ.get("ANTHROPIC_MODEL", "m"): {}}}))
'''


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.env_file = self.root / "outside" / "gateway.env"
        self.env_file.parent.mkdir()
        self.env_file.write_text(FILE_TEXT, encoding="utf-8")
        self.repo = self.root / "repo"
        self.repo.mkdir()
        self.files = Files(self.root / "s.json", None, self.root / "d.json")
        self.rec = {"item": "gw", "round": 1, "branch": "dispatch/gw", "model": "m", "effort": "low"}


class Parse(Base):
    def parse(self, **extra):
        proj = mock.Mock(github="o/r", coordination=None, owner=None, root=self.repo)
        proj.name = "demo"
        entry = {"client": "agent", "settings_flag": "--settings", "worktree_root": "trees", **extra}
        return dispatch_config.parse(entry, proj, self.root, self.root)

    def test_the_adapter_defaults_and_an_unknown_name_is_refused_at_parse(self):
        self.assertEqual(self.parse().adapter, client_adapter.DEFAULT)
        self.assertEqual(self.parse(adapter=client_adapter.DEFAULT).adapter, client_adapter.DEFAULT)
        for bad in ("gateway", "", None, 3, ["print"]):
            with self.subTest(bad=bad), self.assertRaisesRegex(dispatch_config.DispatchError, "dispatch.adapter .* names no client adapter"):
                self.parse(adapter=bad)
        with self.assertRaisesRegex(ValueError, "no client adapter named 'gateway'"):
            client_adapter.of(make_config(self.root, adapter="gateway"))

    def test_the_env_file_is_an_absolute_path_outside_the_repository(self):
        self.assertIsNone(self.parse().client_env)
        self.assertEqual(self.parse(client_env=str(self.env_file)).client_env, self.env_file)
        for bad, said in (("gateway.env", "takes the absolute path"), ("", "takes the absolute path"), (7, "takes the absolute path"),
                          (str(self.repo / "gateway.env"), "is inside the repository"), (str(self.repo), "is inside the repository")):
            with self.subTest(bad=bad), self.assertRaisesRegex(dispatch_config.DispatchError, said):
                self.parse(client_env=bad)

    def test_the_file_reads_its_lines_and_refuses_a_bad_one_or_a_reserved_name_without_the_value(self):
        self.assertEqual(dispatch_client_env.read(self.env_file), {"GW_KEY": KEY, "GW_URL": ADDRESS})
        for text, said in (("PATH=x\n", "sets PATH, which the runner keeps"), (f"GW KEY={KEY}\n", "line 1 .* is not NAME=value"),
                           (f"ok=1\n{KEY}\n", "line 2 .* is not NAME=value")):
            with self.subTest(text=text):
                self.env_file.write_text(text, encoding="utf-8")
                with self.assertRaisesRegex(ValueError, said) as caught:
                    dispatch_client_env.read(self.env_file, ("PATH",))
                self.assertNotIn(KEY, str(caught.exception))
        with self.assertRaisesRegex(ValueError, "cannot be read"):
            dispatch_client_env.read(self.root / "gone.env")

    def test_a_review_token_name_for_any_host_is_refused_natively_and_under_run_in_without_the_value(self):
        for name in ("LLMORC_GH_TOKEN_GHE_EXAMPLE_COM", "llmorc_gh_token_x", "LLMORC_GH_TOKEN"):
            self.env_file.write_text(f"{name}={KEY}\n", encoding="utf-8")
            for reserved in ((), ("PATH", "WSLENV")):
                with self.subTest(name=name, reserved=reserved), self.assertRaisesRegex(ValueError, f"line 1 of .* sets {name}") as caught:
                    dispatch_client_env.read(self.env_file, reserved)
                self.assertNotIn(KEY, str(caught.exception))


class Native(Base):
    def test_a_native_job_runs_with_the_variables_and_its_log_and_argv_do_not_hold_them(self):
        cfg = make_config(self.root, client_env=self.env_file)
        seen = []
        proc = FakeClient([assistant("m1", 5, "Bash", {"command": f"echo {KEY}"}), {"type": "result", "total_cost_usd": 0.1}])

        def popen(command, **kw):
            seen.append((command, kw["env"]))
            return proc
        dispatch_job.run_client(cfg, self.rec, "dispatch1", self.root, "go", self.root / "log" / "x.log", self.files, popen=popen,
                                kill=lambda p: None, poll_s=0.01)
        (command, env), = seen
        self.assertEqual((env["GW_KEY"], env["GW_URL"]), (KEY, ADDRESS))
        self.assertNotIn(KEY, json.dumps(command))
        text = (self.root / "log" / "x.log").read_text(encoding="utf-8")
        self.assertNotIn(KEY, text)
        self.assertIn("echo", text)
        self.assertNotIn("GW_KEY", dispatch_job.env(make_config(self.root), "dispatch1", self.files))

    def test_a_jobs_client_is_told_whether_the_job_is_a_safety_one_and_an_inherited_value_never_stands(self):
        for safety, want in ((False, turn_touched.PLAIN), (True, turn_touched.SAFETY)):
            popen = mock.Mock(return_value=FakeClient([{"type": "result", "total_cost_usd": 0.1}]))
            with self.subTest(safety=safety), mock.patch.dict("os.environ", {turn_touched.JOB_ENV: "inherited"}):
                dispatch_job.run_client(make_config(self.root), {**self.rec, "safety": safety}, "dispatch1", self.root, "go",
                                        self.root / "log" / "x.log", self.files, popen=popen, kill=lambda p: None, poll_s=0.01)
                self.assertEqual(popen.call_args.kwargs["env"][turn_touched.JOB_ENV], want)
        self.assertNotIn(turn_touched.JOB_ENV, dispatch_job.env(make_config(self.root), "dispatch1", self.files, {turn_touched.JOB_ENV: "plain"}))

    def test_a_file_naming_a_variable_the_dispatcher_sets_is_refused_and_the_dispatchers_value_stands(self):
        cfg = make_config(self.root, client_env=self.env_file, state_env=(("DEMO_STATE", "/s"),))
        for name in ("PATH", "path", "LLMORC_GH_TOKEN", "LLMORC_GH_TOKEN_GHE_EXAMPLE_COM", "GH_TOKEN", dispatch_job.DENY_ENV, "AGENT_TOOLS_WAIT_DIR", "DEMO_ROLE",
                     "DEMO_STATE", "LLMORCH_JOB_BASES", "CLAUDE_CODE_DISABLE_AUTO_MEMORY"):
            with self.subTest(name=name):
                self.env_file.write_text(f"{name}={KEY}\n", encoding="utf-8")
                with self.assertRaisesRegex(EnvError, f"sets {name}") as caught:
                    dispatch_job.env(cfg, "dispatch1", self.files)
                self.assertNotIn(KEY, str(caught.exception))

    def test_an_unreadable_file_ends_the_start_with_an_error_naming_the_file_and_no_value(self):
        self.env_file.write_text(f"{KEY}\n", encoding="utf-8")
        with self.assertRaisesRegex(EnvError, "line 1 of .* is not NAME=value") as caught:
            dispatch_job.env(make_config(self.root, client_env=self.env_file), "dispatch1", self.files)
        self.assertNotIn(KEY, str(caught.exception))


class RunIn(Base):
    def cfg(self, mode="docker"):
        (self.root / "gh").write_text("job-token\n", encoding="utf-8")
        secrets = (("GH_TOKEN", str(self.root / "gh")),)
        run_in = (dispatch_iso.RunIn("docker", "Ubuntu-26.04", secrets, "/srv/llmorc/clones", image="llmorc-job:1") if mode == "docker"
                  else dispatch_iso.RunIn("distro", "llmorc-job", secrets, "/srv/llmorc/clones", user="job"))
        return make_config(self.root, run_in=run_in, client="C:/bin/agent.exe", client_env=self.env_file)

    def isolated(self, cfg, rec, log):
        """The job's client run through a fake wsl; each call of the fake, with its argv, environment and stdin."""
        fake = self.root / "fake" / "wsl.py"
        fake.parent.mkdir(exist_ok=True)
        fake.write_text(FAKE_WSL, encoding="utf-8")
        tree = self.root / "trees" / "dispatch-pool.0"
        tree.mkdir(parents=True, exist_ok=True)

        def run(argv, *a, **kw):
            return completed("b" * 40 + "\n") if argv[0] == "git" else subprocess.run(argv, *a, **kw)
        with mock.patch.object(dispatch_iso, "WSL", (sys.executable, str(fake))):
            iso = dispatch_iso.Isolate(cfg, rec, tree, subprocess.Popen, dispatch_budget.kill_tree, run)
            dispatch_job.run_client(cfg, rec, "dispatch1", tree, "the brief", log, self.files, run=run, poll_s=0.01, **iso.client_args())
        return [json.loads(line) for line in (fake.parent / "calls.jsonl").read_text(encoding="utf-8").splitlines()]

    def test_a_run_in_job_carries_the_variables_in_its_environment_by_name_and_neither_argv_nor_log_hold_a_value(self):
        calls = self.isolated(self.cfg(), self.rec, self.root / "log" / "x.log")
        step = lambda c: c["argv"][c["argv"].index("llmorc-job:1") + 2] if "llmorc-job:1" in c["argv"] else ""  # noqa: E731
        ran = next(c for c in calls if step(c) == "run")
        self.assertEqual((ran["env"]["GW_KEY"], ran["env"]["GW_URL"], ran["env"]["GH_TOKEN"]), (KEY, ADDRESS, "job-token"))
        self.assertEqual(ran["env"]["WSLENV"], "GW_KEY/u:GW_URL/u:GH_TOKEN/u")
        self.assertIn("-e GH_TOKEN -e GW_KEY -e GW_URL", " ".join(ran["argv"]))
        for call in calls:
            self.assertNotIn(KEY, json.dumps(call["argv"]))
            self.assertNotIn(ADDRESS, json.dumps(call["argv"]))
            self.assertNotIn(KEY, call["stdin"])
        for other in (c for c in calls if step(c) != "run"):
            self.assertNotIn("GW_KEY", other["env"])
            self.assertNotIn("GW_URL", other["env"])
            self.assertNotIn("GW_KEY", other["env"].get("WSLENV", ""))
        self.assertIn("prepare", [step(c) for c in calls])
        prepared = next(c for c in calls if step(c) == "prepare")
        self.assertNotIn("GW_KEY", " ".join(prepared["argv"]))
        text = (self.root / "log" / "x.log").read_text(encoding="utf-8")
        self.assertNotIn(KEY, text)
        self.assertNotIn(ADDRESS, text)
        self.assertIn("key ", text)

    def test_the_stream_log_keeps_a_model_the_file_sets_and_scrubs_the_rest_so_the_job_is_not_refused(self):
        self.env_file.write_text("".join(f"{name}={value}\n" for name, value, _ in SCRUBBED), encoding="utf-8")
        rec = {**self.rec, "model": MODEL}
        said = {"type": "assistant", "message": {"id": "m1", "usage": {"output_tokens": 1}, "content": [
            {"type": "text", "text": " ".join(value for _, value, _ in SCRUBBED)}]}}
        native = FakeClient([said, {"type": "result", "total_cost_usd": 0.1, "modelUsage": {MODEL: {}}}])
        for mode in ("native", "run_in"):
            with self.subTest(mode):
                log = self.root / "log" / f"{mode}.log"
                if mode == "native":
                    cfg = make_config(self.root, client_env=self.env_file)
                    dispatch_job.run_client(cfg, rec, "dispatch1", self.root, "go", log, self.files, popen=lambda c, **kw: native,
                                            kill=lambda p: None, poll_s=0.01)
                else:
                    cfg = self.cfg()
                    self.isolated(cfg, rec, log)
                text = log.read_text(encoding="utf-8")
                self.assertEqual({name: value in text for name, value, _ in SCRUBBED}, {name: kept for name, _, kept in SCRUBBED})
                self.assertEqual(dispatch_job.wrong_model(cfg, log, MODEL), "")

    def test_a_name_the_runner_keeps_or_an_unreadable_file_blocks_the_start_before_the_client(self):
        tree = self.root / "trees" / "dispatch-pool.0"
        cfg = self.cfg()
        run = lambda argv, *a, **kw: completed("a" * 40 + "\n")  # noqa: E731
        for text, said in (("WSLENV=x\n", "sets WSLENV"), ("PATH=x\n", "sets PATH"), (f"{KEY}\n", "is not NAME=value"),
                           (f"LLMORC_GH_TOKEN_GHE_EXAMPLE_COM={KEY}\n", "sets LLMORC_GH_TOKEN_GHE_EXAMPLE_COM")):
            with self.subTest(said=said):
                self.env_file.write_text(text, encoding="utf-8")
                with self.assertRaisesRegex(IsoError, said) as caught:
                    dispatch_iso.start(cfg, self.rec, tree, ["agent"], run)
                self.assertNotIn(KEY, str(caught.exception))


if __name__ == "__main__":
    unittest.main()
