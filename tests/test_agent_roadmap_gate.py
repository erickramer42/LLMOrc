"""agent_tools roadmap gates: an open item held back by a date, another item or a person's decision."""

import clean_env  # noqa: F401  # isort: skip
import json
import sys
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from agent_tools import roadmap  # noqa: E402
from tasks import dispatch_source  # noqa: E402
from tests.test_agent_roadmap import RoadmapCase, item  # noqa: E402
from tests.test_dispatch_source import SourceCase  # noqa: E402

PAST, FUTURE = "2000-01-01", "2999-12-31"


class GateReason(unittest.TestCase):
    def test_each_kind_is_closed_until_its_own_condition(self):
        rows = [item("dep", 1), item("fin", 2, state="done", sha="a" * 40), item("run", 3, state="doing", lane="L1")]
        cases = [("no gate", {}, None),
                 ("date ahead", {"gate": "date:2026-06-10"}, "waits for 2026-06-10"),
                 ("date today", {"gate": "date:2026-06-09"}, None),
                 ("date passed", {"gate": "date:2026-06-08"}, None),
                 ("item open", {"gate": "item:dep"}, "waits for dep to be done"),
                 ("item doing", {"gate": "item:run"}, "waits for run to be done"),
                 ("item done", {"gate": "item:fin"}, None),
                 ("person", {"gate": "person:Ana"}, "waits for Ana's decision"),
                 ("not open work", {"gate": "person:Ana", "state": "doing"}, None)]
        for name, more, want in cases:
            with self.subTest(name):
                self.assertEqual(roadmap.gate_reason(item("g", 9, **more), rows, "2026-06-09"), want)


class LocalDay(unittest.TestCase):
    def test_the_day_is_the_one_on_the_local_clock_not_the_utc_day(self):
        west, east = timezone(timedelta(hours=-6)), timezone(timedelta(hours=9))
        cases = [("west, UTC day ahead", datetime(2026, 12, 31, 2, 0, tzinfo=timezone.utc), west, "2026-12-30"),
                 ("west, same day", datetime(2026, 12, 31, 12, 0, tzinfo=timezone.utc), west, "2026-12-31"),
                 ("east, UTC day behind", datetime(2026, 12, 30, 20, 0, tzinfo=timezone.utc), east, "2026-12-31"),
                 ("UTC", datetime(2026, 12, 31, 2, 0, tzinfo=timezone.utc), timezone.utc, "2026-12-31")]
        for name, now, tz, want in cases:
            with self.subTest(name):
                self.assertEqual(roadmap.local_day(now, tz), want)
        self.assertRegex(roadmap.local_day(), r"^\d{4}-\d\d-\d\d$")


class GateShape(RoadmapCase):
    def problems(self, *more) -> list:
        return roadmap.shape_problems([item("a", 1), item("b", 2), *more])

    def test_a_gate_is_one_of_the_three_forms(self):
        cases = [("date", "date:2026-02-30", "real day"), ("date words", "date:soon", "real day"),
                 ("empty person", "person:", "gate is"), ("unknown kind", "wait:a", "gate is"),
                 ("not a string", ["date:2026-01-01"], "gate is")]
        for name, gate, want in cases:
            with self.subTest(name):
                found = self.problems(item("c", 3, gate=gate))
                self.assertEqual(len(found), 1)
                self.assertIn(want, found[0])
        self.assertEqual(self.problems(item("c", 3, gate="date:2026-02-28"), item("d", 4, gate="person:Ana"),
                                       item("e", 5, gate="item:a")), [])

    def test_an_item_gate_names_another_item_and_no_circle(self):
        cases = [("unknown", [item("c", 3, gate="item:zz")], "item 'zz', which is not on the roadmap"),
                 ("itself", [item("c", 3, gate="item:c")], "waits for the item itself"),
                 ("two", [item("c", 3, gate="item:d"), item("d", 4, gate="item:c")], "c, d: their gates wait on each other"),
                 ("three", [item("c", 3, gate="item:e"), item("d", 4, gate="item:c"), item("e", 5, gate="item:d")],
                  "c, e, d: their gates wait on each other")]
        for name, more, want in cases:
            with self.subTest(name):
                found = self.problems(*more)
                self.assertEqual(len(found), 1)
                self.assertIn(want, found[0])

    def test_a_lane_cannot_change_a_gate(self):
        self.save([item("one", 1, gate="person:Ana"), item("two", 2)])
        self.assertEqual(self.run_cmd("snapshot", "--coordinator")[0], 0)
        self.save([item("one", 1), item("two", 2, gate=f"date:{FUTURE}")])
        status, out, _ = self.run_cmd("check")
        self.assertEqual(status, 1)
        self.assertIn("one: gate changed from 'person:Ana' to None", out)
        self.assertIn(f"two: gate changed from None to 'date:{FUTURE}'", out)


class GateList(RoadmapCase):
    def setUp(self):
        super().setUp()
        self.save([item("work", 1), item("later", 2, gate=f"date:{FUTURE}"), item("due", 3, gate=f"date:{PAST}"),
                   item("dep", 4), item("after", 5, gate="item:dep"), item("fin", 6, state="done", sha="a" * 40),
                   item("unblocked", 7, gate="item:fin"), item("ask", 8, gate="person:Ana")])

    def test_gated_items_list_apart_with_what_they_wait_for_and_the_rest_as_before(self):
        status, out, _ = self.run_cmd("list")
        self.assertEqual(status, 0)
        lines = out.splitlines()
        at = lines.index("gated, not open work:")
        self.assertEqual([ln.split()[1] for ln in lines[:at]], ["work", "due", "dep", "fin", "unblocked"])
        self.assertEqual([(ln.split()[1], ln.rsplit("[", 1)[1]) for ln in lines[at + 1:]],
                         [("later", f"waits for {FUTURE}]"), ("after", "waits for dep to be done]"),
                          ("ask", "waits for Ana's decision]")])

    def test_json_marks_only_the_gated_items(self):
        got = {i["id"]: i for i in json.loads(self.run_cmd("list", "--json")[1])["result"]}
        self.assertEqual({k for k, v in got.items() if "gated" in v}, {"later", "after", "ask"})
        self.assertEqual(got["later"]["gate"], f"date:{FUTURE}")

    def test_a_list_with_no_gated_item_prints_as_before(self):
        self.save([item("b", 2), item("a", 1, state="doing", lane="L1"), item("c", 3, gate=f"date:{PAST}")])
        status, out, _ = self.run_cmd("list")
        self.assertEqual(status, 0)
        self.assertNotIn("gated", out)
        self.assertEqual(out.splitlines(), [roadmap.line(i) for i in roadmap.listing(self.items(), None)])
        self.assertTrue(all("gated" not in i for i in json.loads(self.run_cmd("list", "--json")[1])["result"]))


class GateCommands(RoadmapCase):
    def test_take_refuses_a_gated_item_until_its_gate_opens(self):
        self.save([item("dep", 1), item("held", 2, gate="item:dep")])
        self.assertEqual(self.run_cmd("snapshot", "--coordinator")[0], 0)
        status, _, err = self.run_cmd("take", "held", "--lane", "L1")
        self.assertEqual(status, 1)
        self.assertIn("held is gated, it waits for dep to be done", err)
        self.assertEqual(self.by_id()["held"]["state"], "open")
        roadmap.take(self.cfg, "dep", "L1")
        roadmap.done(self.cfg, "dep", self.landed)
        self.assertEqual(self.run_cmd("take", "held", "--lane", "L1")[0], 0)

    def test_take_and_list_read_a_date_gate_against_the_local_day(self):
        self.save([item("held", 1, gate="date:2000-01-02")])
        self.assertEqual(self.run_cmd("snapshot", "--coordinator")[0], 0)
        west = timezone(timedelta(hours=-6))
        before = roadmap.local_day(datetime(2000, 1, 2, 3, 0, tzinfo=timezone.utc), west)
        self.assertEqual(before, "2000-01-01")
        with mock.patch.object(roadmap, "local_day", return_value=before):
            status, out, _ = self.run_cmd("list")
            self.assertEqual((status, "[waits for 2000-01-02]" in out), (0, True))
            status, _, err = self.run_cmd("take", "held", "--lane", "L1")
            self.assertEqual(status, 1)
            self.assertIn("held is gated, it waits for 2000-01-02", err)
        with self.assertRaises(roadmap.RoadmapError):
            roadmap.take(self.cfg, "held", "L1", day=lambda: before)
        opened = roadmap.local_day(datetime(2000, 1, 2, 7, 0, tzinfo=timezone.utc), west)
        self.assertEqual(roadmap.take(self.cfg, "held", "L1", day=lambda: opened)["state"], "doing")

    def test_gate_with_clear_and_a_gate_is_refused(self):
        self.assertEqual(self.run_cmd("gate", "one", "--gate", "person:Ana", "--coordinator")[0], 0)
        before = self.file.read_text(encoding="utf-8")
        status, _, err = self.run_cmd("gate", "one", "--gate", "date:2999-01-01", "--clear", "--coordinator")
        self.assertEqual(status, 1)
        self.assertIn("not both", err)
        self.assertEqual(self.file.read_text(encoding="utf-8"), before)

    def test_the_coordinator_sets_and_clears_a_gate(self):
        status, _, err = self.run_cmd("gate", "one", "--gate", "person:Ana")
        self.assertEqual((status, self.by_id()["one"].get("gate")), (1, None))
        self.assertIn("ask the coordinator", err)
        status, out, _ = self.run_cmd("gate", "one", "--gate", "person:  Ana  Ng", "--coordinator")
        self.assertEqual((status, out.strip(), self.by_id()["one"]["gate"]), (0, "one: gate person:Ana Ng", "person:Ana Ng"))
        self.assertEqual(self.run_cmd("check")[0], 0)
        status, out, _ = self.run_cmd("gate", "one", "--clear", "--coordinator")
        self.assertEqual((status, out.strip(), "gate" in self.by_id()["one"]), (0, "one: gate cleared", False))

    def test_a_gate_command_refuses_a_bad_request_and_changes_nothing(self):
        before = self.file.read_text(encoding="utf-8")
        cases = [("no gate", ["one"], "needs --gate"), ("bad form", ["one", "--gate", "someday"], "gate is date:"),
                 ("unknown item", ["one", "--gate", "item:zz"], "not on the roadmap"),
                 ("done item", ["old", "--gate", "person:Ana"], "only an open item is gated"),
                 ("no such id", ["zz", "--gate", "person:Ana"], "no item 'zz'")]
        for name, argv, want in cases:
            with self.subTest(name):
                status, _, err = self.run_cmd("gate", *argv, "--coordinator")
                self.assertEqual(status, 1)
                self.assertIn(want, err)
                self.assertEqual(self.file.read_text(encoding="utf-8"), before)

    def test_add_and_intake_take_a_gate(self):
        self.assertEqual(self.run_cmd("add", "new", "--title", "New", "--rank", "1", "--size", "S", "--gate", "date:2999-01-01",
                                      "--coordinator")[0], 0)
        self.assertEqual(self.run_cmd("intake", "--title", "Wait for Ana", "--size", "S", "--tags", "A-low", "--gate", "person:Ana",
                                      "--coordinator")[0], 0)
        self.assertEqual((self.by_id()["new"]["gate"], self.by_id()["wait-ana"]["gate"]), ("date:2999-01-01", "person:Ana"))
        self.assertNotIn("gate", self.by_id()["one"])


class GateQueue(SourceCase):
    def test_the_dispatcher_queues_a_gated_item_only_once_its_gate_opens(self):
        rows = roadmap.read(self.rcfg.file)
        by = {r["id"]: r for r in rows}
        for key, gate in (("a", f"date:{FUTURE}"), ("e", "item:b")):
            by[key]["gate"] = gate
        self.save(rows)
        self.assertEqual([i.key for i in dispatch_source.read("demo").items], ["f"])
        by["a"]["gate"], by["e"]["gate"] = f"date:{PAST}", "item:d"
        self.save(rows)
        self.assertEqual([i.key for i in dispatch_source.read("demo").items], ["e", "a"])

    def test_the_queue_reads_a_date_gate_against_the_local_day(self):
        rows = roadmap.read(self.rcfg.file)
        next(r for r in rows if r["id"] == "a")["gate"] = "date:2000-01-02"
        self.save(rows)
        with mock.patch.object(roadmap, "local_day", return_value="2000-01-01"):
            self.assertNotIn("a", [i.key for i in dispatch_source.read("demo").items])
        with mock.patch.object(roadmap, "local_day", return_value="2000-01-02"):
            self.assertIn("a", [i.key for i in dispatch_source.read("demo").items])


if __name__ == "__main__":
    unittest.main()
