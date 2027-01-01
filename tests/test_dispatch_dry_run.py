import clean_env  # noqa: F401  # isort: skip
import argparse
import io
import unittest
from unittest import mock

from tasks import dispatch, dispatch_config


class DryRunRefusedTest(unittest.TestCase):
    def test_every_dispatch_command_either_honors_dry_run_or_refuses_it_before_anything_runs(self):
        parser = argparse.ArgumentParser()
        dispatch.add_parser(parser.add_subparsers(dest="command"))
        honored = {("fill", ()), ("fix", ()), ("drop", ()), ("requeue", ()), ("pre-read", ()), ("safety-read", ()), ("stop", ("--all",))}
        cases = [(a, ()) for a in dispatch.ACTIONS] + [("stop", ("--all",))]
        for action, extra in cases:
            with self.subTest(action=action, extra=extra), \
                    mock.patch("sys.stderr", new_callable=io.StringIO) as err, \
                    mock.patch.object(dispatch_config, "load", side_effect=dispatch_config.DispatchError("reached")) as load, \
                    mock.patch.object(dispatch, "stop_all_command", return_value=0) as stop_all:
                args = parser.parse_args(["dispatch", action, "x", *extra, "--project", "demo", "--dry-run"]
                                         if action not in ("settings", "set-undo") else
                                         ["dispatch", action, "--project", "demo", "--dry-run"])
                code = dispatch.command(args, lambda text: None)
                if (action, extra) in honored:
                    self.assertNotEqual(code, 2, err.getvalue())
                    self.assertTrue(load.called or stop_all.called)
                else:
                    self.assertEqual(code, 2)
                    self.assertFalse(load.called or stop_all.called)
                    self.assertIn("--dry-run is not honored", err.getvalue())
                    self.assertIn("stop --all", err.getvalue())


if __name__ == "__main__":
    unittest.main()
