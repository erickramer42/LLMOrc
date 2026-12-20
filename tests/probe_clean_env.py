"""Run by test_00_clean_env in a subprocess with leaked variables: fails when config saw one."""

import os
import unittest

from llmorch import config


class Probe(unittest.TestCase):

    def test_config_has_its_defaults_and_no_variable_is_left(self):
        self.assertEqual([n for n in os.environ if n.startswith(("LLMORCH_", "LLMORC_"))
                          and n != "LLMORCH_GPU_GUARD"], [])
        self.assertEqual((config.HOSTED_CHECK, config.SHADOW_CHECKERS), (False, ()))
        self.assertEqual(config.OLLAMA_BASE_URL, "http://localhost:11434/api/chat")
