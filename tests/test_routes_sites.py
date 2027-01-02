"""Each send site refuses with no block or an unlisted model and sends once listed; a scan finds a send with no check."""

import clean_env  # noqa: F401  # isort: skip
import ast
import contextlib
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

TESTS = Path(__file__).resolve().parent
REPO_ROOT = TESTS.parent
for p in (REPO_ROOT, TESTS):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from llmorch import agent_client, hosted_check  # noqa: E402
from tasks import (  # noqa: E402
    dispatch,
    dispatch_admit,
    dispatch_env,
    dispatch_hand_read,
    dispatch_job,
    dispatch_preread,
    dispatch_run,
    dispatch_safety_read,
    escape_label,
    pool_budget,
    pr_shadow,
    routes,
    verify_run,
    worker_pool,
)
from tasks.board import TaskError  # noqa: E402
from tasks.dispatch_config import HandRead, PreRead, SafetyRead  # noqa: E402
from tests import dispatch_fakes, route_default  # noqa: E402
from tests.dispatch_fakes import FakeHub, make_config, raw_pull  # noqa: E402
from tests.test_dispatch_admit import TODAY  # noqa: E402
from tests.test_dispatch_owns import Base, job  # noqa: E402
from tests.test_tasks import BoardTestCase  # noqa: E402

MODEL = "fable-x"
OTHER = "agent:sonnet"
HOST = "http://gpu-box:11434/api/chat"
HEAD = "a" * 40
CLI_OK = {"is_error": False, "subtype": "success", "result": json.dumps({"verdict": "supported", "reason": "r"}),
          "total_cost_usd": 0.0, "num_turns": 1, "modelUsage": {MODEL: {}}}


def write_block(path: Path, allow, entry=None) -> None:
    """projects.json with the demo project, its routes block listing allow (no block for None)."""
    data = json.loads(path.read_text(encoding="utf-8")) if entry is None and path.exists() else {"projects": {"demo": entry or {}}}
    demo = data["projects"]["demo"]
    demo.pop("routes", None)
    if allow is not None:
        demo["routes"] = {"allow": list(allow)}
    path.write_text(json.dumps(data), encoding="utf-8")


def live(case: unittest.TestCase) -> None:
    """The real check for the rest of the test."""
    ctx = route_default.live()
    ctx.__enter__()
    case.addCleanup(ctx.__exit__, None, None, None)


class ThreeCases:
    """A site's send under no block, the line unlisted (other listed instead) and the line listed: refused twice, naming
    the project and the line, with nothing sent, then sent."""

    def three(self, send, line, other=OTHER, first=None):
        for name, allow in (("no block", None), ("unlisted", [other]), ("listed", [other, line])):
            with self.subTest(name):
                write_block(self.path, allow)
                before = len(self.sent)
                why = send()
                if name == "listed":
                    self.assertGreater(len(self.sent), before, why)
                    continue
                self.assertEqual(len(self.sent), before, f"{name}: sent anyway")
                self.assertIn("'demo'", why)
                self.assertIn(first if name == "no block" and first else line, why)


class Sites(ThreeCases, unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.path = self.root / "projects.json"
        self.cfg = make_config(self.root, projects_file=self.path)
        self.sent = []
        for patcher in (mock.patch.dict(os.environ, {"LLMORCH_PROJECTS_FILE": str(self.path)}),
                        mock.patch.dict(agent_client.PROVIDERS["ollama"], {"url": HOST})):
            patcher.start()
            self.addCleanup(patcher.stop)
        live(self)

    @staticmethod
    def refusal(send, *errors):
        """The refusal send raises, "" when it returns."""
        try:
            send()
        except (routes.RouteRefused, *errors) as exc:
            return str(exc)
        return ""

    def test_a_job_start_and_each_read_send_only_a_listed_model_on_the_client(self):
        rec = job(model=MODEL)
        settings = self.root / "settings.json"
        sites = {
            "job start": lambda: dispatch_job.argv(self.cfg, rec, dispatch_env.paths(self.cfg, rec)),
            "pre-read": lambda: dispatch_preread.argv(self.cfg, PreRead(model=MODEL), settings),
            "safety read": lambda: dispatch_safety_read.argv(self.cfg, SafetyRead(model=MODEL), settings),
            "hand read": lambda: dispatch_hand_read.argv(self.cfg, HandRead(model=MODEL), settings),
        }
        for name, argv in sites.items():
            with self.subTest(name):
                self.three(lambda argv=argv: self.refusal(lambda: self.sent.append(argv()), dispatch_job.JobError), f"agent:{MODEL}")

    def test_the_reader_providers_post_goes_only_to_a_listed_host_and_loopback_needs_no_line(self):
        def send():
            with mock.patch("requests.post", side_effect=lambda *a, **k: self.sent.append(k["json"]) or mock.Mock()), \
                    mock.patch.object(agent_client, "_guard"), routes.sending_for("demo"):
                reason = agent_client._attempt(agent_client.PROVIDERS["ollama"], {"model": MODEL, "messages": []}, None, 5)[3]
            return reason if reason.startswith(agent_client.ROUTE_REFUSED) else ""

        self.three(send, f"local:{MODEL}@gpu-box")
        write_block(self.path, None)
        with mock.patch.dict(agent_client.PROVIDERS["ollama"], {"url": "http://127.0.0.1:11434/api/chat"}):
            send()
        self.assertEqual(len(self.sent), 2, "a loopback post is sent with no block")

    def test_the_hosted_check_and_the_labeler_send_only_a_listed_command(self):
        def ran(argv, **kw):
            self.sent.append(argv)
            return SimpleNamespace(stdout=b"{}", returncode=0)

        def hosted():
            with mock.patch.object(hosted_check.config, "HOSTED_CHECK_COMMAND", ["checker", "--model", MODEL, "{system_file}"]), \
                    mock.patch.object(hosted_check.job_guard, "check_command"), \
                    mock.patch.object(hosted_check.subprocess, "run", side_effect=ran), routes.sending_for("demo"):
                return self.refusal(lambda: hosted_check.run_cli("system", "user"))

        def labeler():
            with mock.patch.object(escape_label.subprocess, "run", side_effect=ran), routes.sending_for("demo"):
                return self.refusal(lambda: escape_label.command_runner(["labeler", "--model", MODEL, "{system_file}"])("s", "u"))

        for name, send, line in (("hosted check", hosted, f"checker:{MODEL}"), ("labeler", labeler, f"labeler:{MODEL}")):
            with self.subTest(name):
                self.three(send, line)

    def test_the_shadow_checks_post_only_to_a_listed_host_and_worker(self):
        def local():
            entry = {"items": []}
            with mock.patch.object(pr_shadow.config, "SHADOW_LOCAL_MODEL", MODEL), routes.sending_for("demo"):
                pr_shadow.local_step(entry, [{"finding": 1, "blocker": "b"}], lambda item: ("diff", "pack"), lambda: None,
                                     runner=lambda system, user: self.sent.append(user) or CLI_OK,
                                     guarded=contextlib.nullcontext, budget_s=60.0)
            return entry["items"][0].get("error") or ""

        def lumo():
            entry = {"items": []}
            post = pr_shadow.Lumo(post=lambda b: self.sent.append(b) or "task_1", answer=lambda t: {"verdict": pr_shadow.PENDING})
            with routes.sending_for("demo"):
                pr_shadow.lumo_step(entry, [{"finding": 1, "blocker": "b"}], post, lambda: None)
            return entry["items"][0].get("error") or ""

        with self.subTest("local"):
            self.three(local, f"local:{MODEL}@gpu-box")
        for name, allow, refused in (("a host's server under no block", None, True), ("unlisted", [OTHER], True),
                                     ("listed", [OTHER, f"local:{MODEL}@gpu-box"], False)):
            with self.subTest(name), routes.sending_for("demo"):
                write_block(self.path, allow)
                why = pr_shadow.server_refused(MODEL)(HOST)
                self.assertEqual((bool(why), "gpu-box" in why), (refused, False), why)
        with self.subTest("lumo: worker:stdio, a local client's line, does not open it alone"):
            self.three(lumo, "worker:lumo", other="worker:stdio", first="worker:stdio")

    def spec(self):
        return pool_budget.PoolSpec(command=("model-cli", "--print", "--model", pool_budget.MODEL_SLOT), strong=MODEL,
                                    light=MODEL, strong_paths=(), prefix="pool-", limits=None)

    def test_the_pool_asks_and_reads_only_on_a_listed_command_and_worker_family(self):
        def ran(argv, **kw):
            self.sent.append(argv)
            return SimpleNamespace(returncode=0, stdout=json.dumps(CLI_OK).encode(), stderr=b"")

        def ask():
            with routes.sending_for("demo"):
                return self.refusal(lambda: worker_pool.ask(self.spec(), MODEL, "text", run=ran), worker_pool.PoolError)

        def claimed(task_id, worker):
            self.sent.append(worker)
            raise TaskError("claimed elsewhere")

        board = SimpleNamespace(projects_file=self.path, claim=claimed)
        row = {"task_id": "task_7", "poster": "pr-7", "side": None, "commit": HEAD}

        def read():
            out = worker_pool.read_one(board, "demo", self.spec(), row, MODEL)
            return "" if out["why"] == "claimed elsewhere" else out["why"]

        with self.subTest("ask"):
            self.three(ask, f"model-cli:{MODEL}")
        with self.subTest("read"):
            self.three(read, f"model-cli:{MODEL}", other="worker:pool", first="worker:pool")

    def test_the_verifier_sends_only_a_listed_command(self):
        proj = SimpleNamespace(name="demo")

        def send():
            with mock.patch.object(verify_run.repro_runner, "worktree", side_effect=lambda *a: self.sent.append(a) or
                                   contextlib.nullcontext((None, self.root))), \
                    mock.patch.object(verify_run, "_call", return_value={}):
                out = verify_run.cli_worker(proj, HEAD, "subject", "diff", command=("verifier", "--model", MODEL, "{system_file}"),
                                            pass_hosts="")
            return out.get("error", "") if "demo" in out.get("error", "") else ""

        self.three(send, f"verifier:{MODEL}")


class Claims(ThreeCases, BoardTestCase):
    def setUp(self):
        super().setUp()
        self.path, self.sent = self.projects, []
        live(self)

    def claim(self):
        try:
            self.sent.append(self.board.claim(self.post(), "stdio-ab12"))
        except TaskError as exc:
            return str(exc)
        return ""

    def test_a_board_claim_is_made_only_by_a_listed_worker_family(self):
        self.three(self.claim, "worker:stdio")


class FixModels(Base):
    def test_a_fix_round_starts_only_on_a_listed_model_fix_models_included(self):
        path = self.root / "projects.json"
        live(self)
        first = job(kind="fix", round=1, state="held", pr=7, head=HEAD)
        for name, allow, want in (("no block", None, "has no routes block"), ("unlisted", ["agent:sonnet"], 'add "agent:opus"'),
                                  ("listed", ["agent:sonnet", "agent:opus"], "fix job 2 for #7 started on opus")):
            with self.subTest(name):
                write_block(path, allow)
                self.cfg = make_config(self.root, state_dir=self.root / name, fix_models=("sonnet", "opus"), projects_file=path)
                self.popen.reset_mock()
                records = self.keep(job(state="held", pr=7, head=HEAD), first)
                said = dispatch_run.start_fix(self.cfg, FakeHub(raw_pull()), records[-1], records, "red", self.notify, self.popen)
                self.assertIn(want, said)
                self.assertEqual(self.popen.called, name == "listed")


class Plan(unittest.TestCase):
    def test_dispatch_plan_names_a_refused_route_and_the_line_to_add(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        path = Path(tmp.name) / "projects.json"
        cfg = make_config(Path(tmp.name), projects_file=path)
        live(self)
        for patcher in (mock.patch("tasks.dispatch.lines_of", return_value=["- Cache the index [ready: sonnet low slug=cache]"]),
                        mock.patch("tasks.stop_writes.reason", return_value=None)):
            patcher.start()
            self.addCleanup(patcher.stop)
        for name, allow, want in (("no block", None, "'demo' has no routes block"), ("unlisted", ["agent:opus"], 'add "agent:sonnet"'),
                                  ("listed", ["agent:sonnet"], None)):
            with self.subTest(name):
                write_block(path, allow)
                said = []
                admission = dispatch_admit.Admission(cfg, None, lambda c, since: ([], "f" * 40), TODAY, {})
                dispatch.show_plan(cfg, [], said.append, 64.0, machine=lambda c: None, admit=admission.hold)
                line = next(s for s in said if s.startswith("cache:"))
                ran = dispatch_job.would_run(cfg, job())
                self.assertTrue(ran.startswith("would run:" if want is None else "would not run x: project 'demo'"), ran)
                if want is None:
                    self.assertNotIn("not admitted", line)
                else:
                    self.assertIn("-> blocked: not admitted: project 'demo'", line)
                    self.assertIn(want, line)


SCANNED = ("agent_tools", "eval_harness", "llmorch", "mcp_server", "plugin", "scripts", "tasks")
CHECKS = {"allowed", "client_send", "client_refused", "route_check", "refused", "route_refused"}
EXEMPT = {
    ("llmorch/agent_client.py", "unload_models"): "an unload names a loaded model and sends no text",
    ("eval_harness/raw_call.py", "unload"): "raw_call posts only to OLLAMA, a loopback URL (checked below)",
    ("eval_harness/raw_call.py", "review"): "raw_call posts only to OLLAMA, a loopback URL (checked below)",
    ("eval_harness/raw_call.py", "chat"): "raw_call posts only to OLLAMA, a loopback URL (checked below)",
    ("tasks/worker_pool.py", "pool_argv"): "builds the pool's command, which ask and route_refused check",
    ("tasks/verify_run.py", "_argv"): "builds the verifier's command, which cli_worker, its one caller, checks first",
    ("tasks/routes_plan.py", "_pool_route"): "names the pool's route for the plan and sends nothing",
}


def send_kind(node: ast.AST):
    """What a node sends to a model, or None: a headless client's command line, a post to a model server, a command
    given its system file, the pool's command, or a Lumo post."""
    if isinstance(node, ast.Attribute) and node.attr == "MODEL_SLOT":
        return "the pool's model slot"
    if not isinstance(node, ast.Call):
        return None
    func = node.func
    name = func.attr if isinstance(func, ast.Attribute) else func.id if isinstance(func, ast.Name) else ""
    owner = func.value.id if isinstance(func, ast.Attribute) and isinstance(func.value, ast.Name) else ""
    if name in ("job_argv", "read_argv") and isinstance(func, ast.Attribute):
        return "a headless client's command line"
    if name == "post" and owner in ("requests", "lumo"):
        return "a post to a model server" if owner == "requests" else "a Lumo check's post"
    if name == "replace" and node.args and isinstance(node.args[0], ast.Constant) and node.args[0].value == "{system_file}":
        return "a command given its system file"
    if name == "pool_argv":
        return "the pool's command"
    return None


def unchecked(source: str, rel: str):
    """Each send in the source whose innermost function calls none of the checks (and is not exempt): rel:func:line kind."""
    out = []

    def visit(node, func):
        kind = send_kind(node)
        if kind and (rel, func.name if func else "") not in EXEMPT:
            checked = func is not None and any(
                isinstance(c, ast.Call) and (c.func.attr if isinstance(c.func, ast.Attribute) else getattr(c.func, "id", "")) in CHECKS
                for c in ast.walk(func))
            if not checked:
                out.append(f"{rel}:{func.name if func else '<module>'}:{node.lineno} {kind}")
        for child in ast.iter_child_nodes(node):
            visit(child, child if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)) else func)

    visit(ast.parse(source), None)
    return out


class EverySendChecks(unittest.TestCase):
    def test_the_scan_finds_a_send_that_skips_the_check(self):
        cases = [
            ("a client read", "def read(cfg):\n    return adapter.read_argv(cfg.client, 'm')\n", 1),
            ("a post", "def go(url):\n    import requests\n    return requests.post(url, json={})\n", 1),
            ("a system file", "def run(c):\n    return [a.replace('{system_file}', 'f') for a in c]\n", 1),
            ("the pool's command", "def ask(spec):\n    return pool_argv(spec, 'm')\n", 1),
            ("an inner runner", "def runner(c):\n    routes.allowed(None, 'r', 'm')\n    def run():\n        lumo.post(1)\n"
                                "    return run\n", 1),
            ("checked", "def read(cfg):\n    routes.client_send(cfg, 'm')\n    return adapter.read_argv(cfg.client, 'm')\n", 0),
            ("at module level", "import requests\nrequests.post('u')\n", 1),
            ("no send", "def plain():\n    return requests.get('u')\n", 0),
        ]
        for name, source, want in cases:
            with self.subTest(name):
                self.assertEqual(len(unchecked(source, "x.py")), want, unchecked(source, "x.py"))

    def test_every_send_in_the_code_calls_the_check(self):
        found = []
        for folder in SCANNED:
            for path in sorted((REPO_ROOT / folder).rglob("*.py")):
                found += unchecked(path.read_text(encoding="utf-8"), path.relative_to(REPO_ROOT).as_posix())
        self.assertEqual(found, [], "a send with no tasks/routes check: call routes.allowed (or client_send) where it sends")

    def test_each_exemption_still_names_a_send_and_raw_calls_url_is_loopback(self):
        from eval_harness import raw_call

        self.assertTrue(routes.is_loopback(routes.local_route(raw_call.OLLAMA)[len(routes.LOCAL) + 1:]))
        for rel, func in EXEMPT:
            with self.subTest(f"{rel}:{func}"):
                tree = ast.parse((REPO_ROOT / rel).read_text(encoding="utf-8"))
                node = next(n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef) and n.name == func)
                self.assertTrue(any(send_kind(n) for n in ast.walk(node)), "the exemption no longer names a send: drop it")

    def test_a_board_claim_asks_the_check(self):
        tree = ast.parse((REPO_ROOT / "tasks" / "board.py").read_text(encoding="utf-8"))
        held = next(n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef) and n.name == "_claim_held")
        self.assertIn("allowed", {c.func.attr for c in ast.walk(held) if isinstance(c, ast.Call) and isinstance(c.func, ast.Attribute)})


def setUpModule():
    dispatch_fakes.unguarded()


if __name__ == "__main__":
    unittest.main()
