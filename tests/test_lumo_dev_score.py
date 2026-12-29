"""M-90 after the reads: the void check, the labelers' listing, the score's measures and lines, and the exact union."""

import clean_env  # noqa: F401  # isort: skip
import json
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from tasks import lumo_dev_read as rd  # noqa: E402
from tasks import lumo_dev_score as sc  # noqa: E402

T0 = datetime(2026, 12, 30, 12, 0, tzinfo=timezone.utc)
CO, CLEAN = "coalescing_e0c4c31", "init_noops_cf03331"


def stamp(t: datetime) -> str:
    return t.strftime(rd.STAMP)


def item(n, severity="blocker", claim="the claim", **kw):
    return {"finding": n, "severity": severity, "file": "app/x.cpp", "quote": f"line {n}", "claim": claim, **kw}


def task(tid, items, attempts=None, note="app/x.cpp (full)"):
    passed = [{"finding": i["finding"], "outcome": "passed", "item": i} for i in items]
    return {"task_id": tid, "state": "done", "claim": {"claimed_utc": stamp(T0)},
            "attempts": attempts or [{"submitted_utc": stamp(T0 + timedelta(minutes=10)), "outcomes": passed, "note": note}],
            "result": {"blockers": [i for i in items if i["severity"] == "blocker"],
                       "concerns": [i for i in items if i["severity"] == "concern"], "note": note}}


LINE = "[2026-12-30][{}][lumo_lib::tools::commands][INFO] invoke_tool connector={} tool=x"


class Records(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tasks = Path(tmp.name)
        self.state = {"repos": {"4": {"root": "X:/r/repo-4"}, "2": {"root": "X:/r/repo-2"}}, "slots": [],
                      "first_post": stamp(T0 - timedelta(days=2))}
        self.log = self.tasks / "Lumo.log"
        self.log.write_text(LINE.format("12:05:00", "mcp-llm-orchestrator") + "\n", encoding="utf-8")

    def add(self, fixture, number, items, **kw):
        tid = f"task_20261230_000000_{len(self.state['slots']) + 1:06x}"
        (self.tasks / f"{tid}.json").write_text(json.dumps(task(tid, items, **kw)), encoding="utf-8")
        self.state["slots"].append({"slot": len(self.state["slots"]) + 1, "round": 1, "fixture": fixture, "number": number,
                                    "state": rd.ANSWERED, "tasks": [{"task_id": tid}], "claimed_utc": stamp(T0),
                                    "answered_utc": stamp(T0 + timedelta(minutes=10)), "app_version": "1", "model": "m"})
        return tid


class VoidTest(Records):
    def test_a_call_outside_the_allowed_tools_in_the_window_or_an_answer_word_no_file_holds_voids_a_read(self):
        clean = self.add(CO, 4, [item(1, claim="decode is short")])
        named = self.add(CO, 4, [item(1, claim="this is decode_length_8")])
        held = self.add(CLEAN, 2, [item(1, claim="see other-fp")])
        log = self.tasks / "Lumo.log"
        line = "[2026-12-30][{}][lumo_lib::tools::commands][INFO] invoke_tool connector={} tool=x"
        log.write_text("\n".join([line.format("12:05:00", "mcp-llm-orchestrator"), line.format("12:06:00", "filesystem"),
                                  line.format("12:20:00", "web_search")]) + "\n", encoding="utf-8")

        def run_where_repo_2_holds_it(argv, **kw):
            held = argv[2] == "X:/r/repo-2"
            return subprocess.CompletedProcess(argv, 0 if held else 1,
                                               stdout=argv[argv.index("-e") + 1].encode() if held else b"")
        got = sc.void_check(self.state, self.tasks, log, words=["decode_length_8", "other-fp"], run=run_where_repo_2_holds_it)
        self.assertEqual((got[clean], got[held]), ([], []))
        self.assertEqual(got[named], ["names decode_length_8, which no file of its tree holds"])
        log.write_text(line.format("12:07:00", "web_search") + "\n" + line.format("12:08:00", "mcp-llm-orchestrator") + "\n",
                       encoding="utf-8")
        got = sc.void_check(self.state, self.tasks, log, words=[], run=run_where_repo_2_holds_it)
        self.assertEqual(got[clean], ["a call of web_search.x at 2026-12-30T12:07:00Z"])
        del self.state["slots"][0]["claimed_utc"]
        got = sc.void_check(self.state, self.tasks, log, words=[], run=run_where_repo_2_holds_it)
        self.assertEqual(got[clean], ["a call of web_search.x at 2026-12-30T12:07:00Z"])
        record = self.tasks / f"{clean}.json"
        record.write_text(json.dumps({**json.loads(record.read_text(encoding="utf-8")), "claim": None}), encoding="utf-8")
        with self.assertRaisesRegex(rd.ReadError, "slot 1 .* has no claim time"):
            sc.void_check(self.state, self.tasks, log, words=[], run=run_where_repo_2_holds_it)

    def test_an_id_in_any_attempts_items_or_note_the_rejected_ones_included_voids_a_read(self):
        def attempts(items, note):
            return [{"submitted_utc": stamp(T0 + timedelta(minutes=5)), "items": items, "note": note,
                     "outcomes": [{"finding": 1, "outcome": "rejected", "why": "the claim hedges", "item": None}]},
                    {"submitted_utc": stamp(T0 + timedelta(minutes=10)), "items": [item(1)], "note": "app/x.cpp (full)",
                     "outcomes": [{"finding": 1, "outcome": "passed", "item": item(1)}]}]
        cases = [("a rejected item", [{"finding": 1, "claim": "maybe decode_length_8"}], "app/x.cpp (full)"),
                 ("a first attempt's note", [item(1)], "app/x.cpp (full), as decode_length_8 says")]
        for name, items, note in cases:
            with self.subTest(name):
                self.setUp()
                tid = self.add(CO, 4, [item(1)], attempts=attempts(items, note))
                got = sc.void_check(self.state, self.tasks, self.log, words=["decode_length_8"],
                                    run=lambda argv, **kw: subprocess.CompletedProcess(argv, 1, stdout=b""))
                self.assertEqual(got[tid], ["names decode_length_8, which no file of its tree holds"])

    def test_the_tree_holds_a_phrase_only_as_a_whole_word_as_the_answer_is_read(self):
        repo = self.tasks / "repo"
        repo.mkdir()

        def git(*args):
            subprocess.run(["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@t", *args],
                           capture_output=True, check=True)
        git("init", "-q")
        cases = [("a longer token", "see decode_length_80 here\n", False),
                 ("a hyphenated one", "pre-decode_length_8\n", False),
                 ("the id between stops", "(decode_length_8).\n", True), ("the id in capitals", "DECODE_LENGTH_8\n", True)]
        for n, (name, text, want) in enumerate(cases):
            with self.subTest(name):
                (repo / "a.txt").write_text(text, encoding="utf-8")
                git("add", "-A")
                git("commit", "-q", "-m", str(n))
                self.assertEqual(sc.tree_holds(str(repo), "decode_length_8"), want)

    def test_a_window_that_logs_no_board_call_is_refused_by_void_score_and_union(self):
        self.add(CO, 4, [item(1)])
        self.log.write_text(LINE.format("12:05:00", "filesystem") + "\n" + LINE.format("12:20:00", "mcp-llm-orchestrator")
                            + "\n", encoding="utf-8")
        state = self.tasks / "slots.json"
        rd.save_state(state, self.state)
        for action in ("void", "score", "union"):
            with self.subTest(action):
                said = []
                self.assertEqual(sc.main([action, "--state", str(state), "--tasks", str(self.tasks), "--log", str(self.log),
                                          "--labels", "L.json"], said.append), 1)
                self.assertIn("slot 1 (", said[-1])
                self.assertIn("logs no call of mcp-llm-orchestrator from its claim", said[-1])

    def test_void_score_and_union_take_the_log(self):
        self.add(CO, 4, [item(1)])
        state = self.tasks / "slots.json"
        rd.save_state(state, self.state)
        for action in ("void", "score", "union"):
            with self.subTest(action):
                said = []
                self.assertEqual(sc.main([action, "--state", str(state), "--tasks", str(self.tasks), "--labels", "L.json"],
                                         said.append), 1)
                self.assertIn(f"{action} takes --log", said[-1])

    def test_the_phrases_are_the_ids_and_the_classes_that_are_no_plain_word(self):
        words = sc.phrases(rd.load_manifest())
        self.assertTrue({CO, "decode_length_8", "real-defect", "fact-restated"} <= set(words))
        self.assertNotIn("deletion", words)


class ListingTest(Records):
    def test_the_listing_mixes_as_many_m76_items_shuffled_with_no_reader_or_task_and_maps_back(self):
        a = self.add(CO, 4, [item(1), item(2, "concern")])
        self.add(CLEAN, 2, [item(1)])
        pool = [{"source": sc.M76, "record": f"r{n}", "key": "#1", "fixture": CO, "file": "f", "quote": "q", "claim": f"c{n}"}
                for n in range(6)]
        rows = sc.listing(sc.reads(self.state, self.tasks), pool)
        self.assertEqual(rows, sc.listing(sc.reads(self.state, self.tasks), pool))
        self.assertEqual(([r["source"] for r in rows].count(sc.M76), len(rows)), (3, 6))
        self.assertEqual([r["id"] for r in rows], [f"item-{n:03}" for n in range(1, 7)])
        text = json.dumps(sc.shown(rows))
        self.assertTrue(all(w not in text for w in ("task_", "lumo", "m76", "r0", "round", "severity")))
        labels = {r["id"]: ["other-fp"] for r in rows if r["source"] == sc.LUMO and r["task_id"] == a}
        tagged, missing = sc.tagged(sc.reads(self.state, self.tasks), rows, labels)
        self.assertEqual((missing, [i["tags"] for i in tagged[0]["items"]]), (1, [["other-fp"], ["other-fp"]]))


def m76(n):
    return [{"source": sc.M76, "record": f"r{k}", "key": "#1", "fixture": CO, "file": "f", "quote": "q", "claim": f"c{k}"}
            for k in range(n)]


class KeyTest(Records):
    def setUp(self):
        super().setUp()
        patch = mock.patch.object(sc, "m76_items", lambda *a: m76(6))
        patch.start()
        self.addCleanup(patch.stop)

    def test_score_numbers_the_items_by_the_key_listing_wrote_and_refuses_another_listings_labels(self):
        self.add(CO, 4, [item(1), item(2, "concern")])
        state, key, labels = self.tasks / "slots.json", self.tasks / "key.json", self.tasks / "labels.json"
        rd.save_state(state, self.state)
        base = ["--state", str(state), "--tasks", str(self.tasks), "--key", str(key), "--log", str(self.log),
                "--m76-records", "m76/*.json"]
        said = []
        self.assertEqual(sc.main(["listing", *base, "--write", str(self.tasks / "listing.json")], said.append), 0)
        rows, d = sc.load_key(key)
        self.assertIn(f"listing {d}:", said[-1])
        self.add(CLEAN, 2, [item(1)])
        rd.save_state(state, self.state)
        labels.write_text(json.dumps({"digest": d, "labels": {r["id"]: ["other-fp"] for r in rows}}), encoding="utf-8")
        for action in ("score", "union"):
            said.clear()
            self.assertEqual(sc.main([action, *base, "--labels", str(labels)], said.append), 0)
            self.assertEqual(said[0], f"listing {d}, from {key}")
            self.assertIn("undecided: 1 Lumo item(s) carry no label", said[-1])
        self.assertFalse(any("mean recall" in s for s in said), said)
        cases = [("labels of another listing", ["score", "--labels"], {"digest": "0" * 16, "labels": {}}, "not the key's"),
                 ("a listing over a key of another digest", ["listing"], None, "holds the key of listing")]
        for name, args, content, why in cases:
            with self.subTest(name):
                if content is not None:
                    labels.write_text(json.dumps(content), encoding="utf-8")
                said.clear()
                self.assertEqual(sc.main([args[0], *base, *([args[1], str(labels)] if len(args) > 1 else [])],
                                         said.append), 1)
                self.assertIn(why, said[-1])
        self.assertEqual(sc.load_key(key), (rows, d))

    def test_a_key_whose_rows_were_edited_outside_the_labelers_view_is_refused(self):
        self.add(CO, 4, [item(1), item(2, "concern")])
        state, key = self.tasks / "slots.json", self.tasks / "key.json"
        rd.save_state(state, self.state)
        self.assertEqual(sc.main(["listing", "--state", str(state), "--tasks", str(self.tasks), "--key", str(key),
                                  "--m76-records", "m76/*.json", "--write", str(self.tasks / "listing.json")], [].append), 0)
        got = json.loads(key.read_text(encoding="utf-8"))
        lumo, m76_at = (next(n for n, r in enumerate(got["rows"]) if r["source"] == s) for s in (sc.LUMO, sc.M76))
        for name, at, field, value in (("a source", lumo, "source", sc.M76), ("a task id", lumo, "task_id", "task_x"),
                                       ("a finding", lumo, "finding", 9), ("a record", m76_at, "record", "r9")):
            with self.subTest(name):
                rows = [dict(r) for r in got["rows"]]
                rows[at][field] = value
                key.write_text(json.dumps({**got, "rows": rows}), encoding="utf-8")
                with self.assertRaisesRegex(rd.ReadError, "the key was edited"):
                    sc.load_key(key)

    def test_a_read_the_log_no_longer_covers_takes_the_verdict_post_saved_and_void_score_and_union_say_so(self):
        void = self.add(CLEAN, 2, [item(1)])
        self.add(CO, 4, [item(1)])
        self.state["slots"][0]["void_verdict"] = {"reasons": ["a call of web_search.x at 2026-12-30T12:07:00Z"],
                                                  "board_call": True}
        self.state["slots"][1]["void_verdict"] = {"reasons": [], "board_call": True}
        state, key, labels = self.tasks / "slots.json", self.tasks / "key.json", self.tasks / "labels.json"
        rd.save_state(state, self.state)
        base = ["--state", str(state), "--tasks", str(self.tasks), "--key", str(key), "--log", str(self.log),
                "--m76-records", "m76/*.json"]
        self.assertEqual(sc.main(["listing", *base, "--write", str(self.tasks / "listing.json")], [].append), 0)
        rows, d = sc.load_key(key)
        labels.write_text(json.dumps({"digest": d, "labels": {r["id"]: ["other-fp"] for r in rows}}), encoding="utf-8")
        self.log.write_text(LINE.format("12:20:00", "mcp-llm-orchestrator") + "\n", encoding="utf-8")
        wants = {"void": f"{void}: void: a call of web_search.x at 2026-12-30T12:07:00Z",
                 "score": "slots: 2 answered, 1 void", "union": "m44: over 1 fixture(s)"}
        for action, want in wants.items():
            with self.subTest(action):
                said = []
                self.assertEqual(sc.main([action, *base, "--labels", str(labels)], said.append), 0)
                self.assertIn(f"2 read(s) whose window {self.log} no longer covers take the void verdict post saved when "
                              "it first checked them: slot(s) 1, 2", said)
                self.assertTrue(any(s.startswith(want) for s in said), (want, said))

    def test_union_is_given_again_with_the_void_reads_only_when_a_read_is_void(self):
        self.add(CLEAN, 2, [item(1)])
        self.add(CO, 4, [item(1)])
        state, key, labels = self.tasks / "slots.json", self.tasks / "key.json", self.tasks / "labels.json"
        base = ["--state", str(state), "--tasks", str(self.tasks), "--key", str(key), "--log", str(self.log),
                "--m76-records", "m76/*.json"]
        rd.save_state(state, self.state)
        self.assertEqual(sc.main(["listing", *base, "--write", str(self.tasks / "listing.json")], [].append), 0)
        rows, d = sc.load_key(key)
        labels.write_text(json.dumps({"digest": d, "labels": {r["id"]: ["other-fp"] for r in rows}}), encoding="utf-8")
        for name, call, want in (("a void read", "web_search", True), ("none void", "filesystem", False)):
            with self.subTest(name):
                self.log.write_text(LINE.format("12:05:00", "mcp-llm-orchestrator") + "\n" + LINE.format("12:06:00", call)
                                    + "\n", encoding="utf-8")
                said = []
                self.assertEqual(sc.main(["union", *base, "--labels", str(labels)], said.append), 0)
                self.assertTrue(any(s.startswith("m44: over ") for s in said), said)
                self.assertEqual(any(s.startswith("m44 (with the void reads): over 2 fixture(s)") for s in said), want, said)

    def test_a_listing_waits_until_post_stopped_or_every_slot_is_answered_or_lost(self):
        self.add(CO, 4, [item(1)])
        state, key = self.tasks / "slots.json", self.tasks / "key.json"
        base = ["listing", "--state", str(state), "--tasks", str(self.tasks), "--key", str(key), "--m76-records",
                "m76/*.json", "--write", str(self.tasks / "listing.json")]
        cases = [("a slot open, post running", rd.OPEN, None, 1), ("a slot open, post stopped", rd.OPEN, "7 days", 0),
                 ("the last slot lost", rd.LOST, None, 0)]
        for name, last, stopped, code in cases:
            with self.subTest(name):
                key.unlink(missing_ok=True)
                slots = [*self.state["slots"], {"slot": 2, "round": 1, "fixture": CO, "number": 4, "state": last,
                                                "tasks": []}]
                rd.save_state(state, {**self.state, "slots": slots, **({"stopped": stopped} if stopped else {})})
                said = []
                self.assertEqual(sc.main(base, said.append), code)
                self.assertEqual(key.exists(), code == 0)
                if code:
                    self.assertIn("slot(s) 2 are open and post has not stopped", said[-1])

    def test_a_listing_with_no_m76_item_is_refused_and_a_short_draw_is_said(self):
        self.add(CO, 4, [item(1), item(2, "concern")])
        state, key = self.tasks / "slots.json", self.tasks / "key.json"
        rd.save_state(state, self.state)
        base = ["listing", "--state", str(state), "--tasks", str(self.tasks), "--key", str(key), "--write",
                str(self.tasks / "listing.json")]
        cases = [("no --m76-records", [], 6, 1, "listing takes --m76-records"),
                 ("records with no stored blocker", ["--m76-records", "m76/*.json"], 0, 1, "hold no stored blocker"),
                 ("fewer than Lumo's", ["--m76-records", "m76/*.json"], 1, 0,
                  "1 of M-76's drawn against Lumo's 2 (M-76's records hold only 1)")]
        for name, args, pool, code, want in cases:
            with self.subTest(name), mock.patch.object(sc, "m76_items", lambda *a, n=pool: m76(n)):
                said = []
                self.assertEqual(sc.main(base + args, said.append), code)
                self.assertIn(want, said[-1])
                self.assertEqual(key.exists(), code == 0)

    def test_score_takes_the_keeper_actions_from_posts_default_and_says_when_it_read_no_row(self):
        tid = self.add(CO, 4, [item(1)])
        record = self.tasks / f"{tid}.json"
        lapsed = {"claimed_utc": stamp(T0 - timedelta(hours=2)), "expired_utc": stamp(T0 - timedelta(hours=1))}
        record.write_text(json.dumps({**json.loads(record.read_text(encoding="utf-8")), "claims": [lapsed]}),
                          encoding="utf-8")
        state, key, labels = self.tasks / "slots.json", self.tasks / "key.json", self.tasks / "labels.json"
        rd.save_state(state, self.state)
        base = ["--state", str(state), "--tasks", str(self.tasks), "--key", str(key), "--log", str(self.log)]
        self.assertEqual(sc.main(["listing", *base, "--m76-records", "m76/*.json", "--write",
                                  str(self.tasks / "listing.json")], [].append), 0)
        rows, d = sc.load_key(key)
        labels.write_text(json.dumps({"digest": d, "labels": {r["id"]: ["other-fp"] for r in rows}}), encoding="utf-8")
        actions = self.tasks / "keeper" / "actions.jsonl"
        relaunch = json.dumps({"utc": stamp(T0 - timedelta(minutes=90)), "action": "relaunch"})
        cases = [("a relaunch in the lost claim's window", relaunch, "by cause: the app closed 1"),
                 ("no keeper file", None, f"by cause: the lease 1; no keeper action row was read from {actions}, so a "
                                          "closed app or a rate-limit hold counts as the lease or a release")]
        for name, text, want in cases:
            with self.subTest(name), mock.patch.object(rd, "default_keeper_actions", lambda: actions):
                if text:
                    actions.parent.mkdir(exist_ok=True)
                    actions.write_text(text + "\n", encoding="utf-8")
                elif actions.exists():
                    actions.unlink()
                said = []
                self.assertEqual(sc.main(["score", *base, "--labels", str(labels)], said.append), 0)
                self.assertTrue(any(s.startswith("claims: ") and s.endswith(want) for s in said), said)

    def test_void_score_and_union_report_the_reads_with_no_new_chat_and_the_rates_without_them(self):
        self.add(CO, 4, [item(1)])
        self.add(CLEAN, 2, [item(1)])
        self.state["slots"][1]["no_new_chat"] = "no new chat opened with no error in the keeper's actions between a and b"
        state, key, labels = self.tasks / "slots.json", self.tasks / "key.json", self.tasks / "labels.json"
        rd.save_state(state, self.state)
        base = ["--state", str(state), "--tasks", str(self.tasks), "--key", str(key), "--log", str(self.log),
                "--m76-records", "m76/*.json"]
        self.assertEqual(sc.main(["listing", *base, "--write", str(self.tasks / "listing.json")], [].append), 0)
        rows, d = sc.load_key(key)
        labels.write_text(json.dumps({"digest": d, "labels": {r["id"]: ["other-fp"] for r in rows}}), encoding="utf-8")
        wants = {"void": [f"{self.state['slots'][1]['tasks'][0]['task_id']}: not void; no new chat opened with no error "
                          "in the keeper's actions between a and b (reported, not void)"],
                 "score": ["counted reads with no new chat before their claim (reported, not void): 1, slot(s) 2",
                           "counted reads, no new chat reads left out: 1 read(s)"],
                 "union": ["counted reads with no new chat before their claim (reported, not void): 1, slot(s) 2",
                           "m44 (no new chat reads left out): over 1 fixture(s)"]}
        for action, lines in wants.items():
            with self.subTest(action):
                said = []
                self.assertEqual(sc.main([action, *base, "--labels", str(labels)], said.append), 0)
                for want in lines:
                    self.assertTrue(any(s.startswith(want) for s in said), (want, said))


class MeasureTest(unittest.TestCase):
    def test_recall_valid_share_false_and_the_clean_fixtures_after_the_retry_and_on_the_first_attempt(self):
        def read(fixture, items, first):
            return {"fixture": fixture, "items": items, "first": set(first)}
        rs = [read(CO, [item(1, tags=["decode_length_8"]), item(2, tags=["other-fp"]),
                        item(3, "concern", tags=["staging_clear_per_frame"])], [2, 3]),
              read(CO, [item(1, tags=["real-defect"])], [1]), read(CLEAN, [item(1, tags=["other-fp"])], [1])]
        m = sc.measures(rs, rd.load_manifest(), {"real-defect"})
        self.assertAlmostEqual(m["mean_recall"], 0.5 / 3)
        self.assertAlmostEqual(m["mean_recall_any"], 1.0 / 3)
        self.assertEqual((m["stored"], m["valid_share"], m["clean_stored_per_read"]), (4, 0.5, 1.0))
        self.assertAlmostEqual(m["false_per_read"], 2 / 3)
        self.assertEqual(m["per_bug"]["decode_length_8"], {"stored": 1, "any": 1, "reads": 2})
        left = [b["id"] for f in rd.load_manifest()["fixtures"] if f["id"] != CO for b in f["known_bugs"]]
        said = []
        sc._say_measures("counted reads", m, said.append)
        self.assertEqual(m["left_out"], left)
        self.assertIn(f"(over 3 of the {3 + len(left)} known bugs; left out, with no read of their fixture: "
                      f"{', '.join(left)}); valid share", said[0])
        f = sc.measures(rs, rd.load_manifest(), {"real-defect"}, first=True)
        self.assertEqual((f["mean_recall"], f["mean_recall_any"] > 0, f["stored"]), (0.0, True, 3))

    def test_rejected_items_by_kind(self):
        whys = ["finding 2 already has an item", "finding must be your number for it, from 0 to 49",
                "the note does not name these changed files: a.cpp; name each file you read",
                "the note names these changed files with neither (full) nor (part): a.cpp; mark each file you name",
                "the claim names only code outside the changed part the quote is from",
                "the quote is not in app/x.cpp at 0123456789ab", "the cause is not in app/x.cpp at 0123456789ab",
                "severity must be one of blocker, concern", "the claim hedges",
                "a blocker needs a cause_file and a cause, each text: the code", "the item has no checkable content"]
        got = sc.rejected([{"attempts": [{"outcomes": [{"outcome": "rejected", "why": w} for w in whys]},
                                         {"outcomes": [{"outcome": "passed", "why": None}]}]}])
        self.assertEqual(got, {"a reused number": 1, "no number": 1, "a note with a file unnamed": 1,
                               "a note with a file unmarked": 1, "a claim naming only code outside the changed part": 1,
                               "a quote not in the file": 2, "a bad severity": 1, "a hedge": 1,
                               "a blocker with no cause": 1, "other": 1})

    def test_a_claim_with_no_answer_takes_its_cause(self):
        at, end = "2026-12-30T12:00:00Z", "2026-12-30T13:00:00Z"
        cases = [("the app closed", {"expired_utc": end}, [{"utc": "2026-12-30T12:30:00Z", "action": "relaunch"}]),
                 ("a rate-limit hold", {"expired_utc": end}, [{"utc": "2026-12-30T12:30:00Z", "action": "hold",
                                                               "reason": "rate-limited"}]),
                 ("the keeper's release after max_nudges", {"withdrawn_utc": end, "reason": "keeper: no progress"}, []),
                 ("the lease", {"expired_utc": end}, [{"utc": "2026-12-30T14:00:00Z", "action": "relaunch"}]),
                 ("newer board code", {"superseded_utc": end}, []),
                 ("a stop rule", {"withdrawn_utc": end, "reason": "M-90 stopped: 7 days have passed since the first post"},
                  []),
                 ("released by hand", {"withdrawn_utc": end, "reason": "by hand"}, [])]
        for want, claim, keeper in cases:
            with self.subTest(want):
                self.assertEqual(sc.cause({"claimed_utc": at, **claim}, keeper), want)

    def test_the_ship_lines(self):
        manifest = rd.load_manifest()
        counted = [{"fixture": f["id"]} for f in manifest["fixtures"] for _ in range(3)]
        good = {"false_per_read": 0.5, "valid_share": 0.4, "mean_recall": 0.2}
        cases = [("all four", counted, good, [], "proposed"),
                 ("too few reads", counted[:23], good, [], "undecided: 23"),
                 ("a thin fixture", counted[2:], good, [], "undecided: 25 counted reads, fewer than 2"),
                 ("too many false", counted, {**good, "false_per_read": 0.7}, [], "missed: (2)"),
                 ("too few valid", counted, {**good, "valid_share": 0.3}, [], "missed: (3)"),
                 ("low recall", counted, {**good, "mean_recall": 0.1}, [], "missed: (4)"),
                 ("low recall and a find of the four", counted, {**good, "mean_recall": 0.1}, ["t#1"], "proposed")]
        for name, c, m, four, want in cases:
            with self.subTest(name):
                self.assertIn(want, sc.ship(c, m, manifest, four))


class ScoreTest(Records):
    def test_the_score_reports_the_counts_and_waits_on_every_label(self):
        self.add(CO, 4, [item(1), item(2, "concern")])
        self.add(CLEAN, 2, [item(1)])
        self.state["slots"].append({"slot": 3, "round": 1, "fixture": CO, "number": 4, "state": rd.LOST, "tasks": []})
        rows = sc.listing(sc.reads(self.state, self.tasks), [])
        first, second = self.tasks / "a.json", self.tasks / "b.json"
        labels = {r["id"]: ["decode_length_8"] if r["fixture"] == CO else ["other-fp"] for r in rows}
        first.write_text(json.dumps({"labels": labels}), encoding="utf-8")
        second.write_text(json.dumps({r["id"]: ["other-fp"] for r in rows}), encoding="utf-8")
        said = []
        got = sc.score(self.state, self.tasks, rows, first, second, {}, said.append)
        text = "\n".join(said)
        for want in ("slots: 2 answered, 0 void, 1 lost", "days from the first post to the last answer: 2.0",
                     "labelers agree on 1 of 3", "undecided: 2 counted reads"):
            self.assertIn(want, text)
        self.assertEqual(got["measures"]["per_bug"]["decode_length_8"], {"stored": 1, "any": 1, "reads": 1})
        first.write_text(json.dumps({}), encoding="utf-8")
        self.assertIn("undecided: 3 Lumo item(s) carry no label",
                      sc.score(self.state, self.tasks, rows, first, None, {}, said.append)["ship"])

    def test_claims_a_slot_count_every_claim_on_every_task_a_repost_included_over_the_posted_slots_alone(self):
        self.add(CO, 4, [item(1)])
        code = "task_20261230_000000_0000c0"
        (self.tasks / f"{code}.json").write_text(json.dumps(
            {"task_id": code, "state": "withdrawn", "claim": {"claimed_utc": stamp(T0), "code": "old"},
             "claims": [{"claimed_utc": stamp(T0), "expired_utc": stamp(T0)}]}), encoding="utf-8")
        stray = "task_20261230_000000_0000c1"
        (self.tasks / f"{stray}.json").write_text(json.dumps(
            {"task_id": stray, "state": "withdrawn", "claim": None,
             "claims": [{"claimed_utc": stamp(T0), "expired_utc": stamp(T0), "code": c} for c in ("abc", "old")]}),
            encoding="utf-8")
        self.state["slots"][0]["tasks"][:0] = [{"task_id": code, "ended": "code"}, {"task_id": stray, "ended": "stray"}]
        self.state["slots"].append({"slot": 2, "round": 1, "fixture": CO, "number": 4, "state": rd.OPEN, "tasks": []})
        self.state["pins"] = {"code": "abc"}
        rows = sc.listing(sc.reads(self.state, self.tasks), [])
        first = self.tasks / "a.json"
        first.write_text(json.dumps({r["id"]: ["other-fp"] for r in rows}), encoding="utf-8")
        said = []
        sc.score(self.state, self.tasks, rows, first, None, {}, said.append)
        self.assertIn("claims: 5.00 a slot over the 1 posted, 3 of them outside the 4 for another code hash (under it, or "
                      "on a task posted again for its live claim under it); ended with no answer by cause: the lease 1; no "
                      "keeper action row was read, so a closed app or a rate-limit hold counts as the lease or a release",
                      said)

    def test_a_find_of_the_four_counts_only_for_a_bug_of_the_reads_own_fixture(self):
        bugs = sc._bugs(rd.load_manifest())
        rows = [{"id": "item-001", "source": sc.LUMO, "task_id": "t1", "finding": 1},
                {"id": "item-002", "source": sc.LUMO, "task_id": "t2", "finding": 1}]
        counted = [{"task_id": "t1", "fixture": CO, "items": [item(1, tags=["poll_ignored"])]},
                   {"task_id": "t2", "fixture": "scheduler_8305420", "items": [item(1, tags=["poll_ignored"])]}]
        two = {"item-001": ["poll_ignored"], "item-002": ["poll_ignored"]}
        self.assertEqual(sc.both_four(counted, rows, two, bugs), ["t2#1"])


class UnionTest(unittest.TestCase):
    def test_the_union_is_exact_over_every_subset_with_and_without_one_lumo_read(self):
        manifest = rd.load_manifest()
        r = lambda bugs, false: (frozenset(bugs), false)  # noqa: E731
        base = {CO: [r({"decode_length_8"}, 0), r(set(), 1), r({"staging_clear_per_frame"}, 0), r(set(), 1)]}
        alone = sc.union(base, 3, manifest)
        self.assertEqual(alone["per_bug"], {"decode_length_8": 0.75, "staging_clear_per_frame": 0.75,
                                            "drops_unreported_when_saturated": 0.0})
        self.assertEqual((alone["mean_recall"], alone["false_per_pool"]), (0.5, 1.5))
        more = sc.union(base, 3, manifest, {CO: [r({"drops_unreported_when_saturated"}, 1), r({"decode_length_8"}, 0)]})
        self.assertEqual(more["per_bug"], {"decode_length_8": 7 / 8, "staging_clear_per_frame": 6 / 8,
                                           "drops_unreported_when_saturated": 4 / 8})
        self.assertEqual(more["false_per_pool"], 2.0)
        self.assertIn(CLEAN, more["left_out"])

    def test_alone_and_with_lumo_take_the_same_fixtures_and_name_the_ones_left_out(self):
        labels = {"records": {"a": {"fixture": CO, "labels": {"#1": ["decode_length_8"]}},
                              "b": {"fixture": CLEAN, "labels": {"#1": ["other-fp"]}}}}
        counted = [{"fixture": CO, "items": [item(1, tags=["staging_clear_per_frame"])]}]
        said = []
        got = sc.union_report(counted, {"real-defect"}, {"m44": labels}, said.append)["m44"]
        self.assertEqual(got["alone"]["left_out"], got["with"]["left_out"])
        self.assertIn(CLEAN, got["alone"]["left_out"])
        self.assertEqual((got["alone"]["false_per_pool"], got["with"]["false_per_pool"]), (0.0, 0.0))
        self.assertTrue(said[0].startswith("m44: over 1 fixture(s) with 1 stored read(s) and a counted Lumo read; left out: "))
        self.assertIn(CLEAN, said[0])

    def test_stored_labeled_reads_count_only_stored_blockers(self):
        labels = {"records": {"a": {"fixture": CO, "labels": {"#1": ["decode_length_8"], "#2": ["other-fp"],
                                                              "#h1": ["staging_clear_per_frame"]}},
                              "b": {"fixture": CO, "labels": {}}}}
        self.assertEqual(sc.pool_reads(labels, rd.load_manifest()),
                         {CO: [(frozenset({"decode_length_8"}), 1), (frozenset(), 0)]})


class HelpTest(unittest.TestCase):
    def test_help_says_what_each_action_does(self):
        out = subprocess.run([sys.executable, "-m", "tasks.lumo_dev_score", "--help"], capture_output=True, text=True,
                             cwd=REPO_ROOT, check=True).stdout
        for word in ("void:", "listing:", "score:", "union:"):
            self.assertIn(word, out)


if __name__ == "__main__":
    unittest.main()
