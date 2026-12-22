import clean_env  # noqa: F401  # isort: skip
import subprocess
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from plugin.hooks import start_gate
from tasks import dispatch_run, hidden_console
from tasks.dispatch_config import Config

NT_FLAGS = {"CREATE_NO_WINDOW": 0x08000000, "CREATE_NEW_PROCESS_GROUP": 0x200, "DETACHED_PROCESS": 8}


class HiddenConsoleTest(unittest.TestCase):
    def setUp(self):
        for name, value in NT_FLAGS.items():
            p = mock.patch.object(subprocess, name, value, create=True)
            p.start()
            self.addCleanup(p.stop)
        p = mock.patch.object(hidden_console, "os", SimpleNamespace(name="nt"))
        p.start()
        self.addCleanup(p.stop)

    def test_a_background_child_gets_a_hidden_console_never_none(self):
        self.assertEqual(hidden_console.flags(), 0x08000000)
        self.assertEqual(hidden_console.flags(new_group=True), 0x08000200)

    def test_spawn_and_the_prune_hook_never_detach_from_the_console(self):
        seen = []
        with tempfile.TemporaryDirectory() as d:
            cfg = mock.Mock(spec=Config, state_dir=Path(d), project="p", state_env=())
            dispatch_run.spawn(cfg, {"item": "x", "round": 1}, popen=lambda *a, **k: seen.append(k) or mock.Mock(pid=1))
        env = {k: v for k, v in __import__("os").environ.items() if k != "LLMORCH_NO_AUTOPRUNE"}
        with mock.patch.object(subprocess, "Popen", lambda *a, **k: seen.append(k)), \
                mock.patch.dict("os.environ", env, clear=True):
            start_gate.fire_prune("p")
        self.assertEqual(len(seen), 2)
        for kw in seen:
            self.assertTrue(kw["creationflags"] & 0x08000000)
            self.assertFalse(kw["creationflags"] & 8)


if __name__ == "__main__":
    unittest.main()
