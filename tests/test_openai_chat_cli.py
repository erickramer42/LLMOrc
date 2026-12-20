"""Tests of the OpenAI-compatible chat CLI with the HTTP layer faked."""

import clean_env  # noqa: F401  # isort: skip
import io
import json
import sys
from pathlib import Path
from types import SimpleNamespace

TESTS = Path(__file__).resolve().parent
for p in (TESTS.parent / "scripts", TESTS.parent):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

import unittest  # noqa: E402

import openai_chat_cli  # noqa: E402
import requests  # noqa: E402

KEY = "sk-secret-0123"
URL = "https://api.example.test/v1"
ENV = {"CHAT_KEY": KEY}


def reply(content="the answer", prompt=1000, cached=400, completion=200, model="lumo-max"):
    return {"model": model, "choices": [{"message": {"content": content}, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": prompt, "completion_tokens": completion,
                      "prompt_tokens_details": {"cached_tokens": cached}}}


class FakePost:
    def __init__(self, status=200, body=None, exc=None):
        self.status, self.exc, self.calls = status, exc, []
        self.text = body if isinstance(body, str) else json.dumps(body)

    def __call__(self, url, headers=None, json=None, timeout=None):
        self.calls.append({"url": url, "headers": headers, "json": json, "timeout": timeout})
        if self.exc:
            raise self.exc
        return SimpleNamespace(status_code=self.status, text=self.text)


def run(argv, post, text="Read this diff.", env=ENV):
    out, err = io.StringIO(), io.StringIO()
    code = openai_chat_cli.main(argv, stdin=io.BytesIO(text.encode("utf-8")), stdout=out,
                                stderr=err, env=env, post=post)
    return code, out.getvalue(), err.getvalue()


BASE = ["--base-url", URL, "--key-env", "CHAT_KEY", "--model", "lumo-max"]


class ChatCliTests(unittest.TestCase):

    def test_a_reply_prints_one_object_with_its_usage_and_the_request_carries_the_key_in_a_header(self):
        post = FakePost(body=reply())
        code, out, err = run(BASE + ["--max-tokens", "500"], post)
        self.assertEqual((code, err), (0, ""))
        self.assertEqual(json.loads(out), {
            "is_error": False, "result": "the answer", "num_turns": 1,
            "duration_ms": json.loads(out)["duration_ms"],
            "modelUsage": {"lumo-max": {"inputTokens": 600, "outputTokens": 200,
                                        "cacheReadInputTokens": 400}}})
        call = post.calls[0]
        self.assertEqual(call["url"], URL + "/chat/completions")
        self.assertEqual(call["headers"]["Authorization"], f"Bearer {KEY}")
        self.assertEqual(call["json"], {"model": "lumo-max", "max_tokens": 500, "messages": [
            {"role": "user", "content": "Read this diff."}]})
        self.assertNotIn(KEY, out)

    def test_the_base_url_comes_from_the_environment_when_no_flag_names_it(self):
        post = FakePost(body=reply())
        argv = ["--key-env", "CHAT_KEY", "--model", "lumo-max"]
        code, _, _ = run(argv, post, env={**ENV, "OPENAI_BASE_URL": URL + "/"})
        self.assertEqual((code, post.calls[0]["url"]), (0, URL + "/chat/completions"))
        code, _, err = run(argv, FakePost(body=reply()))
        self.assertEqual(code, 2)
        self.assertIn("--base-url", err)

    def test_every_failure_exits_nonzero_and_never_prints_the_key(self):
        long = "x" * 900 + KEY
        cases = (
            ("401", FakePost(401, {"error": f"bad key {KEY}"}), 1, "HTTP 401"),
            ("500", FakePost(500, long), 1, "HTTP 500"),
            ("timeout", FakePost(exc=requests.exceptions.Timeout(f"{KEY} slow")), 1, "Timeout"),
            ("not json", FakePost(200, "<html>"), 1, "not JSON"),
            ("no usage", FakePost(200, {k: v for k, v in reply().items() if k != "usage"}), 1,
             "no usage"),
            ("bad usage", FakePost(200, {**reply(), "usage": {"prompt_tokens": "9"}}), 1, "no usage"),
        )
        for name, post, want, why in cases:
            with self.subTest(name):
                code, out, err = run(BASE, post)
                self.assertEqual((code, out), (want, ""))
                self.assertIn(why, err)
                self.assertNotIn(KEY, err)
                self.assertLessEqual(len(err), 400)

    def test_an_empty_reply_exits_nonzero_but_prints_its_usage_so_the_pool_prices_the_call(self):
        for content in ("", "  \n", None):
            with self.subTest(content=content):
                body = content if isinstance(content, dict) else reply(content=content)
                code, out, err = run(BASE, FakePost(body=body))
                self.assertEqual(code, 1)
                self.assertIn("no reply", err)
                shown = json.loads(out)
                self.assertTrue(shown["is_error"])
                self.assertEqual(shown["modelUsage"]["lumo-max"]["outputTokens"], 200)

    def test_input_is_checked_before_any_call(self):
        for name, argv, text, env, why in (
                ("no key", BASE, "text", {}, "CHAT_KEY"),
                ("blank key", BASE, "text", {"CHAT_KEY": " "}, "CHAT_KEY"),
                ("no text", BASE, " \n", ENV, "stdin"),
                ("no model", ["--base-url", URL, "--key-env", "CHAT_KEY"], "text", ENV, "--model")):
            with self.subTest(name):
                post = FakePost(body=reply())
                code, out, err = run(argv, post, text=text, env=env)
                self.assertEqual((code, out, post.calls), (2, "", []))
                self.assertIn(why, err)

    def test_the_model_named_in_the_reply_is_the_one_reported(self):
        code, out, _ = run(BASE, FakePost(body=reply(model="other-model")))
        self.assertEqual(list(json.loads(out)["modelUsage"]), ["other-model"])


if __name__ == "__main__":
    unittest.main()
