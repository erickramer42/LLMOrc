"""Answers one prompt from stdin through an OpenAI-compatible chat endpoint and prints one JSON object with the reply and its token usage; the key comes from a named environment variable."""

import argparse
import json
import os
import sys
import time
from pathlib import Path
from typing import Callable, Optional

import requests

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from llmorch import job_guard  # noqa: E402

DEFAULT_TIMEOUT_S = 1700
DETAIL_CHARS = 300


class CliError(Exception):
    def __init__(self, message: str, code: int = 1, usage: Optional[dict] = None):
        super().__init__(message)
        self.code, self.usage = code, usage


def _count(value) -> Optional[int]:
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else None


def _usage(body: dict, model: str) -> dict:
    raw = body.get("usage") if isinstance(body.get("usage"), dict) else {}
    prompt, out = _count(raw.get("prompt_tokens")), _count(raw.get("completion_tokens"))
    details = raw.get("prompt_tokens_details")
    cached = _count(details.get("cached_tokens")) if isinstance(details, dict) else 0
    if prompt is None or out is None or cached is None or cached > prompt:
        raise CliError("the reply carries no usage the call can be priced from")
    named = body.get("model") if isinstance(body.get("model"), str) and body["model"] else model
    return {named: {"inputTokens": prompt - cached, "outputTokens": out,
                    "cacheReadInputTokens": cached}}


def _text(body: dict) -> str:
    try:
        content = body["choices"][0]["message"]["content"]
    except (KeyError, IndexError, TypeError):
        content = None
    return content if isinstance(content, str) else ""


def call(base_url: str, key: str, payload: dict, timeout: float, post: Callable) -> dict:
    """The chat reply's body; raises CliError on a transport error, a status
    other than 200 or a body that is not a JSON object."""
    url = base_url.rstrip("/") + "/chat/completions"
    try:
        job_guard.check(url, post, (requests.api.post,))
    except job_guard.LiveModelRefused as exc:
        raise CliError(str(exc), 2) from None
    try:
        response = post(url, headers={"Authorization": f"Bearer {key}",
                                      "Content-Type": "application/json"},
                        json=payload, timeout=timeout)
    except requests.exceptions.RequestException as exc:
        raise CliError(f"the request failed: {type(exc).__name__}") from None
    if response.status_code != 200:
        detail = response.text.replace(key, "***")[:DETAIL_CHARS]
        raise CliError(f"HTTP {response.status_code}: {detail}")
    try:
        body = json.loads(response.text)
    except ValueError:
        raise CliError("the reply is not JSON") from None
    if not isinstance(body, dict):
        raise CliError("the reply is not a JSON object")
    return body


def answer(body: dict, model: str, started: float) -> dict:
    """The printed object for a chat reply; raises CliError, carrying the
    usage when the call ran but gave no text."""
    usage = _usage(body, model)
    shown = {"is_error": False, "result": _text(body), "num_turns": 1,
             "duration_ms": round((time.monotonic() - started) * 1000), "modelUsage": usage}
    if not shown["result"].strip():
        raise CliError("the reply holds no reply text", usage={**shown, "is_error": True})
    return shown


class _Parser(argparse.ArgumentParser):
    def error(self, message):
        raise CliError(message, 2)


def _parser() -> argparse.ArgumentParser:
    parser = _Parser(description=__doc__)
    parser.add_argument("--base-url", help="the endpoint's base, e.g. https://host/v1 "
                        "(else env OPENAI_BASE_URL)")
    parser.add_argument("--key-env", default="OPENAI_API_KEY",
                        help="the environment variable that holds the API key")
    parser.add_argument("--model", required=True)
    parser.add_argument("--max-tokens", type=int)
    parser.add_argument("--timeout", type=float, default=DEFAULT_TIMEOUT_S)
    return parser


def _run(args, stdin, env, post, started) -> dict:
    base = args.base_url or env.get("OPENAI_BASE_URL")
    if not base:
        raise CliError("no endpoint: give --base-url or set OPENAI_BASE_URL", 2)
    key = (env.get(args.key_env) or "").strip()
    if not key:
        raise CliError(f"the API key is not in the environment variable {args.key_env}", 2)
    text = stdin.read().decode("utf-8", "replace")
    if not text.strip():
        raise CliError("the prompt on stdin is empty", 2)
    payload = {"model": args.model, "messages": [{"role": "user", "content": text}]}
    if args.max_tokens:
        payload["max_tokens"] = args.max_tokens
    return answer(call(base, key, payload, args.timeout, post), args.model, started)


def main(argv=None, stdin=None, stdout=None, stderr=None, env=None, post=requests.post) -> int:
    stdin = stdin or sys.stdin.buffer
    stdout, stderr = stdout or sys.stdout, stderr or sys.stderr
    env = os.environ if env is None else env
    try:
        shown = _run(_parser().parse_args(argv), stdin, env, post, time.monotonic())
    except CliError as exc:
        if exc.usage:
            stdout.write(json.dumps(exc.usage) + "\n")
        stderr.write(f"openai_chat_cli: {exc}\n")
        return exc.code
    stdout.write(json.dumps(shown) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
