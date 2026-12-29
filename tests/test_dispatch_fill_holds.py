"""What stops a fill without a word: a canary that blocks fills is a hold shown in status and told once, and a batch text loses its model names."""

import clean_env  # noqa: F401  # isort: skip
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from agent_tools import prose_tells  # noqa: E402
from tasks import dispatch, dispatch_batch_text, dispatch_canary, dispatch_fill_holds, dispatch_hold_text  # noqa: E402
from tests import test_dispatch_canary  # noqa: E402
from tests.dispatch_fakes import make_config  # noqa: E402

FABLE, OPUS, SONNET, HAIKU = "Fa" + "ble", "Op" + "us", "Son" + "net", "Hai" + "ku"


class Canary(test_dispatch_canary.Base):
    def setUp(self):
        super().setUp()
        self.told = []

    def notify(self, key, text):
        self.told.append((key, text))
        return text

    def fill_gate(self):
        return dispatch._start_gate(self.cfg, self.git, self.popen, self.notify)

    def lose(self):
        self.git.orch, self.git.add_code = "e" * 40, 1
        for _ in range(dispatch_canary.LOST_RUNS):
            self.fill_gate()
            if dispatch_canary.read(self.cfg).get("state") == "running":
                self.canary()

    def test_a_canary_lost_three_times_blocks_fills_with_one_message_and_a_status_line(self):
        self.lose()
        self.assertEqual(self.told, [])
        held = self.fill_gate()
        self.assertIn("was lost 3 times in a row", held)
        self.assertEqual([k for k, _ in self.told], ["dispatch:fill-hold:canary"])
        text = self.told[0][1]
        self.assertTrue(text.startswith("demo: fills are blocked by the prepare canary: "))
        self.assertIn("was lost 3 times in a row", text)
        for _ in range(2):
            self.fill_gate()
        self.assertEqual(len(self.told), 1)
        lines = []
        dispatch.status(self.cfg, lines.append)
        shown = [s for s in lines if s.startswith("fill hold since ")]
        self.assertEqual(len(shown), 1)
        self.assertIn("fills are blocked by the prepare canary: the prepare canary was lost 3 times in a row", shown[0])

    def test_a_failed_canary_blocks_fills_the_same_way_and_a_pass_ends_the_hold(self):
        self.fill_gate()
        self.git.code = 1
        self.canary()
        self.assertIn("the prepare canary failed", self.fill_gate())
        self.assertEqual(len(self.told), 1)
        self.assertEqual(list(dispatch_fill_holds.read(self.cfg)), ["canary"])
        self.git.code = 0
        self.git.blobs["scripts/env.sh"] = "5" * 40
        self.fill_gate()
        self.assertEqual(dispatch_fill_holds.read(self.cfg), {})
        self.canary()
        self.assertIsNone(self.fill_gate())
        self.git.code = 1
        self.git.blobs["scripts/env.sh"] = "6" * 40
        self.fill_gate()
        self.canary()
        self.fill_gate()
        self.assertEqual(len(self.told), 2)

    def test_a_canary_at_work_or_passed_is_no_hold(self):
        self.assertIn("starts on a fresh tree", self.fill_gate())
        self.assertEqual((self.told, dispatch_fill_holds.read(self.cfg)), ([], {}))


class Holds(unittest.TestCase):
    def test_a_hold_is_told_when_its_key_is_new_and_a_changed_reason_only_updates_it(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = make_config(Path(tmp))
            told = []
            send = lambda key, text: told.append(text) or text  # noqa: E731
            self.assertTrue(dispatch_fill_holds.put(cfg, "batch:x-1", "6 text findings", send))
            since = dispatch_fill_holds.read(cfg)["batch:x-1"]["since"]
            self.assertFalse(dispatch_fill_holds.put(cfg, "batch:x-1", "2 text findings", send))
            held = dispatch_fill_holds.read(cfg)["batch:x-1"]
            self.assertEqual((held["why"], held["since"], len(told)), ("2 text findings", since, 1))
            self.assertTrue(dispatch_fill_holds.put(cfg, "batch:y-1", "1 text finding", send))
            self.assertEqual(len(dispatch_fill_holds.lines(cfg)), 2)
            dispatch_fill_holds.clear_batches(cfg, frozenset({"y-1"}))
            self.assertEqual(list(dispatch_fill_holds.read(cfg)), ["batch:y-1"])


class Locked(unittest.TestCase):
    """A fill's drop and a person's keep of the same file at once: the keep, started once the drop has read the file and
    is about to write it, waits for that write and is not lost under it."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.cfg = make_config(Path(tmp.name))

    def race(self, module, drop, other):
        real, done = module._write, []

        def write(cfg, data):
            if threading.current_thread() is threading.main_thread() and not done:
                done.append(threading.Thread(target=other))
                done[0].start()
                done[0].join(0.5)
            real(cfg, data)
        with mock.patch.object(module, "_write", write):
            drop()
        done[0].join(10)
        self.assertFalse(done[0].is_alive())

    def test_a_text_kept_while_a_fill_drops_another_stays(self):
        for batch in ("old-1", "new-1"):
            dispatch_fill_holds.put(self.cfg, f"batch:{batch}", "held")
        dispatch_hold_text.keep(self.cfg, "old-1", "Closed the gap.\n", None, [].append)
        self.race(dispatch_hold_text, lambda: dispatch_hold_text.drop_except(self.cfg, frozenset({"new-1"})),
                  lambda: dispatch_hold_text.keep(self.cfg, "new-1", "Closed the other gap.\n", None, [].append))
        self.assertEqual(list(dispatch_hold_text.read(self.cfg)), ["new-1"])

    def test_a_hold_put_while_a_fill_clears_another_stays(self):
        dispatch_fill_holds.put(self.cfg, "batch:old-1", "held")
        self.race(dispatch_fill_holds, lambda: dispatch_fill_holds.clear_batches(self.cfg),
                  lambda: dispatch_fill_holds.put(self.cfg, dispatch_fill_holds.CANARY, "the prepare canary failed"))
        self.assertEqual(list(dispatch_fill_holds.read(self.cfg)), ["canary"])


class Strip(unittest.TestCase):
    def test_model_names_leave_the_prose_and_the_words_around_them_close_up(self):
        text = f"{FABLE} audit of core\n\n- the {FABLE} audit ({OPUS} 5.5) found it, so {HAIKU}: went on\n```\n{FABLE} in a fence\n```\n`{OPUS}` stays"
        out = dispatch_batch_text.strip_models(text)
        self.assertEqual(out, f"audit of core\n\n- the audit found it, so went on\n```\n{FABLE} in a fence\n```\n`{OPUS}` stays")
        self.assertEqual(dispatch_batch_text.strip_models("nothing to strip"), "nothing to strip")

    def test_the_cleaned_roadmap_line_passes_the_message_rules(self):
        raw = f"{FABLE} audit of the write flow (app-audit-1224), {SONNET} 5.5 reviewed it"
        self.assertTrue(prose_tells.check_message(raw, subject=False, git_comments=False))
        self.assertEqual(prose_tells.check_message(dispatch_batch_text.strip_models(raw), subject=False, git_comments=False), [])


if __name__ == "__main__":
    unittest.main()
