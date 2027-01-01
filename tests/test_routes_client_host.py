"""tasks/routes.py's client check reads the host the client is sent to: an address set by dispatch.client_env, the inherited environment or a run_in secret asks for <client>:<model>@<host>, natively and under run_in, for a job and each read, and an address the check cannot read refuses."""

import clean_env  # noqa: F401  # isort: skip
import contextlib
import io
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from tasks import (  # noqa: E402
    client_adapter,
    dispatch_config,
    dispatch_hand_read,
    dispatch_iso,
    dispatch_job,
    dispatch_preread,
    dispatch_safety_read,
    routes,
    routes_plan,
)
from tasks.dispatch_config import HandRead, PreRead, SafetyRead  # noqa: E402
from tests import route_default  # noqa: E402
from tests.dispatch_fakes import make_config  # noqa: E402

GW = "ANTHROPIC_BASE_URL=https://GW.example:8443/v1\n"
KEY_ONLY = "GW_KEY=k-1\n"
OK = ""
KINDS = ("job", "job run_in", "pre_read", "safety_read", "hand_read")


def _job(cfg, settings):
    try:
        dispatch_job.route_check(cfg, {"model": "m"})
    except dispatch_job.JobError as exc:
        raise routes.RouteRefused(str(exc)) from None


SENDS = {
    "job": _job,
    "job run_in": _job,
    "pre_read": lambda cfg, s: dispatch_preread.argv(cfg, PreRead(model="m"), s),
    "safety_read": lambda cfg, s: dispatch_safety_read.argv(cfg, SafetyRead(on=True, model="m"), s),
    "hand_read": lambda cfg, s: dispatch_hand_read.argv(cfg, HandRead(on=True, model="m"), s),
}


class ClientHost(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.projects = self.root / "projects.json"
        self.env_file = self.root / "gateway.env"
        self.secret = self.root / "base.secret"
        live = route_default.live()
        live.__enter__()
        self.addCleanup(live.__exit__, None, None, None)

    def config(self, kind, file_text, secret, allow):
        self.projects.write_text(json.dumps({"projects": {"demo": {"repo": "x", "routes": {"allow": allow}}}}), encoding="utf-8")
        self.env_file.unlink(missing_ok=True)
        if file_text is not None:
            self.env_file.write_text(file_text, encoding="utf-8")
        secrets = ()
        if secret is not None:
            self.secret.write_text(secret, encoding="utf-8")
            secrets = (("ANTHROPIC_BASE_URL", str(self.secret)),)
        run_in = dispatch_iso.RunIn("docker", None, secrets, "/clones", image="img") if kind == "job run_in" else None
        return make_config(self.root, client="C:/bin/agent.exe", client_env=self.env_file, run_in=run_in, projects_file=self.projects)

    def test_the_client_check_asks_for_the_host_each_send_goes_to(self):
        """(case, env file text (None: no such file), inherited environment, run_in secret, allow lines, per kind: "" allowed
        or a part of the refusal). A read runs with the inherited environment alone; a job natively with it under the env
        file, and under run_in with the file and the secrets alone."""
        host_line, plain = "agent:m@gw.example", "agent:m"
        file_host = 'add "agent:m@gw.example"'
        cases = [
            ("no address", KEY_ONLY, {}, None, [plain], dict.fromkeys(KINDS, OK)),
            ("no address and only a host line", KEY_ONLY, {}, None, [host_line],
             dict.fromkeys(KINDS, 'add "agent:m" to its routes.allow')),
            ("a listed host in the env file", GW, {}, None, [host_line, plain], dict.fromkeys(KINDS, OK)),
            ("an unlisted host in the env file", GW, {}, None, [plain],
             {"job": file_host, "job run_in": file_host, "pre_read": OK, "safety_read": OK, "hand_read": OK}),
            ("an inherited listed host", KEY_ONLY, {"ANTHROPIC_BASE_URL": "https://gw.example"}, None, [host_line],
             {**dict.fromkeys(KINDS, OK), "job run_in": 'add "agent:m" to its routes.allow'}),
            ("an inherited unlisted host", KEY_ONLY, {"ANTHROPIC_BASE_URL": "http://other.example/v1"}, None, [host_line, plain],
             {**dict.fromkeys(KINDS, 'add "agent:m@other.example"'), "job run_in": OK}),
            ("the env file over the inherited host", GW, {"ANTHROPIC_BASE_URL": "http://other.example/v1"}, None, [host_line],
             {**dict.fromkeys(KINDS, OK), "pre_read": 'add "agent:m@other.example"', "safety_read": 'add "agent:m@other.example"',
              "hand_read": 'add "agent:m@other.example"'}),
            ("another address variable", "ANTHROPIC_VERTEX_BASE_URL=https://vx.example\n", {}, None, [plain],
             {**dict.fromkeys(KINDS, OK), "job": 'add "agent:m@vx.example"', "job run_in": 'add "agent:m@vx.example"'}),
            ("an unlisted host in a run_in secret", KEY_ONLY, {}, "https://sec.example/v1\n", [plain],
             {**dict.fromkeys(KINDS, OK), "job run_in": 'add "agent:m@sec.example"'}),
            ("an unreadable env file", None, {}, None, [plain, host_line],
             {**dict.fromkeys(KINDS, OK), "job": "cannot be read", "job run_in": "cannot be read"}),
            ("an env file with a line that is no NAME=value", "not a line\n", {}, None, [plain],
             {**dict.fromkeys(KINDS, OK), "job": "is not NAME=value", "job run_in": "is not NAME=value"}),
            ("an address with no host", "ANTHROPIC_BASE_URL=https:///v1\n", {}, None, [plain],
             {**dict.fromkeys(KINDS, OK), "job": "names no host", "job run_in": "names no host"}),
            ("an inherited address with a space", KEY_ONLY, {"ANTHROPIC_BASE_URL": "http://gw example"}, None, [plain],
             {**dict.fromkeys(KINDS, "names no host"), "job run_in": OK}),
            ("a provider switch that is off", KEY_ONLY, {"CLAUDE_CODE_USE_BEDROCK": "0"}, None, [plain], dict.fromkeys(KINDS, OK)),
            ("Foundry with only its resource name", KEY_ONLY,
             {"CLAUDE_CODE_USE_FOUNDRY": "1", "ANTHROPIC_FOUNDRY_RESOURCE": "res"}, None, [plain, "agent:m@res.example"],
             {**dict.fromkeys(KINDS, "cloud provider's host"), "job run_in": OK}),
        ]
        for i, (switch, base) in enumerate(client_adapter.PrintMode.provider_env.items()):
            cases += [
                (f"{switch} with no address", KEY_ONLY, {switch: "1"}, None, [plain],
                 {**dict.fromkeys(KINDS, "cloud provider's host"), "job run_in": OK}),
                (f"{switch} with {base}", KEY_ONLY, {switch: "1", base: f"https://p{i}.example"}, None, [f"agent:m@p{i}.example"],
                 {**dict.fromkeys(KINDS, OK), "job run_in": 'add "agent:m" to its routes.allow'}),
            ]
        for name, file_text, inherited, secret, allow, want in cases:
            for kind in KINDS:
                with self.subTest(name, kind=kind), mock.patch.dict(os.environ, inherited):
                    cfg = self.config(kind, file_text, secret, allow)
                    if want[kind] == OK:
                        SENDS[kind](cfg, self.root / "s.json")
                        continue
                    with self.assertRaises(routes.RouteRefused) as caught:
                        SENDS[kind](cfg, self.root / "s.json")
                    self.assertIn(want[kind], str(caught.exception))
                    self.assertIn("'demo'", str(caught.exception))
                    for value in ("k-1", "/v1"):
                        self.assertNotIn(value, str(caught.exception), "the refusal names the host, never the rest of the address")

    def test_a_host_line_is_a_valid_routes_line(self):
        self.assertEqual(routes.parse_block({"allow": ["agent:m@gw.example", "agent:m@::1"]}, "demo"),
                         ("agent:m@gw.example", "agent:m@::1"))
        for bad in ("agent:m@", "agent:m@gw example", "agent:@gw.example"):
            with self.subTest(bad), self.assertRaises(routes.RouteRefused):
                routes.parse_block({"allow": [bad]}, "demo")


SETTINGS_SENDS = {
    "job": lambda cfg, s, tree: _job_in(cfg, tree),
    "job run_in": lambda cfg, s, tree: _job_in(cfg, tree),
    "pre_read": lambda cfg, s, tree: dispatch_preread.argv(cfg, PreRead(model="m"), s, "", tree),
    "safety_read": lambda cfg, s, tree: dispatch_safety_read.argv(cfg, SafetyRead(on=True, model="m"), s, tree),
    "hand_read": lambda cfg, s, tree: dispatch_hand_read.argv(cfg, HandRead(on=True, model="m"), s, tree),
}


def _job_in(cfg, tree):
    try:
        dispatch_job.route_check(cfg, {"model": "m"}, tree)
    except dispatch_job.JobError as exc:
        raise routes.RouteRefused(str(exc)) from None


class SettingsEnvHost(unittest.TestCase):
    """The env block of each client settings file (user, project, local, managed) is read for the host, in the client's
    order, for a job (natively; under run_in the tree's files alone) and each read; a file there that cannot be read refuses."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.projects = self.root / "projects.json"
        self.tree = self.root / "tree"
        for name, value in (("home", staticmethod(lambda: self.root / "home")), ("managed_dirs", (self.root / "managed",))):
            patch = mock.patch.object(client_adapter.PrintMode, name, value)
            patch.start()
            self.addCleanup(patch.stop)
        live = route_default.live()
        live.__enter__()
        self.addCleanup(live.__exit__, None, None, None)

    def place(self, files):
        where = {"user": self.root / "home" / ".claude" / "settings.json",
                 "config dir": self.root / "cfg" / "settings.json",
                 "project": self.tree / ".claude" / "settings.json",
                 "local": self.tree / ".claude" / "settings.local.json",
                 "managed": self.root / "managed" / "managed-settings.json",
                 "managed drop-in": self.root / "managed" / "managed-settings.d" / "10-gw.json"}
        for name, body in files.items():
            path = where[name]
            path.parent.mkdir(parents=True, exist_ok=True)
            if body is DIR:
                path.mkdir()
            else:
                path.write_text(body if isinstance(body, str) else json.dumps({"env": body}), encoding="utf-8")

    def test_each_settings_files_env_block_is_read_for_the_host(self):
        """(case, files, inherited environment, allow lines, per kind: "" allowed or a part of the refusal); each case and
        kind in a folder of its own, so none reads another's files."""
        gw, other = {"ANTHROPIC_BASE_URL": "https://gw.example/v1"}, {"ANTHROPIC_BASE_URL": "https://other.example/v1"}
        host_line, plain, unlisted = "agent:m@gw.example", "agent:m", 'add "agent:m@other.example"'
        host_only = dict.fromkeys(KINDS, OK)
        tree_only = {**dict.fromkeys(KINDS, OK), "job run_in": unlisted}
        every = dict.fromkeys(KINDS, unlisted)
        cases = [
            ("a listed host in the project file", {"project": gw}, {}, [host_line], host_only),
            ("an unlisted host in the user file", {"user": other}, {}, [plain], {**every, "job run_in": OK}),
            ("an unlisted host in the project file", {"project": other}, {}, [plain], every),
            ("an unlisted host in the local file", {"local": other}, {}, [plain], every),
            ("an unlisted host in the managed file", {"managed": other}, {}, [plain], {**every, "job run_in": OK}),
            ("an unlisted host in a managed drop-in file", {"managed drop-in": other}, {}, [plain], {**every, "job run_in": OK}),
            ("CLAUDE_CONFIG_DIR's user file", {"config dir": other}, {"CLAUDE_CONFIG_DIR": "{root}/cfg"}, [plain],
             {**every, "job run_in": OK}),
            ("a settings file over the inherited host", {"user": other}, {"ANTHROPIC_BASE_URL": "https://gw.example"},
             [host_line, plain], {**every, "job run_in": OK}),
            ("local over project", {"project": gw, "local": other}, {}, [host_line], every),
            ("managed over local", {"local": other, "managed": gw}, {}, [host_line], tree_only),
            ("a provider switch in the project file", {"project": {"CLAUDE_CODE_USE_BEDROCK": True}}, {}, [plain],
             dict.fromkeys(KINDS, "cloud provider's host")),
            ("a project file that cannot be read", {"project": DIR}, {}, [plain], dict.fromkeys(KINDS, "cannot be read")),
            ("a user file that is not JSON", {"user": "{not json"}, {}, [plain],
             {**dict.fromkeys(KINDS, "is not a JSON object"), "job run_in": OK}),
            ("a managed file whose env is no object", {"managed": '{"env": ["ANTHROPIC_BASE_URL"]}'}, {}, [plain],
             {**dict.fromkeys(KINDS, "is not a JSON object"), "job run_in": OK}),
        ]
        for name, files, inherited, allow, want in cases:
            for kind in KINDS:
                with self.subTest(name, kind=kind), tempfile.TemporaryDirectory() as tmp, \
                        mock.patch.object(client_adapter.PrintMode, "managed_dirs", (Path(tmp) / "managed",)), \
                        mock.patch.dict(os.environ, {k: v.format(root=tmp) for k, v in inherited.items()}):
                    self.root, self.projects, self.tree = Path(tmp), Path(tmp) / "projects.json", Path(tmp) / "tree"
                    self.place(files)
                    self.projects.write_text(json.dumps({"projects": {"demo": {"repo": "x", "routes": {"allow": allow}}}}),
                                             encoding="utf-8")
                    run_in = dispatch_iso.RunIn("docker", None, (), "/clones", image="img") if kind == "job run_in" else None
                    cfg = make_config(self.root, client="C:/bin/agent.exe", run_in=run_in, projects_file=self.projects)
                    args = (cfg, self.root / "s.json", self.tree)
                    if want[kind] == OK:
                        SETTINGS_SENDS[kind](*args)
                        continue
                    with self.assertRaises(routes.RouteRefused) as caught:
                        SETTINGS_SENDS[kind](*args)
                    self.assertIn(want[kind], str(caught.exception))
                    self.assertIn("'demo'", str(caught.exception))
                    self.assertNotIn("/v1", str(caught.exception), "the refusal names the host, never the rest of the address")

    def test_a_check_with_no_tree_yet_reads_no_project_file(self):
        """A job's early checks (the plan, a round before its worktree is made) know no tree: the start's own check reads it."""
        self.place({"project": {"ANTHROPIC_BASE_URL": "https://other.example"}})
        self.projects.write_text(json.dumps({"projects": {"demo": {"repo": "x", "routes": {"allow": ["agent:m"]}}}}), encoding="utf-8")
        cfg = make_config(self.root, client="C:/bin/agent.exe", projects_file=self.projects)
        dispatch_job.route_check(cfg, {"model": "m"})
        with self.assertRaises(dispatch_job.JobError):
            dispatch_job.route_check(cfg, {"model": "m"}, self.tree)

    def test_a_hand_read_in_a_tree_whose_project_file_names_an_unlisted_host_fails_at_no_cost(self):
        """The check before the tree is made reads no project file; the read's own check in the tree refuses before the client."""
        from tests.test_dispatch_hand_read import FakeClient, answer, git_run
        self.projects.write_text(json.dumps({"projects": {"demo": {"repo": "x", "routes": {"allow": ["agent:opus"]}}}}),
                                 encoding="utf-8")
        cfg = make_config(self.root, client="C:/bin/agent.exe", trunk="dev", projects_file=self.projects,
                          hand_read=HandRead(on=True, max_cost_usd=2.0))
        git = git_run()

        def run(argv, **kw):
            done = git(argv, **kw)
            if argv[3:5] == ["worktree", "add"]:
                self.tree = Path(argv[-2])
                self.place({"project": {"ANTHROPIC_BASE_URL": "https://other.example/v1"}})
            return done

        client = FakeClient(answer([]))
        got = dispatch_hand_read.at_head(cfg, {"branch": "dispatch/x"}, 7, "b" * 40, {"cost": 0.0}, run, client,
                                         lambda c, pr: "")
        self.assertEqual((got["state"], got["cost"], client.calls), (dispatch_hand_read.FAILED, 0.0, []))
        self.assertIn('add "agent:opus@other.example"', got["note"])


DIR = object()


class PlanPrintsTheHostLine(unittest.TestCase):
    def test_python_m_tasks_routes_prints_a_jobs_host_line_and_a_reads_own(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            path, env_file = root / "projects.json", root / "gateway.env"
            path.write_text(json.dumps({"projects": {"demo": {"routes": {"allow": ["agent:fix"]}}}}), encoding="utf-8")
            env_file.write_text(GW, encoding="utf-8")
            cfg = make_config(root, fix_models=("fix",), pre_read=PreRead(model="pre"), client_env=env_file, projects_file=path)
            board = SimpleNamespace(dir=root / "tasks", projects_file=path)
            off = mock.patch("tasks.escape_loop.settings", return_value={"on": False})
            off.start()
            self.addCleanup(off.stop)
            with mock.patch.object(dispatch_config, "load", return_value=cfg), \
                    mock.patch.object(routes_plan, "ENV_SOURCES", {}), contextlib.redirect_stdout(io.StringIO()) as said:
                code = routes_plan.command(board, lambda c: ["queued"])
            out = json.loads(said.getvalue())["demo"]
            self.assertEqual(code, 0, said.getvalue())
            self.assertEqual(out["missing"], ["agent:fix@gw.example", "agent:pre", "agent:queued@gw.example"])
            env_file.unlink()
            with mock.patch.object(dispatch_config, "load", return_value=cfg), \
                    mock.patch.object(routes_plan, "ENV_SOURCES", {}), contextlib.redirect_stdout(io.StringIO()) as said:
                self.assertEqual(routes_plan.command(board, lambda c: ["queued"]), 1, "an env file that cannot be read leaves the block short")
            self.assertTrue(any("cannot be read" in u for u in json.loads(said.getvalue())["demo"]["unread"]))


if __name__ == "__main__":
    unittest.main()
