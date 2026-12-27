"""A corpus v2 run with the combined local reader on names the reviewer model: the model reaches the reviewer call and the record (the v2 model re-screen)."""

import clean_env  # noqa: F401  # isort: skip
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
MODELS = ["laguna-xs-2.1", "gemma4-12b-ctx24k", "gpt-oss:20b", "qwen3-coder:30b", "qwen3.8",
          "nemotron-3.5-lightning:30b", "mimo-v2.6:9b", "qwen3.5:9b", "ministral-3:14b", "granite4.2:8b"]
CHILD_WITH_FAKED_POST = """
import contextlib, glob, io, json, os, sys, tempfile
from unittest import mock
sys.path.insert(0, %(root)r)
from eval_harness import corpus
from llmorch import agent_client, local_reader, profiles
manifest = json.loads(open(corpus.MANIFEST_V2, encoding="utf-8").read())
fixture = manifest["fixtures"][0]["id"]


class Resp:
    text = ""

    def raise_for_status(self):
        pass

    def json(self):
        return {"message": {"content": json.dumps({"verdict": "approve", "blockers": [],
                                                   "questions": [], "nits": []})},
                "done_reason": "stop"}


out = {"enabled": local_reader.ENABLED, "fixture": fixture, "runs": []}
for name in %(models)r:
    os.chdir(tempfile.mkdtemp())  # one records folder per model
    with mock.patch.object(agent_client.requests, "post", return_value=Resp()) as post, \\
            contextlib.redirect_stdout(io.StringIO()):
        corpus.main(["--manifest", str(corpus.MANIFEST_V2), "run", "--fixture", fixture,
                     "--runs", "1", "--reviewer-model", name])
    # live_run also posts an unload request on exit; only the reviewer's has messages
    reviews = [c.kwargs["json"] for c in post.call_args_list if "messages" in c.kwargs["json"]]
    sent = reviews[0]
    [path] = glob.glob("coach_artifacts/measurement_*.json")
    meta = json.loads(open(path, encoding="utf-8").read())["metadata"]
    out["runs"].append({"asked": name, "sent": sorted({r["model"] for r in reviews}),
                        "num_ctx": sent["options"]["num_ctx"], "stamped": meta["models_used"]["code_reviewer"],
                        "provider": meta["providers_used"]["code_reviewer"],
                        "checklist": local_reader.CHECKLIST in sent["messages"][0]["content"]})
print(json.dumps(out))
"""


def run_child(**env):
    base = {k: v for k, v in os.environ.items() if not k.startswith(("LLMORCH_", "LLMORC_"))}
    with tempfile.TemporaryDirectory() as tmp:
        done = subprocess.run([sys.executable, "-c", CHILD_WITH_FAKED_POST % {"root": str(ROOT), "models": MODELS}], cwd=tmp,
                              env={**base, "LLMORCH_GPU_GUARD": "off", **env}, capture_output=True,
                              text=True, encoding="utf-8")
    if done.returncode:
        raise AssertionError(done.stderr)
    return json.loads(done.stdout.splitlines()[-1])


class CorpusV2ModelTests(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        cls.got = run_child(LLMORCH_LOCAL_READER_COMBINED="1")

    def test_the_combined_reader_is_on_in_the_run(self):
        self.assertTrue(self.got["enabled"])
        self.assertTrue(all(r["checklist"] for r in self.got["runs"]))

    def test_each_model_reaches_the_reviewer_call_and_the_record(self):
        self.assertEqual([r["asked"] for r in self.got["runs"]], MODELS)
        for run in self.got["runs"]:
            with self.subTest(run["asked"]):
                self.assertEqual((run["sent"], run["stamped"]), ([run["asked"]], run["asked"]))
                self.assertEqual(run["provider"], "ollama")

    def test_a_request_to_ollama_carries_the_context_itself_so_no_ctx_variant_is_needed(self):
        self.assertEqual({r["num_ctx"] for r in self.got["runs"]}, {24576})


if __name__ == "__main__":
    unittest.main()
