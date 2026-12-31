"""tasks/routes.py: the route of a command, URL and worker, the allow line, and every refusal but loopback naming the line to add."""

import clean_env  # noqa: F401  # isort: skip
import json
import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from tasks import routes  # noqa: E402
from tests import route_default  # noqa: E402

NO_BLOCK = object()


class Shapes(unittest.TestCase):
    def test_a_command_url_and_worker_name_give_their_route(self):
        cases = [
            ("a client by its file name", routes.command_route(["C:/Tools/Agent.EXE", "-p", "--model", "opus"]), ("agent", "opus")),
            ("a script client", routes.command_route(["/usr/bin/review.py", "--model=m1"]), ("review", "m1")),
            ("a base URL is a local route", routes.command_route(["cli", "--base-url=http://Models.LAN:8000/v1", "--model", "m"]),
             ("local@models.lan", "m")),
            ("no model", routes.command_route(["cli", "--print"]), ("cli", "")),
            ("a module past the interpreter", routes.command_route(["python.exe", "-I", "-m", "tools.chat_cli", "--model", "m"]),
             ("chat_cli", "m")),
            ("a script past the interpreter", routes.command_route(["py", "scripts/openai_chat_cli.py", "--base-url",
                                                                    "https://api.example.com/v1", "--model", "m"]),
             ("local@api.example.com", "m")),
            ("the chat CLI's URL from the environment", routes.command_route(
                ["python", "scripts/openai_chat_cli.py", "--model", "m"], {"OPENAI_BASE_URL": "http://GPU-box:8000/v1"}),
             ("local@gpu-box", "m")),
            ("the chat CLI with no URL", routes.command_route(["python", "scripts/openai_chat_cli.py", "--model", "m"], {}),
             ("openai_chat_cli", "m")),
            ("no command", routes.command_route([]), ("", "")),
            ("a URL", routes.local_route("http://127.0.0.1:11434/api/chat"), "local@127.0.0.1"),
            ("a bare host", routes.local_route("gpu-box:11434/api"), "local@gpu-box"),
            ("an IPv6 URL", routes.local_route("http://[::1]:8000/v1"), "local@::1"),
            ("a local line", routes.entry("local@gpu-box", "qwen"), "local:qwen@gpu-box"),
            ("a client line", routes.entry("agent", "opus"), "agent:opus"),
            ("a worker by its letters", routes.worker_line("stdio-ab12"), ["worker:stdio"]),
            ("a pattern", routes.worker_family("stdio*"), "stdio"),
            ("a name with no letter first", routes.worker_line("7-up"), []),
        ]
        for name, got, want in cases:
            with self.subTest(name):
                self.assertEqual(got, want)

    def test_only_localhost_and_a_loopback_address_are_loopback(self):
        for host, want in (("localhost", True), ("LOCALHOST", True), ("127.0.0.1", True), ("127.8.0.2", True), ("[::1]", True),
                           ("gpu-box", False), ("localhost.lan", False), ("0.0.0.0", False), ("", False)):
            with self.subTest(host):
                self.assertEqual(routes.is_loopback(host), want)


class Allowed(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "projects.json"
        live = route_default.live()
        live.__enter__()
        self.addCleanup(live.__exit__, None, None, None)

    def write(self, block, text=None):
        entry = {"repo": "x"} if block is NO_BLOCK else {"repo": "x", "routes": block}
        self.path.write_text(text if text is not None else json.dumps({"projects": {"demo": entry}}), encoding="utf-8")

    def test_a_listed_route_or_loopback_is_allowed_and_every_other_send_is_refused_with_the_line_to_add(self):
        listed = {"allow": ["agent:opus", "local:qwen@gpu-box", "worker:stdio"]}
        cases = [
            ("a listed client model", listed, "demo", "agent", "opus", "agent:opus"),
            ("a listed named host", listed, "demo", "local@gpu-box", "qwen", "local:qwen@gpu-box"),
            ("a listed worker", listed, "demo", "worker", "stdio", "worker:stdio"),
            ("loopback with no block", NO_BLOCK, "demo", "local@127.0.0.1", "qwen", "local:qwen@127.0.0.1"),
            ("loopback for no project", NO_BLOCK, None, "local@localhost", "qwen", "local:qwen@localhost"),
            ("loopback with no model", NO_BLOCK, "demo", "local@::1", "", "local:@::1"),
            ("loopback in an unreadable file", None, "demo", "local@127.0.0.1", "qwen", "local:qwen@127.0.0.1"),
            ("an unlisted model", listed, "demo", "agent", "sonnet",
             ["'demo'", "sonnet", "route agent", 'add "agent:sonnet" to its routes.allow']),
            ("an unlisted worker", listed, "demo", "worker", "pool", ["'demo'", 'add "worker:pool"']),
            ("a named host is not loopback", {"allow": ["local:qwen@localhost"]}, "demo", "local@gpu-box", "qwen",
             ["'demo'", "route local@gpu-box", 'add "local:qwen@gpu-box"']),
            ("the same model on another host", listed, "demo", "local@gpu-box-2", "qwen", ['add "local:qwen@gpu-box-2"']),
            ("no block", NO_BLOCK, "demo", "agent", "opus",
             ["'demo' has no routes block", "opus on route agent", '"routes": {"allow": ["agent:opus"]}']),
            ("an empty list", {"allow": []}, "demo", "agent", "opus", ['add "agent:opus"']),
            ("no model", listed, "demo", "agent", "", ["'demo'", "route agent", "names no model", '"agent:<model>"']),
            ("no project", listed, None, "agent", "opus", ["no project is named", "opus on route agent", '"agent:opus"']),
            ("an unknown project", listed, "other", "agent", "opus", ["'other' is not in"]),
        ]
        for name, block, project, route, model, want in cases:
            with self.subTest(name):
                if block is None:
                    self.path.unlink(missing_ok=True)
                else:
                    self.write(block)
                if isinstance(want, str):
                    self.assertEqual(routes.allowed(project, route, model, self.path), want)
                    self.assertEqual(routes.refused(project, route, model, self.path), "")
                    continue
                with self.assertRaises(routes.RouteRefused) as caught:
                    routes.allowed(project, route, model, self.path)
                for part in want:
                    self.assertIn(part, str(caught.exception))
                self.assertEqual(routes.refused(project, route, model, self.path), str(caught.exception))

    def test_a_block_of_another_shape_or_a_file_that_cannot_be_read_refuses_the_whole_project(self):
        cases = [
            ("a list", ["agent:opus"], None, "routes takes"),
            ("allow not a list", {"allow": "agent:opus"}, None, "routes takes"),
            ("a key beside allow", {"allow": ["agent:opus"], "deny": []}, None, "routes takes"),
            ("a line with a space", {"allow": ["agent:opus", "agent opus"]}, None, "routes takes"),
            ("a local line with no host", {"allow": ["agent:opus", "local:qwen"]}, None, "routes takes"),
            ("a line that is not text", {"allow": ["agent:opus", 5]}, None, "routes takes"),
            ("a client line with a host", {"allow": ["agent:opus@gpu-box"]}, None, "routes takes"),
            ("no such file", None, None, "cannot be read"),
            ("not JSON", NO_BLOCK, "{not json", "cannot be read"),
            ("no projects map", NO_BLOCK, json.dumps({"projects": []}), "is not in"),
        ]
        for name, block, text, want in cases:
            with self.subTest(name):
                if block is None and text is None:
                    self.path.unlink(missing_ok=True)
                else:
                    self.write(block, text)
                with self.assertRaisesRegex(routes.RouteRefused, want) as caught:
                    routes.allowed("demo", "agent", "opus", self.path)
                for part in ("'demo'", "loopback", "opus on route agent", '"routes": {"allow": ["agent:opus"]}'):
                    self.assertIn(part, str(caught.exception))

    def test_a_send_not_handed_its_project_takes_the_one_sending_for_names_and_none_outside(self):
        self.assertIsNone(routes.current())
        with routes.sending_for("demo"):
            self.assertEqual(routes.current(), "demo")
            with routes.sending_for("other"):
                self.assertEqual(routes.current(), "other")
            self.assertEqual(routes.current(), "demo")
        self.assertIsNone(routes.current())


if __name__ == "__main__":
    unittest.main()
