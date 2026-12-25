"""The prepare canary reads one source whichever process runs the fill: the live projects file's block and the orchestrator checkout's HEAD; a pass is the HEAD's own code, and prune keeps the tree a running canary runs from."""

import clean_env  # noqa: F401  # isort: skip
import sys
import unittest
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from tasks import dispatch_canary, dispatch_env, dispatch_runtime  # noqa: E402
from tasks.dispatch_config import Prepare  # noqa: E402
from tests.dispatch_fakes import completed  # noqa: E402
from tests.test_dispatch_canary import Base  # noqa: E402

MAIN = Path("/main-checkout")


class Source(Base):
    def test_a_runner_and_the_main_checkout_key_the_canary_alike(self):
        live = Prepare(("bash", "{tree}/scripts/seed.sh"), (), 5, ("scripts/env.sh",))
        pinned = self.cfg._replace(prepare=live._replace(timeout_min=99))
        main_key = dispatch_canary.key(self.cfg._replace(prepare=live), self.git)
        for name, cfg, in_snapshot in (("main", self.cfg, False), ("snapshot", pinned, True)):
            with self.subTest(name), mock.patch("tasks.dispatch_canary.profile_pin.read_path",
                                                return_value=Path("snapshot-copy") if in_snapshot else cfg.projects_file), \
                    mock.patch("tasks.dispatch_canary.live_prepare", return_value=live):
                dispatch_canary.gate(cfg, self.git, self.popen)
                self.assertEqual(dispatch_canary.read(self.cfg)["key"], main_key)
                self.cfg.state_dir.joinpath(dispatch_canary.FILE).unlink()

    def test_a_pass_is_the_code_of_the_checkouts_head(self):
        main = str(MAIN)

        def runner(head):
            def run(args, **kw):
                if args[:3] == ["git", "-C", main] and args[-1] == "HEAD":
                    return completed(head + "\n")
                return self.git(args, **kw)
            return run

        for name, head, state in (("same code", "c" * 40, "passed"), ("older snapshot", "d" * 40, "lost")):
            with self.subTest(name), mock.patch("tasks.dispatch_canary.dispatch_env.main_root", return_value=MAIN):
                self.cfg.state_dir.joinpath(dispatch_canary.FILE).unlink(missing_ok=True)
                self.assertEqual(dispatch_canary.run_canary(self.cfg, None, runner(head))["state"], state)

    def test_the_canary_starts_from_the_main_checkout_and_prune_keeps_its_tree_while_it_runs(self):
        with mock.patch("tasks.dispatch_canary.dispatch_env.main_root", return_value=MAIN):
            self.gate()
        self.assertEqual(self.popen.call_args.kwargs["cwd"], str(MAIN))
        base = dispatch_runtime.folder(self.cfg)
        tree = base / ("a" * 12)
        for running, kept in ((True, True), (False, False)):
            with self.subTest(running=running):
                tree.mkdir(parents=True, exist_ok=True)
                (tree / dispatch_env.MARKER).write_text("x", encoding="utf-8")
                state = dispatch_canary.read(self.cfg)
                state.update(root=str(tree), state="running" if running else "passed")
                dispatch_canary._write(self.cfg, state)
                self.alive["pid"] = True
                dispatch_runtime.prune(self.cfg, [], lambda *a, **k: completed(""))
                self.assertEqual(tree.exists(), kept)


if __name__ == "__main__":
    unittest.main()
