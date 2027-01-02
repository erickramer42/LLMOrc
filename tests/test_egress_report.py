"""agent_tools config-check --egress: each route a project's text can leave by, on, off or unknown, from the config and environment alone."""

import clean_env  # noqa: F401  # isort: skip
import contextlib
import io
import json
import os
import sys
import tempfile
import unittest
from argparse import Namespace
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from agent_tools import __main__ as cli  # noqa: E402
from agent_tools import egress_report  # noqa: E402
from tasks.projects import ProjectError, load_project  # noqa: E402

SECRET = "tok3n-s3cret"
ON, OFF, UNKNOWN = egress_report.ON, egress_report.OFF, egress_report.UNKNOWN
ROOT = {"root": "."}
JOB = {"github": "o/r", "dispatch": {"client": "agent", "settings_flag": "--settings", "worktree_root": "wt", "arm": "hold"}}

ROWS = [
    ("client", "no dispatch.client", ROOT, {}, UNKNOWN, "chosen outside this file", "dispatch.client"),
    ("client", "a client by a path", {**ROOT, "dispatch": {"client": "C:/tools/agent.exe"}}, {}, ON, "agent.exe, which sends", "dispatch.client"),
    ("models", "no read, check or pool", ROOT, {}, OFF, "names a model", "dispatch.pre_read.on"),
    ("models", "a pre-read", {**ROOT, "dispatch": {"pre_read": {"on": True, "model": "opus"}}}, {}, ON, "pre_read opus", "dispatch.pre_read.on"),
    ("models", "a pre-read with no model, the model the code uses", {**ROOT, "dispatch": {"pre_read": {"on": True}}}, {}, ON, "pre_read fable",
     "dispatch.pre_read.on"),
    ("models", "safety and hand reads with no model", {**ROOT, "dispatch": {"safety_read": {"on": True}, "hand_read": {"on": True}}}, {}, ON,
     "safety_read opus, hand_read opus", "dispatch.safety_read.on"),
    ("models", "a pre-read turned off", {**ROOT, "dispatch": {"pre_read": {"on": False}}}, {}, OFF, "names a model", "dispatch.hand_read.on"),
    ("models", "fix models", {**ROOT, "dispatch": {"fix_models": ["a", "b"]}}, {}, ON, "fix_models a/b", "dispatch.fix_models"),
    ("models", "a pool command", {**ROOT, "pool": {"command": ["x"]}}, {}, ON, "pool", "pool.command"),
    ("code_host", "no github key", ROOT, {}, UNKNOWN, "origin names", "github"),
    ("code_host", "github.com by default", {**ROOT, "github": "o/r"}, {}, ON, "github.com", "GH_HOST"),
    ("code_host", "GH_HOST, its user, password, port and path left off", {**ROOT, "github": "o/r"},
     {"GH_HOST": f"https://me:{SECRET}@ghe.example.com:8443/x"}, ON, "ghe.example.com", "GH_HOST"),
    ("reader_urls", "loopback by default", ROOT, {}, OFF, "loopback only", "LLMORCH_OLLAMA_URL"),
    ("reader_urls", "a loopback address", ROOT, {"LLMORCH_OLLAMA_URL": "http://127.0.0.1:11434/api/chat"}, OFF, "loopback only", "LLMORCH_OPENAI_URL"),
    ("reader_urls", "a host on the network, its credential left off", ROOT,
     {"LLMORCH_OLLAMA_URL": f"http://me:{SECRET}@gpu.lan:11434/api/chat"}, ON, "gpu.lan", "LLMORCH_OLLAMA_URL"),
    ("reader_urls", "an OpenAI server on the network", ROOT,
     {"LLMORCH_CODE_REVIEWER_PROVIDER": "openai", "LLMORCH_OPENAI_URL": "http://box.lan:8000/v1"}, ON, "box.lan", "LLMORCH_OPENAI_URL"),
    ("reader_urls", "a provider it does not know", ROOT, {"LLMORCH_AUTO_ENGINEER_PROVIDER": "other"}, UNKNOWN, "cannot read",
     "LLMORCH_AUTO_ENGINEER_PROVIDER"),
    ("hosted_command", "no command", ROOT, {}, OFF, "no command", "LLMORCH_HOSTED_CHECK_COMMAND"),
    ("hosted_command", "a command, its folder left off", ROOT, {"LLMORCH_HOSTED_CHECK_COMMAND": '["C:\\\\bin\\\\agent","--system","{system_file}"]'}, ON,
     "agent", "LLMORCH_HOSTED_CHECK_COMMAND"),
    ("hosted_command", "a command that is no JSON list", ROOT, {"LLMORCH_HOSTED_CHECK_COMMAND": "agent -p"}, UNKNOWN,
     "rejected by llmorch.config", "LLMORCH_HOSTED_CHECK_COMMAND"),
    ("hosted_command", "a list of strings with no {system_file}", ROOT, {"LLMORCH_HOSTED_CHECK_COMMAND": '["agent","-p"]'}, UNKNOWN,
     "rejected by llmorch.config", "LLMORCH_HOSTED_CHECK_COMMAND"),
    ("shadow_command", "no checker", ROOT, {}, OFF, "no checker", "LLMORCH_SHADOW_CHECKERS"),
    ("shadow_command", "the local checker only", ROOT, {"LLMORCH_SHADOW_CHECKERS": "local"}, OFF, "local model only", "LLMORCH_SHADOW_CHECKERS"),
    ("shadow_command", "lumo", ROOT, {"LLMORCH_SHADOW_CHECKERS": "lumo,local"}, ON, "lumo", "LLMORCH_SHADOW_CHECKERS"),
    ("shadow_command", "a route it does not know", ROOT, {"LLMORCH_SHADOW_CHECKERS": "bogus"}, UNKNOWN, "does not know", "LLMORCH_SHADOW_CHECKERS"),
    ("shadow_command", "shadow readers whose host the file does not say", {**ROOT, "shadow_readers": ["w"]}, {}, UNKNOWN, "model host",
     "shadow_readers"),
    ("review_host", "no profile", ROOT, {}, OFF, "no profile", "hosts.steps.review"),
    ("review_host", "a profile and no projects file to find it from", {**ROOT, "profile": "p"}, {}, UNKNOWN, "no projects file",
     "model_url_env"),
    ("verify_command", "no command", ROOT, {}, OFF, "no command", "LLMORCH_VERIFY_COMMAND"),
    ("verify_command", "a command and the hosts it reaches, a user left off", ROOT,
     {"LLMORCH_VERIFY_COMMAND": '["bash","v.sh","{system_file}"]', "LLMORCH_VERIFY_PASS_HOSTS": "me@box.lan, nas.lan"}, ON,
     "bash, reaching box.lan, nas.lan", "LLMORCH_VERIFY_COMMAND"),
    ("verify_command", "an empty list", ROOT, {"LLMORCH_VERIFY_COMMAND": "[]"}, UNKNOWN, "rejected by llmorch.config",
     "LLMORCH_VERIFY_COMMAND"),
    ("tracing", "no exporter", ROOT, {}, OFF, "no exporter", "LLMORCH_OTEL"),
    ("tracing", "the console", ROOT, {"LLMORCH_OTEL": "console"}, OFF, "console", "LLMORCH_OTEL"),
    ("tracing", "otlp to the default loopback endpoint", ROOT, {"LLMORCH_OTEL": "otlp"}, OFF, "localhost", "OTEL_EXPORTER_OTLP_ENDPOINT"),
    ("tracing", "otlp to a host, its credential left off", ROOT,
     {"LLMORCH_OTEL": "otlp", "OTEL_EXPORTER_OTLP_ENDPOINT": f"https://me:{SECRET}@otel.example.com:4318"}, ON, "otel.example.com",
     "OTEL_EXPORTER_OTLP_ENDPOINT"),
    ("tracing", "the traces endpoint over the general one", ROOT,
     {"LLMORCH_OTEL": "otlp", "OTEL_EXPORTER_OTLP_ENDPOINT": "http://localhost:4318",
      "OTEL_EXPORTER_OTLP_TRACES_ENDPOINT": "https://t.example.com/v1/traces"}, ON, "t.example.com", "OTEL_EXPORTER_OTLP_TRACES_ENDPOINT"),
    ("tracing", "an exporter it does not know", ROOT, {"LLMORCH_OTEL": "zipkin"}, UNKNOWN, "neither otlp nor console", "LLMORCH_OTEL"),
    ("state_backup", "no block", ROOT, {}, OFF, "no state_backup block", "state_backup.host"),
    ("state_backup", "a host, its user left off", {**ROOT, "state_backup": {"host": "me@nas.lan"}}, {}, ON, "nas.lan", "state_backup.host"),
    ("state_backup", "a block with no host", {**ROOT, "state_backup": {}}, {}, UNKNOWN, "names no host", "state_backup.host"),
    ("webhook", "no github key", ROOT, {}, OFF, "no github key", "github"),
    ("webhook", "a github key and no secret", {**ROOT, "github": "o/r"}, {}, UNKNOWN, "may be registered", "github"),
    ("webhook", "a secret", ROOT, {"GH_WEBHOOK_SECRET": SECRET}, ON, "gh webhook forward", "GH_WEBHOOK_SECRET"),
    ("web_tools", "no web tool", {**ROOT, "dispatch": {"allowed_tools": ["Read", "Bash(git:*)"]}}, {}, OFF, "no web tool", "dispatch.allowed_tools"),
    ("web_tools", "a web tool with a pattern", {**ROOT, "dispatch": {"allowed_tools": ["Read", "WebFetch(domain:example.com)"]}}, {}, ON,
     "WebFetch", "dispatch.allowed_tools"),
    ("arm", "no dispatch block", ROOT, {}, OFF, "no dispatch block", "dispatch.arm"),
    ("arm", "arm left at its default", {**ROOT, "dispatch": {}}, {}, ON, "armed to merge", "dispatch.arm"),
    ("arm", "arm hold", {**ROOT, "dispatch": {"arm": "hold"}}, {}, OFF, "arm is hold", "dispatch.arm"),
    ("arm", "an arm that is neither", {**ROOT, "dispatch": {"arm": "maybe"}}, {}, UNKNOWN, "neither auto nor hold", "dispatch.arm"),
    ("client_telemetry", "no dispatch block, so no job", ROOT, {}, OFF, "no job", "DISABLE_TELEMETRY"),
    ("client_telemetry", "a job with no switch set", {**ROOT, "dispatch": {}}, {}, ON, "neither switch is set", "DISABLE_TELEMETRY"),
    ("client_telemetry", "a job with a switch set", {**ROOT, "dispatch": {}}, {"DISABLE_TELEMETRY": "1"}, OFF, "DISABLE_TELEMETRY is set",
     "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC"),
    ("client_telemetry", "a job with a switch set to 0", {**ROOT, "dispatch": {}}, {"CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "0"}, ON,
     "neither switch is set", "DISABLE_TELEMETRY"),
]


def route(name, entry, env):
    return {r.route: r for r in egress_report.report(entry, env)}[name]


class EgressRowTests(unittest.TestCase):

    def test_every_route_has_a_case_in_each_state_it_reports(self):
        routes = [r.route for r in egress_report.report(ROOT, {})]
        self.assertEqual(len(routes), 14)
        self.assertEqual(set(routes), {case[0] for case in ROWS})
        for name in routes:
            states = {case[4] for case in ROWS if case[0] == name}
            self.assertIn(OFF if name != "client" and name != "code_host" else UNKNOWN, states, name)
            self.assertGreaterEqual(len(states), 2, name)

    def test_a_route_is_on_off_or_unknown_with_the_setting_that_changes_it(self):
        for name, label, entry, env, state, detail, setting in ROWS:
            with self.subTest(f"{name}: {label}"):
                row = route(name, entry, env)
                self.assertEqual(row.state, state, row)
                self.assertIn(detail, row.detail)
                self.assertIn(setting, row.setting)
                self.assertNotIn(SECRET, "".join(row))
                self.assertNotIn("me@", "".join(row))

    def test_a_project_with_only_a_root_reports_only_the_client_and_the_code_host(self):
        rows = egress_report.report(ROOT, {})
        self.assertEqual({r.route: r.state for r in rows if r.state != OFF}, {"client": UNKNOWN, "code_host": UNKNOWN})
        self.assertEqual(sum(r.state == OFF for r in rows), 12)


class EgressCommandTests(unittest.TestCase):

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.projects = Path(tmp.name) / "projects.json"

    def run_check(self, projects, env=None, *extra, raw=None):
        self.projects.write_text(raw if raw is not None else json.dumps({"projects": projects}), encoding="utf-8")
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.dict(os.environ, env or {}, clear=True), contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = cli.main(["config-check", "--egress", "--projects-file", str(self.projects), *extra])
        return code, out.getvalue(), err.getvalue()

    def test_the_exit_is_1_only_when_local_only_is_true_and_a_route_is_on(self):
        cases = [
            ("local_only true, a route on", {**ROOT, **JOB, "local_only": True}, {}, 1,
             ["demo: local_only is true and 3 routes are on: client, code_host, client_telemetry"]),
            ("local_only true, one env route on", {**ROOT, "local_only": True}, {"GH_WEBHOOK_SECRET": SECRET}, 1,
             ["demo: local_only is true and 1 route is on: webhook", "[GH_WEBHOOK_SECRET]"]),
            ("local_only true, nothing on", {**ROOT, "local_only": True}, {}, 0, ["local_only true", "client"]),
            ("local_only true, the code host on", {**ROOT, "github": "o/r", "local_only": True}, {"GH_HOST": "ghe.lan"}, 1, ["code_host"]),
            ("local_only false, a route on", {**ROOT, **JOB}, {}, 0, ["local_only false"]),
            ("local_only unset, a route on", {**ROOT, **JOB}, {}, 0, ["local_only false"]),
        ]
        for label, entry, env, code, fragments in cases:
            with self.subTest(label):
                got, out, err = self.run_check({"demo": entry}, env)
                self.assertEqual(got, code, out + err)
                for fragment in fragments:
                    self.assertIn(fragment, out)
                if code == 0:
                    self.assertNotIn("is true and", out)

    def test_a_project_with_only_a_root_prints_unknown_for_the_client_and_the_code_host_and_off_for_the_rest(self):
        code, out, _ = self.run_check({"demo": {**ROOT, "local_only": True}})
        self.assertEqual(code, 0)
        states = {line.split()[0]: line.split()[1] for line in out.splitlines()[1:]}
        self.assertEqual({k: v for k, v in states.items() if v != OFF}, {"client": UNKNOWN, "code_host": UNKNOWN})
        self.assertEqual(len(states), 14)

    def test_no_credential_reaches_the_output(self):
        env = {"GH_HOST": f"https://me:{SECRET}@ghe.example.com", "LLMORCH_OLLAMA_URL": f"http://me:{SECRET}@gpu.lan:11434",
               "LLMORCH_OTEL": "otlp", "OTEL_EXPORTER_OTLP_ENDPOINT": f"https://me:{SECRET}@otel.example.com", "GH_WEBHOOK_SECRET": SECRET,
               "LLMORCH_VERIFY_PASS_HOSTS": "me@box.lan"}
        entry = {**ROOT, "github": "o/r", "state_backup": {"host": "me@nas.lan"}, "local_only": True}
        code, out, err = self.run_check({"demo": entry}, env)
        self.assertEqual(code, 1)
        for host in ("ghe.example.com", "gpu.lan", "otel.example.com", "nas.lan"):
            self.assertIn(host, out)
        self.assertNotIn(SECRET, out + err)
        self.assertNotIn("me@", out + err)

    def test_a_review_hosts_model_server_off_loopback_is_on_by_its_host_alone(self):
        (self.projects.parent / "p").mkdir()
        review = {"hosts": {"steps": {"review": {"role": "review_read"}}}}
        gpu = {"transport": "ssh", "address_env": "GPU1_HOST", "os": "linux", "roles": ["review_read"], "model_url_env": "GPU1_MODEL_URL"}
        both = {"hosts": {"gpu1": gpu, "builder": {**gpu, "address_env": "B_HOST", "os": "windows", "model_url_env": "B_MODEL_URL"}}}
        url = {"GPU1_MODEL_URL": f"http://me:{SECRET}@review.lan:11434/api/chat", "B_MODEL_URL": "http://b.lan:11434/api/chat"}
        cases = [("a host's server off loopback", review, both, url, 1, "review_host       on       gpu1 at review.lan"),
                 ("a server on loopback", review, both, {"GPU1_MODEL_URL": "http://127.0.0.1:11434/api/chat"}, 0, "off loopback"),
                 ("its variable unset", review, both, {}, 0, "review_host       off"),
                 ("a URL it cannot read", review, both, {"GPU1_MODEL_URL": "http://"}, 0, "GPU1_MODEL_URL holds a URL this check"),
                 ("a host the step's os leaves out", {"hosts": {"steps": {"review": {"role": "review_read", "os": ["windows"]}}}},
                  both, url, 1, "review_host       on       builder at b.lan  ["),
                 ("no review step", {}, both, url, 0, "names no review step"),
                 ("a hosts.json that cannot be read", review, "{", url, 0, "this check cannot read"),
                 ("no lanes.json", None, both, url, 0, "has no lanes.json")]
        for label, lanes, registry, env, code, fragment in cases:
            with self.subTest(label):
                path = self.projects.parent / "p" / "lanes.json"
                if lanes is None:
                    path.unlink(missing_ok=True)
                else:
                    path.write_text(json.dumps(lanes), encoding="utf-8")
                (self.projects.parent / "hosts.json").write_text(registry if isinstance(registry, str) else json.dumps(registry),
                                                                 encoding="utf-8")
                got, out, err = self.run_check({"demo": {**ROOT, "profile": "p", "local_only": True}}, env)
                self.assertEqual(got, code, out + err)
                self.assertIn(fragment, out)
                self.assertNotIn(SECRET, out + err)
                self.assertNotIn("11434", out + err)

    def test_only_the_named_projects_are_reported_and_a_missing_one_cannot_run(self):
        projects = {"quiet": {**ROOT, "local_only": True}, "loud": {**ROOT, **JOB, "local_only": True}}
        code, out, _ = self.run_check(projects, None, "quiet")
        self.assertEqual((code, "loud" in out), (0, False))
        self.assertEqual(self.run_check(projects, None, "loud")[0], 1)
        code, _, err = self.run_check(projects, None, "absent")
        self.assertEqual(code, 2)
        self.assertIn("no project 'absent'", err)

    def test_a_file_that_cannot_be_read_exits_2_naming_it(self):
        for label, raw in (("not JSON", "{"), ("a list", "[]"), ("projects as a list", '{"projects": []}')):
            with self.subTest(label):
                code, out, err = self.run_check(None, None, raw=raw)
                self.assertEqual((code, out), (2, ""))
                self.assertIn("cannot read the egress routes", err)

    def test_a_project_the_loader_rejects_is_a_load_error_not_a_row(self):
        cases = [
            ("a dispatch.arm that is neither auto nor hold", {**ROOT, **JOB, "dispatch": {**JOB["dispatch"], "arm": "maybe"}}, "dispatch.arm"),
            ("a local_only that is no bool", {**ROOT, "local_only": "yes"}, "local_only"),
            ("a dispatch block missing its keys", {**ROOT, "github": "o/r", "dispatch": {"client": "agent"}}, "settings_flag"),
        ]
        for label, entry, fragment in cases:
            with self.subTest(label):
                code, out, err = self.run_check({"demo": entry})
                self.assertEqual((code, out), (2, ""))
                self.assertIn("demo does not load", err)
                self.assertIn(fragment, err)

    def test_main_cannot_be_combined_with_egress(self):
        code, out, err = self.run_check({"demo": ROOT}, None, "--main", str(REPO_ROOT))
        self.assertEqual((code, out), (2, ""))
        self.assertIn("--main", err)

    def test_json_gives_one_object_per_project_with_every_route(self):
        self.projects.write_text(json.dumps({"projects": {"demo": {**ROOT, "local_only": True}}}), encoding="utf-8")
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = egress_report.main(Namespace(projects_file=str(self.projects), project=[], json=True), env={})
        body = json.loads(out.getvalue())
        self.assertEqual(code, 0)
        self.assertEqual([p["project"] for p in body["projects"]], ["demo"])
        self.assertTrue(body["projects"][0]["local_only"])
        self.assertEqual(len(body["projects"][0]["routes"]), 14)


class LocalOnlyFieldTests(unittest.TestCase):

    def load(self, **entry):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "projects.json"
            path.write_text(json.dumps({"projects": {"demo": {**ROOT, **entry}}}), encoding="utf-8")
            return load_project("demo", path)

    def test_local_only_is_a_flag_that_is_off_unless_set_true(self):
        self.assertFalse(self.load().local_only)
        self.assertFalse(self.load(local_only=False).local_only)
        self.assertTrue(self.load(local_only=True).local_only)
        with self.assertRaises(ProjectError):
            self.load(local_only="yes")


if __name__ == "__main__":
    unittest.main()
