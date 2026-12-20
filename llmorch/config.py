"""Central configuration: models, runtime parameters, prompt composition.
Single place to swap models or tune knobs for debates, the measurements,
the golden suite and the indexer. The probe and the bake-off keep the
settings they were measured with, in eval_harness/raw_call.py, so their
numbers stay comparable with ADR-0001's."""

import json
import os

from llmorch.reviewer_prompt import HEADER_SCOPE_CLAUSE, IMPL_SCOPE_CLAUSE, REVIEWER_SYSTEM

# Runtime
OLLAMA_BASE_URL = os.environ.get("LLMORCH_OLLAMA_URL", "http://localhost:11434/api/chat")

_DEFAULT_MODELS = {
    "code_reviewer": "laguna-xs-2.1",
    "auto_engineer": "gemma4:12b",
}
MODELS = {role: os.environ.get(f"LLMORCH_{role.upper()}_MODEL", model)
          for role, model in _DEFAULT_MODELS.items()}
ROLE_PROVIDERS = {role: os.environ.get(f"LLMORCH_{role.upper()}_PROVIDER", "ollama")
                  for role in _DEFAULT_MODELS}

PROVIDERS = {
    "ollama": {"kind": "ollama", "url": OLLAMA_BASE_URL},
    "openai": {"kind": "openai_compatible",
               "url": os.environ.get("LLMORCH_OPENAI_URL",
                                     "http://localhost:8000/v1/chat/completions"),
               "api_key_env": "LLMORCH_OPENAI_API_KEY"},
}

MAX_DEBATE_ROUNDS = 3
# 24576 (was 16384, which the probe validated on header-only fixtures). On
# the bridge diff the prompt alone is ~9.4K tokens, and finished reviewer
# replies reach 10K output tokens, thinking included. Runaway thinking
# fills any window; that is backlog #19, not a reason to grow this
# (ADR-0002, 2026-10-22 follow-ups).
NUM_CTX = 24576
# Output cap per attempt, thinking included. A runaway (mostly a search that
# keeps reopening its conclusion, rarely a loop; ADR-0002, "Runaway
# Diagnostic") stops here and the retry recovers. Accepted replies run up
# to the cap (longest 12,248 tokens), so it is not lowered.
NUM_PREDICT = 12288
# Input check (judge j7): a round-1 request is estimated at one token per
# this many chars, and refused above NUM_CTX - NUM_PREDICT tokens, so every
# reply has its full output cap and Ollama never has to cut the prompt.
# Below every ratio on record (2026-10-23, bridge fixture): laguna-xs-2.1
# 3.43-3.52 chars per token, gemma4:12b 3.21-3.30. At 24576 / 12288 the
# limit is 36,864 chars. The bridge fixture's request is ~33.3K chars, so
# with its prompt, pack and proposal a diff above ~30K chars is refused.
CHARS_PER_TOKEN_FLOOR = 3.0
REQUEST_TIMEOUT_S = 600    # Kept at 600s per probe latency discussion
TEMPERATURE_EXPLORATION = 0.7
TEMPERATURE_RETRY = 0.05


def _env_number(name: str, cast, default, minimum):
    raw = os.environ.get(name, "")
    if not raw:
        return default
    try:
        value = cast(raw)
    except ValueError:
        raise ValueError(f"{name}={raw!r}: not a number") from None
    if not value >= minimum:
        raise ValueError(f"{name}={raw!r}: below {minimum}")
    return value


def _env_command(name: str) -> list:
    raw = os.environ.get(name, "")
    if not raw:
        return []
    try:
        command = json.loads(raw)
    except ValueError:
        command = None
    if not (isinstance(command, list) and all(isinstance(a, str) for a in command)
            and any("{system_file}" in a for a in command)):
        raise ValueError(f"{name}: takes a JSON list of strings, one holding {{system_file}}")
    return command


MAX_INFLIGHT_CALLS = _env_number("LLMORCH_MAX_INFLIGHT_CALLS", int, 1, 1)
CALL_TIMEOUT_S = _env_number("LLMORCH_CALL_TIMEOUT_S", float, None, 1)

HOSTED_CHECK_COMMAND = _env_command("LLMORCH_HOSTED_CHECK_COMMAND")
HOSTED_CHECK = bool(HOSTED_CHECK_COMMAND)
HOSTED_CHECK_CAP_USD = _env_number("LLMORCH_HOSTED_CHECK_CAP_USD", float, 2.0, 0.0)
HOSTED_CHECK_JOURNAL = os.environ.get("LLMORCH_HOSTED_CHECK_JOURNAL", "")
HOSTED_CHECK_TIMEOUT_S = _env_number("LLMORCH_HOSTED_CHECK_TIMEOUT_S", float, 300.0, 1)
HOSTED_CHECK_RETRIES = _env_number("LLMORCH_HOSTED_CHECK_RETRIES", int, 2, 0)
HOSTED_CHECK_STEP_BUDGET_S = _env_number("LLMORCH_HOSTED_CHECK_STEP_BUDGET_S", float, 600.0, 1)
VERIFY_COMMAND = _env_command("LLMORCH_VERIFY_COMMAND")
VERIFY_PASS_HOSTS = os.environ.get("LLMORCH_VERIFY_PASS_HOSTS", "")
M54_LABELER_COMMAND = _env_command("LLMORCH_M54_LABELER_COMMAND")


def _env_routes(name: str, known: tuple) -> tuple:
    routes = tuple(r.strip() for r in os.environ.get(name, "").split(",") if r.strip())
    unknown = [r for r in routes if r not in known]
    if unknown:
        raise ValueError(f"{name}: no route {', '.join(unknown)}; routes: {', '.join(known)}")
    return tuple(dict.fromkeys(routes))


SHADOW_ROUTES = ("lumo", "local")
SHADOW_CHECKERS = _env_routes("LLMORCH_SHADOW_CHECKERS", SHADOW_ROUTES)
SHADOW_LOCAL_MODEL = os.environ.get("LLMORCH_SHADOW_LOCAL_MODEL") or MODELS["code_reviewer"]
SHADOW_STEP_BUDGET_S = _env_number("LLMORCH_SHADOW_STEP_BUDGET_S", float, 60.0, 1)

# Prompt composition
REVIEWER_IMPL_PROMPT = REVIEWER_SYSTEM + IMPL_SCOPE_CLAUSE
REVIEWER_HEADER_PROMPT = REVIEWER_SYSTEM + HEADER_SCOPE_CLAUSE
