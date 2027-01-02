"""tasks/routes_plan.py (`python -m tasks routes`): each project's block from every source it sends to now, the lines it lacks, the sources it could not read, and a plan source behind every checked send site."""

import clean_env  # noqa: F401  # isort: skip
import ast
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

from llmorch import agent_client, config  # noqa: E402
from tasks import dispatch_config, pool_budget, routes_plan  # noqa: E402
from tasks.dispatch_config import HandRead, PreRead, SafetyRead, Saver  # noqa: E402
from tasks.projects import ProjectError  # noqa: E402
from tests.dispatch_fakes import make_config  # noqa: E402

SHARED = ["local:qwen@gpu-box"]
GPU = "http://gpu-box:11434/api/chat"
ENV = {"SHADOW_LOCAL_MODEL": "qwen-s", "SHADOW_CHECKERS": ("lumo", "local"), "HOSTED_CHECK_COMMAND": ["checker", "--model", "m"],
       "VERIFY_COMMAND": ("verifier", "--model", "v", "{system_file}"), "M54_LABELER_COMMAND": ["m54-cli", "--model", "l"]}
OFF = {"SHADOW_CHECKERS": (), "HOSTED_CHECK_COMMAND": [], "VERIFY_COMMAND": (), "M54_LABELER_COMMAND": []}


def environment(values, url=GPU, models=None):
    """config and the reader provider's URL as values, url and models give them."""
    stack = contextlib.ExitStack()
    stack.enter_context(mock.patch.dict(config.MODELS, models or {"reviewer": "qwen-r"}, clear=True))
    stack.enter_context(mock.patch.dict(agent_client.PROVIDERS["ollama"], {"url": url}))
    for name, value in values.items():
        stack.enter_context(mock.patch.object(config, name, value))
    return stack


class Plan(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.path = self.root / "projects.json"
        self.path.write_text(json.dumps({"projects": {
            "demo": {"routes": {"allow": ["agent:sonnet", "kept:old"]}, "pool": {}, "repro": {}},
            "bare": {}, "bad": {"routes": {"allow": "agent:sonnet"}}}}), encoding="utf-8")
        tasks = self.root / "tasks"
        tasks.mkdir()
        for n, project, worker, held in ((1, "demo", "stdio-ab12", None), (2, "bare", None, None), (3, "other", "zed-1", ["yak*"]),
                                         (4, "demo", None, ["tribunal*"])):
            (tasks / f"task_{n}.json").write_text(json.dumps({"project": project, "claim": {"worker": worker} if worker else None,
                                                              "workers": held}), encoding="utf-8")
        (tasks / "task_5.json").write_text("{torn", encoding="utf-8")
        self.board = SimpleNamespace(dir=tasks, projects_file=self.path)
        self.cfg = make_config(self.root, fix_models=("sonnet", "opus"), pre_read=PreRead(model="fable"),
                               safety_read=SafetyRead(on=False, model="off-model"), hand_read=HandRead(on=True, model="opus-h"),
                               saver=Saver(model="haiku"))
        side = pool_budget.Route(("side-cli", "--model", pool_budget.MODEL_SLOT, "--max-tokens", "9"), "r1", (), 9, 1.0)
        self.spec = pool_budget.PoolSpec(command=("model-cli", "--model", pool_budget.MODEL_SLOT), strong="s1", light="l1",
                                         strong_paths=(), prefix="pool-", limits=None, route=side)
        self.label = {"on": True, "lumo_command": ["labeler", "--model", "m9", "{system_file}"], "routes": ["lumo"]}
        self.patch(dispatch_config, "load", self.load)
        self.patch(pool_budget, "pool_spec", lambda board, name: self.spec)
        self.patch("tasks.escape_loop", "settings", lambda board, name: self.label if name == "demo" else {"on": False})

    def patch(self, owner, name, side_effect):
        patcher = (mock.patch(f"{owner}.{name}", side_effect=side_effect) if isinstance(owner, str)
                   else mock.patch.object(owner, name, side_effect=side_effect))
        patcher.start()
        self.addCleanup(patcher.stop)

    def load(self, name, path):
        if name != "demo":
            raise dispatch_config.NoDispatch(f"project {name!r} has no dispatch block")
        return self.cfg

    def project(self, queued=lambda cfg: ["sonnet", "fable-5"]):
        entry = json.loads(self.path.read_text(encoding="utf-8"))["projects"]["demo"]
        return routes_plan.Project("demo", entry, self.path, self.board, queued)

    def test_each_source_gives_the_lines_of_its_sends(self):
        cases = {
            "dispatch client": ["agent:sonnet", "agent:opus", "agent:haiku", "agent:fable", "agent:opus-h"],
            "queue": ["agent:sonnet", "agent:fable-5"],
            "pool": ["worker:pool", "model-cli:s1", "model-cli:l1"],
            "pool side route": ["side-cli:r1"],
            "board": ["worker:stdio", "worker:tribunal"],
            "escape labeler": ["labeler:m9"],
            "m63 repro": ["verifier:sonnet"],
            "reader providers": ["local:qwen-r@gpu-box"],
            "local shadow": ["local:qwen-s@gpu-box"],
            "lumo shadow": ["worker:stdio", "worker:lumo"],
            "hosted check": ["checker:m"],
            "verifier": ["verifier:v"],
            "m54 labeler": ["m54-cli:l"],
            "review host": ["local:qwen-s@gpu2.lan"],
        }
        self.assertEqual(sorted(cases), sorted(routes_plan.SOURCES), "a plan source with no case here, or a case with no source")
        p = self.project()
        with environment(ENV), mock.patch.dict(os.environ, self.review_hosts()):
            for name, want in cases.items():
                with self.subTest(name):
                    source = routes_plan.PROJECT_SOURCES.get(name)
                    at = p if name != "review host" else routes_plan.Project("demo", {"profile": "p"}, self.path, self.board, p.queued)
                    self.assertEqual(source(at) if source else routes_plan.ENV_SOURCES[name](), want)
            self.assertEqual(routes_plan._review_host_lines(p), [], "no profile, no lanes.json")

    def review_hosts(self) -> dict:
        """A profile whose lanes.json names the review step, and hosts.json's hosts for it: one off loopback, one on it, one
        without the role, one with its variable unset; the environment that sets their variables."""
        (self.root / "p").mkdir()
        (self.root / "p" / "lanes.json").write_text(json.dumps({"hosts": {"steps": {"review": {"role": "review_read"}}}}),
                                                    encoding="utf-8")
        gpu = {"transport": "ssh", "os": "linux", "roles": ["review_read"]}
        (self.root / "hosts.json").write_text(json.dumps({"hosts": {
            "gpu2": {**gpu, "address_env": "GPU2_HOST", "model_url_env": "GPU2_URL"},
            "desk": {"transport": "local", "os": "windows", "roles": ["review_read"], "model_url_env": "DESK_URL"},
            "builder": {**gpu, "address_env": "B_HOST", "roles": ["build"]},
            "unset": {**gpu, "address_env": "U_HOST", "model_url_env": "UNSET_URL"}}}), encoding="utf-8")
        return {"GPU2_URL": "http://gpu2.lan:11434/api/chat", "DESK_URL": "http://127.0.0.1:11434/api/chat"}

    def test_an_environment_source_that_is_off_or_on_loopback_gives_no_line(self):
        with environment(OFF, url="http://127.0.0.1:11434/api/chat"):
            self.assertEqual({n: f() for n, f in routes_plan.ENV_SOURCES.items()}, dict.fromkeys(routes_plan.ENV_SOURCES, []))
            self.assertEqual(routes_plan._repro_lines(self.project()), [], "no verifier program, no repro worker")
            with mock.patch.dict(os.environ, self.review_hosts()):
                profiled = routes_plan.Project("demo", {"profile": "p"}, self.path, self.board, None)
                self.assertEqual(routes_plan._review_host_lines(profiled), [], "no local shadow check, no review host")

    def test_each_project_gets_the_block_of_every_source_and_the_lines_it_lacks(self):
        with environment(ENV):
            out = routes_plan.plan(self.path, self.board, queued=lambda cfg: ["sonnet", "fable-5"], shared=SHARED)
        need = {"agent:sonnet", "agent:fable-5", "agent:opus", "agent:fable", "agent:opus-h", "agent:haiku", "worker:pool", "model-cli:s1",
                "model-cli:l1", "side-cli:r1", "worker:stdio", "worker:tribunal", "labeler:m9", "verifier:sonnet", *SHARED}
        self.assertEqual(out["demo"], {"routes": {"allow": sorted(need | {"kept:old"})}, "missing": sorted(need - {"agent:sonnet"})})
        self.assertEqual(out["bare"], {"routes": {"allow": SHARED}, "missing": SHARED, "no_block": True})
        self.assertEqual(out["bad"]["missing"], SHARED)
        self.assertIn("routes takes", out["bad"]["refused"])

    def test_a_source_that_cannot_be_read_is_named_with_its_error_and_the_command_exits_1(self):
        def torn(*args):
            raise ProjectError("torn entry")

        def no_roadmap(cfg):
            raise OSError("no roadmap")

        def readable(cfg):
            return []

        for name, broken, queued, want in (
                ("dispatch config", mock.patch.object(dispatch_config, "load", side_effect=torn), readable,
                 ["dispatch client: torn entry", "queue: torn entry"]),
                ("queue", contextlib.nullcontext(), no_roadmap, ["queue: no roadmap"]),
                ("pool", mock.patch.object(pool_budget, "pool_spec", side_effect=torn), readable,
                 ["pool: torn entry", "pool side route: torn entry"]),
                ("escape labeler", mock.patch("tasks.escape_loop.settings", side_effect=torn), readable, ["escape labeler: torn entry"]),
                ("environment", mock.patch.object(agent_client, "provider_for", side_effect=torn), readable,
                 ["reader providers: torn entry"])):
            with self.subTest(name), environment(OFF), broken, contextlib.redirect_stdout(io.StringIO()) as said:
                code = routes_plan.command(self.board, queued)
            printed = json.loads(said.getvalue())
            self.assertEqual(printed["demo"]["unread"], want)
            self.assertEqual(code, 1)
            self.assertEqual("reader providers: torn entry" in printed["bare"].get("unread", []), name == "environment",
                             "an environment source that cannot be read leaves every project's block short")
        with environment(OFF), contextlib.redirect_stdout(io.StringIO()) as said:
            self.assertEqual(routes_plan.command(self.board, readable), 0, said.getvalue())
        self.assertNotIn("unread", json.loads(said.getvalue())["demo"])


SCANNED = ("agent_tools", "eval_harness", "llmorch", "mcp_server", "plugin", "scripts", "tasks")
CHECKS = {"allowed", "client_send", "client_refused", "refused"}
ROUTES_NAMES = {"routes", "model_routes"}
SITES = {
    ("eval_harness/m54_labeler.py", "run_cli"): ("m54 labeler",),
    ("llmorch/agent_client.py", "_post"): ("reader providers", "local shadow", "review host"),
    ("llmorch/hosted_check.py", "run_cli"): ("hosted check",),
    ("tasks/board.py", "_claim_held"): ("board", "pool", "lumo shadow"),
    ("tasks/dispatch_admit.py", "route"): ("queue",),
    ("tasks/dispatch_hand_read.py", "argv"): ("dispatch client",),
    ("tasks/dispatch_hand_read.py", "at_head"): ("dispatch client",),
    ("tasks/dispatch_hand_read.py", "_in_tree"): ("dispatch client",),
    ("tasks/dispatch_job.py", "route_check"): ("queue", "dispatch client"),
    ("tasks/dispatch_preread.py", "argv"): ("dispatch client",),
    ("tasks/dispatch_preread.py", "read"): ("dispatch client",),
    ("tasks/dispatch_run.py", "_fix_locked"): ("dispatch client", "queue"),
    ("tasks/dispatch_safety_read.py", "argv"): ("dispatch client",),
    ("tasks/dispatch_safety_read.py", "read"): ("dispatch client",),
    ("tasks/escape_label.py", "command_runner"): ("escape labeler",),
    ("tasks/escape_label.py", "run"): ("escape labeler",),
    ("tasks/pr_shadow.py", "lumo_step"): ("lumo shadow",),
    ("tasks/pr_shadow.py", "_local_rows"): ("local shadow",),
    ("tasks/pr_shadow.py", "server_refused"): ("review host",),
    ("tasks/pr_shadow.py", "check"): ("review host",),
    ("tasks/head_to_head.py", "attempt"): ("dispatch client", "queue"),
    ("tasks/head_to_head.py", "job"): ("dispatch client", "queue"),
    ("tasks/head_to_head.py", "read"): ("dispatch client",),
    ("tasks/replay_pilot.py", "attempt"): ("dispatch client", "queue"),
    ("tasks/verify_run.py", "cli_worker"): ("verifier", "m63 repro"),
    ("tasks/worker_pool.py", "route_refused"): ("pool",),
    ("tasks/worker_pool.py", "ask"): ("pool", "pool side route"),
}


def checked_sites(source: str, rel: str):
    """(rel, function) of each function that calls a check of tasks/routes (by the names it is imported as)."""
    tree = ast.parse(source)
    return {(rel, fn.name) for fn in ast.walk(tree) if isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef))
            and any(isinstance(c, ast.Call) and isinstance(c.func, ast.Attribute) and c.func.attr in CHECKS
                    and isinstance(c.func.value, ast.Name) and c.func.value.id in ROUTES_NAMES for c in ast.walk(fn))}


class EveryCheckedSiteHasASource(unittest.TestCase):
    def test_the_scan_finds_a_check_by_the_routes_module_only(self):
        source = "def a():\n    routes.allowed(p, r, m)\ndef b():\n    other.allowed(p)\ndef c():\n    model_routes.refused(p, r, m)\n"
        self.assertEqual(checked_sites(source, "x.py"), {("x.py", "a"), ("x.py", "c")})

    def test_each_checked_send_site_names_the_plan_sources_that_cover_it(self):
        """SITES: each function that asks tasks/routes before it sends, beside the plan sources whose lines cover it."""
        found = set()
        for folder in SCANNED:
            for path in sorted((REPO_ROOT / folder).rglob("*.py")):
                rel = path.relative_to(REPO_ROOT).as_posix()
                if rel != "tasks/routes.py":
                    found |= checked_sites(path.read_text(encoding="utf-8"), rel)
        self.assertEqual(sorted(found - set(SITES)), [], "a checked send site with no plan source: add its source to "
                         "tasks/routes_plan.py and the site here")
        self.assertEqual(sorted(set(SITES) - found), [], "a site here no longer checks: drop it")
        for site, sources in SITES.items():
            with self.subTest(site):
                self.assertTrue(sources and set(sources) <= set(routes_plan.SOURCES), sources)


if __name__ == "__main__":
    unittest.main()
