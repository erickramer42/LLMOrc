import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from plugin.hooks import common

REAL_NOTICE = common.desktop_notice
EXAMPLE_DENY = Path(__file__).resolve().parent.parent / "plugin" / "hooks" / "deny.example.json"


class CoordCase(unittest.TestCase):
    """A projects.json with one project whose coordination block a test sets."""

    def setUp(self):
        notice = mock.patch.object(common, "desktop_notice")
        notice.start()
        self.addCleanup(notice.stop)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.state = self.tmp / "state"
        self.state.mkdir()
        self.projects = self.tmp / "projects.json"

    def configure(self, coordination="default", **entry):
        if coordination == "default":
            coordination = {"lane_prefix": "lane", "coordinator": "lane1", "state_dir": "state"}
        body = {"root": ".", **entry}
        if coordination is not None:
            body["coordination"] = coordination
        self.projects.write_text(json.dumps({"projects": {"demo": body}}), encoding="utf-8")

    def argv(self):
        return ["--project", "demo", "--projects-file", str(self.projects)]

    def board(self, *rows):
        text = "| Lane | Status |\n|---|---|\n" + "".join(f"| {a} | {b} |\n" for a, b in rows)
        (self.state / "coordination.md").write_text(text, encoding="utf-8")


def run_hook(module, argv, data=None, **kw):
    out, err = io.StringIO(), io.StringIO()
    with mock.patch("sys.stdin", io.StringIO(json.dumps(data if data is not None else {}))), \
            contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = module.main(argv, **kw)
    return code, out.getvalue(), err.getvalue()
