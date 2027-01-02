"""Model client: a single agent turn with JSON-mode enforcement and retries.
The only module that talks to the network. Two backends, Ollama's /api/chat
and the OpenAI chat completions API, behind one reply shape and one failure
vocabulary, so the debate never sees which served a call (ADR-0008). Retry
notes go to the 'agent_client' logger as warnings; with no logging
configured, Python prints them to stderr."""

import contextlib
import contextvars
import copy
import json
import logging
import os
import random
import threading
import time
from typing import Callable, List, Optional, Tuple

from llmorch import gpu_guard, job_guard
from llmorch.config import (
    CALL_TIMEOUT_S,
    MAX_INFLIGHT_CALLS,
    MODELS,
    NUM_CTX,
    NUM_PREDICT,
    PROVIDERS,
    REQUEST_TIMEOUT_S,
    ROLE_PROVIDERS,
    TEMPERATURE_RETRY,
)

log = logging.getLogger(__name__)


def __getattr__(name: str):
    """`agent_client.requests`, the requests module, imported on first use: the coordinator hooks run under `python -I`,
    without the user site-packages a `pip install --user` of requests lives in, and reach this module only for
    note_request, so the import waits for the one function that sends a request."""
    if name == "requests":
        import requests

        return requests
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


# What a call returns when every attempt failed. Its verdict fails closed
# in the judge (adjudication.derive_verdict) and in every scorer.
FAILURE_SENTINEL = {"verdict": "PARSE_FAILURE", "blockers": [],
                    "concerns": [], "questions": []}

ROUTE_REFUSED = "route refused: "
MAX_ATTEMPTS = 3
RETRY_BACKOFF_S = 5
RETRY_BACKOFF_CAP_S = 60
_JITTER = random.Random()
SLOTS = threading.BoundedSemaphore(MAX_INFLIGHT_CALLS)
USED_OLLAMA_MODELS = set()
UNLOAD_TIMEOUT_S = 15
_ON_REQUEST: contextvars.ContextVar = contextvars.ContextVar("on_request", default=None)


@contextlib.contextmanager
def requests_noted(hook: Callable[[], None]):
    """Within the block, hook() runs as each model request of this context
    starts, its slot taken, and before each hosted check: a review job's
    lease renews there (ADR-0073). A thread the debate starts copies the
    context, so the engineer's requests reach the hook too."""
    token = _ON_REQUEST.set(hook)
    try:
        yield
    finally:
        _ON_REQUEST.reset(token)


def note_request() -> None:
    """Tell the hook of requests_noted, if any, that a request starts."""
    hook = _ON_REQUEST.get()
    if hook is not None:
        hook()
FAILURE_TAIL_CHARS = 400  # how much of a failed reply telemetry keeps
# An attempt that runs this long, or to the cap, keeps its whole thinking:
# the material for telling a loop from a long search (backlog #19). About
# one accepted reviewer reply in ten runs this long.
LONG_THINKING_TOKENS = 8192

# What the next attempt is told after an unusable reply. A schema
# violation's failure reason is SCHEMA_PREFIX plus the problem.
JSON_CORRECTION = "Invalid JSON. Reply with valid JSON only."
SCHEMA_PREFIX = "schema violation: "


def schema_correction(problem: str) -> str:
    return (f"Invalid reply: {problem}. Reply with valid JSON only, "
            "using exactly the keys from your instructions.")


# validate(parsed) -> (normalized, None) or (None, reason)
Validator = Callable[[object], Tuple[Optional[dict], Optional[str]]]


def max_inflight() -> int:
    """How many model requests this process sends at once (ADR-0017)."""
    return MAX_INFLIGHT_CALLS


def backoff_s(retry: int) -> float:
    """The pause before retry number retry + 1 after a request failure:
    doubling from RETRY_BACKOFF_S up to RETRY_BACKOFF_CAP_S, plus up to as
    much again at random, so callers that failed together retry apart."""
    base = min(RETRY_BACKOFF_CAP_S, RETRY_BACKOFF_S * 2 ** retry)
    return base + _JITTER.uniform(0, base)


def _left(deadline: Optional[float]) -> Optional[float]:
    return None if deadline is None else max(0.0, deadline - time.monotonic())


def _budget(timeout_s: Optional[float]) -> Optional[float]:
    given = [b for b in (CALL_TIMEOUT_S, timeout_s) if b is not None]
    return min(given) if given else None


def failure_result(reason: str) -> dict:
    """Fresh fail-closed sentinel. Deep copy so callers never share (and
    can never mutate) the module-level sentinel's lists."""
    out = copy.deepcopy(FAILURE_SENTINEL)
    out["failure_reason"] = reason
    return out


def _attempt_stats(attempt: int, temperature: float, prompt_chars: int,
                   started: float, reply: dict, reason: Optional[str],
                   provider: str) -> dict:
    """One telemetry entry from a normalized reply (_reply). The key names
    are Ollama's, kept for every backend so the scorers read one shape;
    counts are None when no reply arrived. A prompt_eval_count near NUM_CTX means the
    prompt is crowding the window; a large eval_count with
    done_reason=length means the output (thinking included) ran out.
    Ollama may count fewer prompt tokens when it reuses a cached prefix,
    so prompt_chars is recorded as a deterministic size as well.

    eval_count includes the model's thinking, which Ollama returns apart
    from the reply. A failed attempt also keeps the tail of both, so a
    runaway shows whether the model was looping or still reasoning. An
    attempt that hit the cap or ran past LONG_THINKING_TOKENS, accepted or
    not, keeps its whole thinking as well."""
    thinking = reply.get("thinking")
    thinking = thinking if isinstance(thinking, str) else ""
    content = reply.get("content")
    content = content if isinstance(content, str) else ""
    stats = {
        "attempt": attempt,
        "temperature": temperature,
        "prompt_chars": prompt_chars,
        "prompt_eval_count": reply.get("prompt_eval_count"),
        "eval_count": reply.get("eval_count"),
        "thinking_chars": len(thinking),
        "content_chars": len(content),
        "done_reason": reply.get("done_reason"),
        "wall_s": round(time.monotonic() - started, 2),
        "outcome": reason or "ok",
        "provider": provider,
    }
    if reason and (thinking or content):
        stats["thinking_tail"] = thinking[-FAILURE_TAIL_CHARS:]
        stats["content_tail"] = content[-FAILURE_TAIL_CHARS:]
    elif not reason:
        # The accepted reply verbatim (v12): records keep what the model
        # said, not only what normalization made of it. Thinking is not
        # kept, unless the attempt ran long (below).
        stats["reply"] = content
    eval_count = reply.get("eval_count")
    if thinking and (reply.get("done_reason") == "length" or (
            isinstance(eval_count, int) and eval_count >= LONG_THINKING_TOKENS)):
        stats["thinking"] = thinking
    return stats


READY_TIMEOUT_S = 3


def provider_ready(role: str) -> Optional[str]:
    """None when the role's provider answers its model listing, else why not.
    Calls no model."""
    spec = PROVIDERS.get(ROLE_PROVIDERS.get(role, "ollama"))
    if spec is None:
        return f"{role}: no provider named {ROLE_PROVIDERS.get(role)!r}"
    if spec["kind"] == "ollama":
        url = spec["url"].rsplit("/api/", 1)[0] + "/api/tags"
    else:
        url = spec["url"].rsplit("/chat/completions", 1)[0] + "/models"
    import requests

    key = os.environ.get(spec.get("api_key_env") or "", "")
    _guard(url, requests.get)
    try:
        resp = requests.get(url, timeout=READY_TIMEOUT_S,
                            headers={"Authorization": f"Bearer {key}"} if key else {})
    except requests.exceptions.RequestException as exc:
        return f"{role}: {url} unreachable ({type(exc).__name__})"
    return None if resp.status_code == 200 else f"{role}: {url} answered {resp.status_code}"


def provider_for(model: str) -> str:
    """The provider of the role that uses model, else Ollama."""
    for role, name in MODELS.items():
        if name == model:
            return ROLE_PROVIDERS.get(role, "ollama")
    return "ollama"


def call_agent(model: str, system_prompt: str, transcript: str,
               temperature: float, validate: Optional[Validator] = None,
               telemetry: Optional[List[dict]] = None,
               provider: Optional[str] = None, timeout_s: Optional[float] = None,
               url: Optional[str] = None) -> dict:
    """Single agent turn with JSON-mode enforcement and retry logic.

    validate, when given, checks the parsed reply against the caller's
    schema (see adjudication.normalize_agent_output). A reply that fails
    it is retried with a corrective message, exactly like invalid JSON.
    Returns a failure sentinel carrying 'failure_reason' when every
    attempt fails (fail closed).

    telemetry, when given, receives one _attempt_stats entry per attempt,
    successful or not. provider names an entry of config.PROVIDERS; None
    takes the provider of the role that uses model. With CALL_TIMEOUT_S
    set, the call's slot waits, attempts and pauses share that budget:
    no attempt starts after it runs out, and the call fails closed.
    timeout_s, when given, is that budget, or CALL_TIMEOUT_S when it is
    smaller. url, when given, is a model server of the provider's kind on
    a registry host (ADR-0242 step 6) the call goes to in place of the
    provider's own, under the same route check (_post), with no API key."""
    provider = provider or provider_for(model)
    budget = _budget(timeout_s)
    deadline = None if budget is None else time.monotonic() + budget
    messages = [
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": transcript},
    ]
    reason = "no attempts made"
    attempt_temp = temperature

    for attempt in range(MAX_ATTEMPTS):
        window = gpu_guard.closed()
        if window:
            reason = f"GPU window closed: {window}"
            log.warning("    (%s: %s)", model, reason)
            break
        if _left(deadline) == 0:
            reason = f"call timeout after {budget:g}s; last attempt: {reason}"
            log.warning("    (%s: %s)", model, reason)
            break
        last = attempt == MAX_ATTEMPTS - 1
        body, result, reason, correction, stats = send_once(
            model, messages, attempt_temp, validate, attempt, provider, deadline, budget, url)
        if telemetry is not None:
            telemetry.append(stats)
        if reason is None:
            return result
        if reason.startswith(ROUTE_REFUSED):
            log.warning("    (%s: %s)", model, reason)
            break
        if correction or body:
            attempt_temp = TEMPERATURE_RETRY
        if correction:
            # The model replied, but unusably: say why and retry at once.
            messages.append({"role": "user", "content": correction})
            log.warning("    (%s attempt %d: %s)", model, attempt, reason)
            continue

        log.warning("    (%s attempt %d: %s%s)", model, attempt, reason,
                    "" if last else ", retrying")
        if not last:
            pause, left = backoff_s(attempt), _left(deadline)
            time.sleep(pause if left is None else min(pause, left))

    return failure_result(reason)


def send_once(model: str, messages: List[dict], temperature: float,
              validate: Optional[Validator] = None, attempt: int = 0,
              provider: Optional[str] = None, deadline: Optional[float] = None,
              budget_s: Optional[float] = None, url: Optional[str] = None
              ) -> Tuple[dict, Optional[dict], Optional[str], Optional[str], dict]:
    """One request exactly as call_agent sends it, without retries:
    (raw_body, result, failure_reason, correction, telemetry entry).
    call_agent's attempts go through here; eval_harness.runaway re-sends a
    recorded attempt with it. The request holds one of SLOTS while it is in
    flight; the telemetry's slot_wait_s is how long it waited for one, and
    a slot not free by the deadline fails the attempt unsent, its reason
    naming budget_s, the call's budget. url, when given, takes the place of
    the provider's URL, with no API key sent and no unload asked here."""
    provider = provider or provider_for(model)
    spec = PROVIDERS[provider] if url is None else {"kind": PROVIDERS[provider]["kind"], "url": url}
    payload = _payload(spec["kind"], model, messages, temperature)
    if spec["kind"] == "ollama" and url is None:
        USED_OLLAMA_MODELS.add(model)
    prompt_chars = sum(len(m["content"]) for m in messages)
    waiting = time.monotonic()
    if not SLOTS.acquire(timeout=_left(deadline)):
        reason = f"call timeout: no model slot free within {_budget(budget_s):g}s"
        return {}, None, reason, None, dict(
            _attempt_stats(attempt, temperature, prompt_chars, waiting, {}, reason,
                           provider), slot_wait_s=round(time.monotonic() - waiting, 2))
    try:
        note_request()
        started = time.monotonic()
        left = _left(deadline)
        timeout = REQUEST_TIMEOUT_S if left is None else max(1.0, min(REQUEST_TIMEOUT_S, left))
        body, reply, result, reason, correction = _attempt(spec, payload, validate, timeout)
    finally:
        SLOTS.release()
    stats = _attempt_stats(attempt, temperature, prompt_chars, started, reply, reason, provider)
    stats["slot_wait_s"] = round(started - waiting, 2)
    return body, result, reason, correction, stats


def _payload(kind: str, model: str, messages: List[dict], temperature: float) -> dict:
    """The request body. Ollama's is pinned byte for byte by a test, so its
    requests match the ones behind every committed record."""
    if kind == "ollama":
        return {
            "model": model,
            "messages": messages,
            "stream": False,
            "format": "json",
            "options": {
                "temperature": temperature,
                "num_ctx": NUM_CTX,
                "num_predict": NUM_PREDICT,
            },
        }
    return {"model": model, "messages": messages, "stream": False,
            "temperature": temperature, "max_tokens": NUM_PREDICT,
            "response_format": {"type": "json_object"}}


def _reply(kind: str, body: dict) -> dict:
    """A response body in one shape: content, thinking, prompt_eval_count,
    eval_count, done_reason. Raises KeyError, IndexError or TypeError on a
    body without a reply."""
    if kind == "ollama":
        return _ollama_fields(body, body["message"])
    choice = body["choices"][0]
    message = choice["message"]
    usage = body.get("usage") or {}
    content = message.get("content")
    # trap: the API allows null content when reasoning used the whole cap
    return {"content": "" if content is None else content,
            "thinking": message.get("reasoning_content") or message.get("reasoning"),
            "prompt_eval_count": usage.get("prompt_tokens"),
            "eval_count": usage.get("completion_tokens"),
            "done_reason": choice.get("finish_reason")}


def _ollama_fields(body: dict, message: dict) -> dict:
    return {"content": message.get("content"), "thinking": message.get("thinking"),
            "prompt_eval_count": body.get("prompt_eval_count"),
            "eval_count": body.get("eval_count"),
            "done_reason": body.get("done_reason")}


def _partial(kind: str, body: dict) -> dict:
    """What telemetry can still read from a malformed body."""
    if kind != "ollama":
        return {}
    message = body.get("message")
    return _ollama_fields(body, message if isinstance(message, dict) else {})


def unload_models() -> List[dict]:
    """Asks Ollama to unload each model this process sent a request to, one
    keep_alive 0 request per model, apart from any debate payload; a failure
    is returned, never raised. Returns [{model, unloaded, error}]."""
    import requests

    out = []
    for model in sorted(USED_OLLAMA_MODELS):
        spec = PROVIDERS["ollama"]
        try:
            _guard(spec["url"], requests.post)
            resp = requests.post(spec["url"], json={"model": model, "messages": [],
                                                    "keep_alive": 0}, timeout=UNLOAD_TIMEOUT_S)
            resp.raise_for_status()
            out.append({"model": model, "unloaded": True, "error": None})
        except Exception as exc:  # noqa: BLE001
            out.append({"model": model, "unloaded": False, "error": type(exc).__name__})
    USED_OLLAMA_MODELS.clear()
    return out


def _guard(url: str, sender) -> None:
    """Refuses a live request under a dispatcher job (llmorch/job_guard.py): every request this module sends asks here."""
    import requests

    job_guard.check(url, sender, (requests.api.post, requests.api.get))


def _post(spec: dict, payload: dict, timeout: float):
    """The request, once the project the call is made for (routes.sending_for) lists the provider's host and the model in
    its routes block, or the host is loopback; routes.RouteRefused otherwise, with nothing sent."""
    import requests

    from tasks import routes

    routes.allowed(routes.current(), routes.local_route(spec["url"]), str(payload.get("model") or ""))
    _guard(spec["url"], requests.post)
    if spec["kind"] == "ollama":
        return requests.post(spec["url"], json=payload, timeout=timeout)
    key = os.environ.get(spec.get("api_key_env") or "", "")
    headers = {"Authorization": f"Bearer {key}"} if key else {}
    return requests.post(spec["url"], json=payload, headers=headers, timeout=timeout)


def _attempt(spec: dict, payload: dict, validate: Optional[Validator], timeout: float
             ) -> Tuple[dict, dict, Optional[dict], Optional[str], Optional[str]]:
    """One request. Returns (raw_body, reply, result, failure_reason,
    correction). Exactly one of result and failure_reason is set.
    correction is the message for the model's next attempt when it replied
    with unusable content; it is None for transport failures. A 429 or 5xx
    is a request failure on every backend, retried after the backoff."""
    import requests

    from tasks.routes import RouteRefused

    kind = spec["kind"]
    body = {}
    try:
        resp = _post(spec, payload, timeout)
        resp.raise_for_status()
        body = resp.json()
        reply = _reply(kind, body)
        content = reply["content"]
        if not isinstance(content, str):
            raise TypeError(f"message.content is {type(content).__name__}, "
                            "expected a string")
    except RouteRefused as e:
        return {}, {}, None, f"{ROUTE_REFUSED}{e}", None
    except requests.exceptions.Timeout:
        return {}, {}, None, f"timeout after {timeout:g}s", None
    except requests.exceptions.RequestException as e:
        detail = ""
        if getattr(e, "response", None) is not None:
            detail = f" {e.response.text[:200]}"
        return {}, {}, None, f"request failed: {type(e).__name__}{detail}", None
    except (KeyError, IndexError, TypeError, ValueError) as e:
        body = body if isinstance(body, dict) else {}
        source = "Ollama" if kind == "ollama" else "provider"
        return (body, _partial(kind, body), None,
                f"malformed {source} response: {type(e).__name__}: {e}", None)

    try:
        parsed = json.loads(content)
    except json.JSONDecodeError:
        reason = "reply was not valid JSON"
        if reply.get("done_reason") == "length":
            reason += (f" (done_reason=length: output truncated after "
                       f"{reply.get('prompt_eval_count')} prompt + "
                       f"{reply.get('eval_count')} output tokens; "
                       f"NUM_PREDICT={NUM_PREDICT}, check NUM_CTX={NUM_CTX})")
        return body, reply, None, reason, JSON_CORRECTION
    if validate is None:
        return body, reply, parsed, None, None
    normalized, problem = validate(parsed)
    if problem is None:
        return body, reply, normalized, None, None
    return body, reply, None, SCHEMA_PREFIX + problem, schema_correction(problem)
