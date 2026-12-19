"""Shared helpers for the deterministic tests: the fake Ollama HTTP layer and common replies."""

import json
import logging
import os
import sys
import unittest
from pathlib import Path
from unittest import mock

import requests

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from llmorch import agent_client  # noqa: E402

os.environ["LLMORCH_GPU_GUARD"] = "off"

# The client's retry notes are warnings on its logger; keep them out of
# the test output. assertLogs still sees them.
logging.getLogger("llmorch.agent_client").addHandler(logging.NullHandler())


REVIEWER_CLEAN = {"verdict": "approve", "blockers": [], "questions": [], "nits": []}
ENGINEER_CLEAN = {"verdict": "approve", "blockers": [], "concerns": [], "questions": []}
REPAIR_NONE = {"repairs": []}  # a repair call's reply that restores nothing (v12)

# A diff with one added line that reviewer blockers can quote (judge j3).
QUOTE = "memcpy(buf, msg->data, msg->len);"
QUOTED_DIFF = f"+++ b/core/src/x.cpp\n@@ -0,0 +1 @@\n+{QUOTE}\n"


def quoted(claim, quote=QUOTE, file="core/src/x.cpp"):
    """A v8 reviewer blocker that quotes its evidence."""
    return {"claim": claim, "file": file, "quote": quote}


class FakeResp:
    """Minimal stand-in for an Ollama /api/chat response."""

    def __init__(self, content, done_reason="stop", thinking=None, **stats):
        if not isinstance(content, str):
            content = json.dumps(content)
        message = {"content": content}
        if thinking is not None:
            message["thinking"] = thinking
        self._body = {"message": message, "done_reason": done_reason, **stats}
        self.text = json.dumps(self._body)

    def raise_for_status(self):
        pass

    def json(self):
        return self._body


def fake_ollama(*replies):
    """Patch requests.post to return replies in order (FakeResp or
    exception instances). Returns the started patcher's mock."""
    seq = [r if isinstance(r, (FakeResp, Exception)) else FakeResp(r)
           for r in replies]
    p = mock.patch.object(agent_client.requests, "post", side_effect=seq)
    return p


def transcripts(post):
    """The transcript of each request a fake_ollama mock received."""
    return [c.kwargs["json"]["messages"][1]["content"] for c in post.call_args_list]


class NoSleep(unittest.TestCase):
    def setUp(self):
        sleeper = mock.patch.object(agent_client.time, "sleep")
        self.sleep = sleeper.start()
        self.addCleanup(sleeper.stop)


class HttpErrorResp(FakeResp):
    """An Ollama error reply, e.g. for a model that is not pulled."""

    def __init__(self, error):
        self._body = {"error": error}
        self.text = json.dumps(self._body)

    def raise_for_status(self):
        raise requests.exceptions.HTTPError("404 Client Error", response=self)


ROUND1_DIFF = ("+++ b/app/x.cpp\n"
               "-int m_gone = 0;  // the batch\n"
               "-SignalListModel model;\n"
               "+int m_kept = 0;\n")


# Offline replay (ADR-0002, thirteenth measurement)

# Two hunks. The first removes m_inFlight; the gate check and its return
# are a line apart, so a quote of both skips one.
REPLAY_DIFF = ("--- a/app/x.cpp\n+++ b/app/x.cpp\n"
               "@@ -1,4 +1,4 @@ void onFrame()\n"
               " if (self->m_count >= MaxFrames) {\n"
               "-    m_inFlight.fetch_add(1);\n"
               "+    m_dropped.fetch_add(1);\n"
               "     return;\n"
               " }\n"
               "@@ -10,2 +10,3 @@ void handle()\n"
               "     appendFrame(vm);\n"
               "     ++m_count;\n"
               "+    emit changed();\n")
GATE_LINE = "if (self->m_count >= MaxFrames) {"
