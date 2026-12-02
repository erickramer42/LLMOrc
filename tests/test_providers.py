"""The provider contract (ADR-0008): every backend gives the same results,
the same failure reasons and the same telemetry shape for the same replies,
and Ollama's request stays byte for byte what the committed records sent."""

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import requests

from support import NoSleep, FakeResp, HttpErrorResp, QUOTED_DIFF, REVIEWER_CLEAN

import agent_client
import debate
from agent_client import SCHEMA_PREFIX, call_agent, provider_for
from config import NUM_CTX, NUM_PREDICT


class FakeOpenAIResp:
    """A stand-in for an OpenAI chat completions response."""

    def __init__(self, content, finish_reason="stop", reasoning=None,
                 prompt_tokens=None, completion_tokens=None):
        if not isinstance(content, (str, type(None))):
            content = json.dumps(content)
        message = {"role": "assistant", "content": content}
        if reasoning is not None:
            message["reasoning_content"] = reasoning
        self._body = {"choices": [{"index": 0, "message": message,
                                   "finish_reason": finish_reason}]}
        if prompt_tokens is not None:
            self._body["usage"] = {"prompt_tokens": prompt_tokens,
                                   "completion_tokens": completion_tokens}
        self.text = json.dumps(self._body)

    def raise_for_status(self):
        pass

    def json(self):
        return self._body


class OpenAIErrorResp(FakeOpenAIResp):
    def __init__(self, status):
        self._body = {"error": {"message": "rate limited"}}
        self.text = json.dumps(self._body)
        self.status = status

    def raise_for_status(self):
        raise requests.exceptions.HTTPError(f"{self.status} Error", response=self)


def ollama_reply(content, **kw):
    reasoning = kw.pop("reasoning", None)
    finish = kw.pop("finish_reason", "stop")
    stats = {}
    if "prompt_tokens" in kw:
        stats = {"prompt_eval_count": kw.pop("prompt_tokens"),
                 "eval_count": kw.pop("completion_tokens")}
    return FakeResp(content, done_reason=finish, thinking=reasoning, **stats)


BACKENDS = {
    "ollama": (ollama_reply, lambda: HttpErrorResp("rate limited")),
    "openai": (FakeOpenAIResp, lambda: OpenAIErrorResp(429)),
}


def validate(raw):
    if isinstance(raw, dict) and isinstance(raw.get("blockers"), list):
        return raw, None
    return None, "missing blockers"


class ProviderContract(NoSleep):
    """Each case runs once per backend and must give the same outcome."""

    def call(self, provider, *replies, **kw):
        telemetry = []
        with mock.patch.object(agent_client.requests, "post",
                               side_effect=list(replies)) as post:
            out = call_agent("m", "sys", "t", 0.7, telemetry=telemetry,
                             provider=provider, **kw)
        return out, telemetry, post

    def test_valid_reply_and_normalized_telemetry(self):
        for name, (reply, _) in BACKENDS.items():
            with self.subTest(provider=name):
                out, tel, _ = self.call(name, reply(
                    {"blockers": []}, reasoning="think", prompt_tokens=10,
                    completion_tokens=5))
                self.assertEqual(out, {"blockers": []})
                self.assertEqual(len(tel), 1)
                entry = tel[0]
                self.assertEqual((entry["prompt_eval_count"], entry["eval_count"],
                                  entry["done_reason"], entry["thinking_chars"],
                                  entry["outcome"], entry["provider"]),
                                 (10, 5, "stop", 5, "ok", name))
                self.assertEqual(entry["reply"], '{"blockers": []}')

    def test_invalid_json_is_corrected_then_accepted(self):
        for name, (reply, _) in BACKENDS.items():
            with self.subTest(provider=name):
                out, tel, post = self.call(name, reply("not json"),
                                           reply({"blockers": []}))
                self.assertEqual(out, {"blockers": []})
                retry = post.call_args_list[1].kwargs["json"]["messages"]
                self.assertEqual(retry[-1]["content"], agent_client.JSON_CORRECTION)
                self.assertEqual(tel[0]["outcome"], "reply was not valid JSON")

    def test_output_cap_names_the_limits(self):
        for name, (reply, _) in BACKENDS.items():
            with self.subTest(provider=name):
                cut = reply('{"blockers": ["unterminated', finish_reason="length",
                            prompt_tokens=9000, completion_tokens=7384)
                out, _, _ = self.call(name, cut, cut, cut)
                self.assertEqual(out["verdict"], "PARSE_FAILURE")
                self.assertIn("9000 prompt + 7384 output tokens", out["failure_reason"])
                self.assertIn("NUM_CTX", out["failure_reason"])

    def test_schema_violation_fails_closed(self):
        for name, (reply, _) in BACKENDS.items():
            with self.subTest(provider=name):
                bad = {"verdict": "approve"}
                out, _, _ = self.call(name, reply(bad), reply(bad), reply(bad),
                                      validate=validate)
                self.assertEqual(out["verdict"], "PARSE_FAILURE")
                self.assertTrue(out["failure_reason"].startswith(SCHEMA_PREFIX))

    def test_timeout_and_http_errors_share_one_vocabulary(self):
        for name, (_, error) in BACKENDS.items():
            with self.subTest(provider=name):
                t = requests.exceptions.Timeout()
                out, tel, _ = self.call(name, t, t, t)
                self.assertTrue(out["failure_reason"].startswith("timeout after"))
                self.assertEqual(tel[0]["prompt_eval_count"], None)
                out, _, _ = self.call(name, error(), error(), error())
                self.assertTrue(out["failure_reason"].startswith(
                    "request failed: HTTPError"))

    def test_a_body_without_a_reply_fails_closed(self):
        for name, (reply, _) in BACKENDS.items():
            with self.subTest(provider=name):
                empty = reply("x")
                empty._body = {}
                out, _, _ = self.call(name, empty, empty, empty)
                self.assertEqual(out["verdict"], "PARSE_FAILURE")
                self.assertIn("malformed", out["failure_reason"])


class OllamaRequestPinned(NoSleep):
    def test_payload_is_unchanged(self):
        # the request behind every committed record; a change here breaks
        # comparability with ADR-0002's measurements
        with mock.patch.object(agent_client.requests, "post",
                               side_effect=[FakeResp({"blockers": []})]) as post:
            call_agent("laguna", "sys", "t", 0.7, provider="ollama")
        self.assertEqual(post.call_args.args, ("http://localhost:11434/api/chat",))
        self.assertEqual(set(post.call_args.kwargs), {"json", "timeout"})
        self.assertEqual(json.dumps(post.call_args.kwargs["json"]), json.dumps({
            "model": "laguna",
            "messages": [{"role": "system", "content": "sys"},
                         {"role": "user", "content": "t"}],
            "stream": False,
            "format": "json",
            "options": {"temperature": 0.7, "num_ctx": NUM_CTX,
                        "num_predict": NUM_PREDICT},
        }))


class OpenAIRequest(NoSleep):
    def post_once(self, reply, env=None):
        with mock.patch.object(agent_client.requests, "post",
                               side_effect=[reply]) as post, \
                mock.patch.dict(os.environ, env or {}, clear=False):
            if not env:
                os.environ.pop("LLMORCH_OPENAI_API_KEY", None)
            out = call_agent("m", "sys", "t", 0.7, provider="openai")
        return out, post

    def test_payload_caps_output_and_asks_for_json(self):
        _, post = self.post_once(FakeOpenAIResp({"blockers": []}))
        payload = post.call_args.kwargs["json"]
        self.assertEqual(payload["max_tokens"], NUM_PREDICT)
        self.assertEqual(payload["response_format"], {"type": "json_object"})
        self.assertNotIn("options", payload)
        self.assertEqual(post.call_args.kwargs["headers"], {})

    def test_api_key_comes_from_the_environment(self):
        _, post = self.post_once(FakeOpenAIResp({"blockers": []}),
                                 {"LLMORCH_OPENAI_API_KEY": "k"})
        self.assertEqual(post.call_args.kwargs["headers"],
                         {"Authorization": "Bearer k"})

    def test_null_content_at_the_cap_is_a_truncated_reply(self):
        cut = FakeOpenAIResp(None, finish_reason="length", reasoning="loop",
                             prompt_tokens=100, completion_tokens=NUM_PREDICT)
        with mock.patch.object(agent_client.requests, "post",
                               side_effect=[cut, cut, cut]):
            telemetry = []
            out = call_agent("m", "sys", "t", 0.7, provider="openai",
                             telemetry=telemetry)
        self.assertIn("done_reason=length", out["failure_reason"])
        # a runaway keeps its whole thinking on every backend (backlog #19)
        self.assertEqual(telemetry[0]["thinking"], "loop")


class ProviderSelection(NoSleep):
    def setUp(self):
        super().setUp()
        cwd = os.getcwd()
        tmp = tempfile.TemporaryDirectory()
        os.chdir(tmp.name)  # records land here, not in coach_artifacts/
        self.addCleanup(tmp.cleanup)
        self.addCleanup(os.chdir, cwd)

    def test_a_role_model_takes_its_role_provider(self):
        with mock.patch.dict(agent_client.ROLE_PROVIDERS, {"code_reviewer": "openai"}):
            self.assertEqual(provider_for(agent_client.MODELS["code_reviewer"]), "openai")
        self.assertEqual(provider_for("not-a-role-model"), "ollama")

    def test_the_record_names_each_role_provider(self):
        with mock.patch.object(agent_client.requests, "post",
                               side_effect=[FakeResp(REVIEWER_CLEAN)]):
            result = debate.run_round1_review("p", QUOTED_DIFF, "")
        rec = json.loads(Path(result["record_path"]).read_text(encoding="utf-8"))
        self.assertEqual(rec["metadata"]["providers_used"],
                         {"code_reviewer": "ollama", "auto_engineer": "ollama"})
        attempt = rec["outputs"]["round_history"][0]["telemetry"]["reviewer"][0]
        self.assertEqual(attempt["provider"], "ollama")


if __name__ == "__main__":
    unittest.main()
