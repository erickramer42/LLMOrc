"""tasks/routes_plan.py (`python -m tasks routes`): each project's block from every source it sends to now, and the lines it lacks."""

import clean_env  # noqa: F401  # isort: skip
import json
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


class Plan(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.path = self.root / "projects.json"
        self.path.write_text(json.dumps({"projects": {"demo": {"routes": {"allow": ["agent:sonnet", "kept:old"]}}, "bare": {},
                                                      "bad": {"routes": {"allow": "agent:sonnet"}}}}), encoding="utf-8")
        tasks = self.root / "tasks"
        tasks.mkdir()
        for n, project, worker in ((1, "demo", "stdio-ab12"), (2, "bare", None), (3, "other", "tribunal-1")):
            (tasks / f"task_{n}.json").write_text(json.dumps({"project": project, "claim": {"worker": worker} if worker else None}),
                                                  encoding="utf-8")
        (tasks / "task_4.json").write_text("{torn", encoding="utf-8")
        self.board = SimpleNamespace(dir=tasks)
        cfg = make_config(self.root, fix_models=("sonnet", "opus"), pre_read=PreRead(model="fable"),
                          safety_read=SafetyRead(on=False, model="off-model"), hand_read=HandRead(model="opus"),
                          saver=Saver(model="haiku"))
        spec = pool_budget.PoolSpec(command=("model-cli", "--model", pool_budget.MODEL_SLOT), strong="s1", light="l1",
                                    strong_paths=(), prefix="pool-", limits=None)

        def only_demo(value):
            def pick(*args):
                name = args[1] if not isinstance(args[0], str) else args[0]
                if name != "demo":
                    raise ProjectError(f"no {name}")
                return value
            return pick

        def load(name, path):
            if name != "demo":
                raise dispatch_config.DispatchError(f"project {name!r} has no dispatch block")
            return cfg

        label = {"on": True, "lumo_command": ["labeler", "--model", "m9", "{system_file}"], "routes": ["lumo"]}
        for patcher in (mock.patch.object(dispatch_config, "load", side_effect=load),
                        mock.patch.object(pool_budget, "pool_spec", side_effect=only_demo(spec)),
                        mock.patch("tasks.escape_loop.settings", side_effect=only_demo(label))):
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_each_project_gets_the_block_of_every_source_and_the_lines_it_lacks(self):
        out = routes_plan.plan(self.path, self.board, queued=lambda cfg: ["sonnet", "fable-5"], shared=SHARED)
        need = {"agent:sonnet", "agent:fable-5", "agent:opus", "agent:fable", "agent:haiku", "worker:pool", "model-cli:s1",
                "model-cli:l1", "worker:stdio", "labeler:m9", *SHARED}
        self.assertEqual(out["demo"], {"routes": {"allow": sorted(need | {"kept:old"})}, "missing": sorted(need - {"agent:sonnet"})})
        self.assertEqual(out["bare"], {"routes": {"allow": SHARED}, "missing": SHARED, "no_block": True})
        self.assertEqual(out["bad"]["missing"], SHARED)
        self.assertIn("routes takes", out["bad"]["refused"])
        self.assertNotIn("agent:off-model", out["demo"]["routes"]["allow"], "a read that is off sends nothing")

    def test_the_environments_lines_name_a_named_host_and_leave_loopback_out(self):
        command = ["checker", "-p", "--model", "m", "{system_file}"]
        for url, want in (("http://gpu-box:11434/api/chat", ["local:qwen-r@gpu-box", "local:qwen-s@gpu-box", "checker:m", "worker:stdio"]),
                          ("http://127.0.0.1:11434/api/chat", ["checker:m", "worker:stdio"])):
            with self.subTest(url), mock.patch.dict(config.MODELS, {"reviewer": "qwen-r"}, clear=True), \
                    mock.patch.dict(agent_client.PROVIDERS["ollama"], {"url": url}), \
                    mock.patch.object(config, "SHADOW_LOCAL_MODEL", "qwen-s"), \
                    mock.patch.object(config, "HOSTED_CHECK_COMMAND", command), \
                    mock.patch.object(config, "SHADOW_CHECKERS", ("lumo",)):
                self.assertEqual(routes_plan._model_lines(), want)


if __name__ == "__main__":
    unittest.main()
