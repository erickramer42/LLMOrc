"""Tests of the shadow checks beside the hosted check (ADR-0097): routes off and on, a review unchanged by any shadow verdict or error, the Lumo board read, the local model's guard, input limit and retries, and the scoring; no model."""

import clean_env  # noqa: F401  # isort: skip
import contextlib
import json
import os
import re
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import requests

TESTS = Path(__file__).resolve().parent
for p in (TESTS.parent, TESTS):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from agent_tools import host_place, hosts  # noqa: E402
from eval_harness import shadow_score  # noqa: E402
from llmorch import agent_client, config, gpu_guard, hosted_check  # noqa: E402
from tasks import kinds, pr_hosted, pr_review, pr_shadow, pr_verify, pr_watch  # noqa: E402
from tasks.pr_review import REQUEST_CHANGES  # noqa: E402
from test_hosted_check import TIMEOUT, Runner, cli  # noqa: E402
from test_pr_review import NEW_LINE, PullTestCase, blocker  # noqa: E402
from test_pr_verify import verdict  # noqa: E402

BOTH = ("lumo", "local")
SHA = re.compile(r"\b[0-9a-f]{12}\b|task_\w+")


@contextlib.contextmanager
def quiet():
    yield None


def busy():
    raise gpu_guard.NotQuiet("running: build.exe")


class WatchTests(PullTestCase):

    def watch(self, hosted, local=(), routes=BOTH, guarded=quiet):
        self.local = Runner(*local)
        with mock.patch.object(config, "HOSTED_CHECK", True), \
                mock.patch.object(config, "SHADOW_CHECKERS", routes), \
                mock.patch.object(hosted_check, "run_cli", side_effect=Runner(*hosted)), \
                mock.patch.object(pr_shadow, "local_runner", return_value=self.local), \
                mock.patch.object(pr_shadow, "_guarded", guarded):
            return pr_watch.watch_once(self.board, "demo", self.gh)[0]

    def record(self, task_id=None):
        if task_id:
            return super().record(task_id)
        path = pr_review.record_path(self.board, "owner/demo", 5, self.head)
        return json.loads(path.read_text(encoding="utf-8"))

    def blocked_read(self):
        rec = pr_review.submit(self.board, "demo", 5, self.gh)
        self.answer(rec["task_id"], [blocker()])
        return rec["task_id"]

    def posted_with(self, routes, local):
        self.setUp()
        self.blocked_read()
        line = self.watch([cli("supported", quote=NEW_LINE)], local, routes)
        return (SHA.sub("SHA", line), SHA.sub("SHA", self.fake.posted[-1]["body"]),
                self.record())

    def test_no_shadow_verdict_changes_the_review_or_the_hosted_rows(self):
        base_line, base_body, base = self.posted_with((), ())
        for name, local in (("refuted", [cli("refuted", quote=NEW_LINE, cost=0.0)]),
                            ("unclear", [cli("unclear", cost=0.0)]),
                            ("failed", [TIMEOUT, TIMEOUT])):
            with self.subTest(name):
                line, body, record = self.posted_with(BOTH, local)
                self.assertEqual((line, body), (base_line, base_body))
                self.assertEqual(record["review"]["event"], REQUEST_CHANGES)
                self.assertEqual(record["hosted"], base["hosted"])
                rows = {i["route"]: i for i in record["shadow"]["items"]}
                self.assertEqual((rows["local"]["verdict"], rows["lumo"]["verdict"]),
                                 (name, "pending"))
                self.assertNotIn("shadow", body.lower())

    def test_with_no_route_named_nothing_is_posted_called_or_recorded(self):
        before = len(list(self.board.dir.glob("task_*.json")))
        self.blocked_read()
        self.watch([cli("supported", quote=NEW_LINE)], routes=())
        self.assertEqual(self.local.calls, [])
        self.assertNotIn("shadow", self.record())
        self.assertEqual(len(list(self.board.dir.glob("task_*.json"))), before + 1)

    def test_the_lumo_check_is_a_second_read_held_for_stdio_outside_pull_request_rules(self):
        read = self.blocked_read()
        self.watch([cli("supported", quote=NEW_LINE)], routes=("lumo",))
        row = self.record()["shadow"]["items"][0]
        task = self.record(row["task_id"])
        self.assertEqual((task["kind"], task["workers"], task["caller"], task["commit"]),
                         (kinds.SECOND_READ, ["stdio*"], "pr-5-shadow",
                          self.record(read)["commit"]))
        self.assertEqual(task["payload"]["findings"][0]["quote"], NEW_LINE)
        self.assertEqual(self.local.calls, [])

    def test_a_pending_lumo_row_takes_its_task_s_answer_and_timing(self):
        self.blocked_read()
        self.watch([cli("supported", quote=NEW_LINE)], routes=("lumo",))
        record = self.record()
        row = record["shadow"]["items"][0]
        self.board.claim(row["task_id"], "stdio-lumo")
        self.board.submit_result(row["task_id"], "stdio-lumo", verdict("refuted")["items"])
        lumo = pr_shadow.Lumo(post=None, answer=lambda t: {
            **pr_verify.answer(self.board, {"task_id": t}), "created_utc": "2026-12-14T10:00:00Z",
            "claimed_utc": "2026-12-14T10:05:00Z", "finished_utc": "2026-12-14T10:06:30Z"})
        pr_shadow.lumo_step(record["shadow"], [blocker()], lumo, lambda: None)
        row = record["shadow"]["items"][0]
        self.assertEqual((row["verdict"], row["quote"], row["secs"], row["wait_secs"]),
                         ("refuted", NEW_LINE, 90.0, 300.0))

    def test_the_review_posts_before_the_local_check_is_asked(self):
        seen = []

        class Watching(Runner):
            def __call__(inner, system, user):
                seen.append(len(self.fake.posted))
                return super().__call__(system, user)

        self.blocked_read()
        with mock.patch.object(config, "HOSTED_CHECK", True),                 mock.patch.object(config, "SHADOW_CHECKERS", ("local",)),                 mock.patch.object(hosted_check, "run_cli",
                                  side_effect=Runner(cli("supported", quote=NEW_LINE))),                 mock.patch.object(pr_shadow, "local_runner",
                                  return_value=Watching(cli("refuted", quote=NEW_LINE, cost=0.0))),                 mock.patch.object(pr_shadow, "_guarded", quiet):
            line = pr_watch.watch_once(self.board, "demo", self.gh)[0]
        self.assertEqual(line, f"#5 posted: {REQUEST_CHANGES} at {self.head[:12]}")
        self.assertEqual(seen, [1])
        self.assertEqual(self.record()["shadow"]["items"][0]["verdict"], "refuted")

    def test_a_shadow_save_keeps_what_another_pass_wrote_meanwhile(self):
        path = pr_review.record_path(self.board, "owner/demo", 5, self.head)

        class Writer(Runner):
            def __call__(inner, system, user):
                fresh = json.loads(path.read_text(encoding="utf-8"))
                pr_review._save(path, {**fresh, "reread": {"task_id": "written meanwhile"}})
                return super().__call__(system, user)

        self.blocked_read()
        self.local_runner = Writer(cli("unclear", cost=0.0))
        with mock.patch.object(config, "HOSTED_CHECK", True),                 mock.patch.object(config, "SHADOW_CHECKERS", ("local",)),                 mock.patch.object(hosted_check, "run_cli",
                                  side_effect=Runner(cli("supported", quote=NEW_LINE))),                 mock.patch.object(pr_shadow, "local_runner", return_value=self.local_runner),                 mock.patch.object(pr_shadow, "_guarded", quiet):
            pr_watch.watch_once(self.board, "demo", self.gh)
        record = self.record()
        self.assertEqual(record["reread"], {"task_id": "written meanwhile"})
        self.assertEqual(record["shadow"]["items"][0]["verdict"], "unclear")

    def test_a_shadow_error_is_kept_in_the_record_and_the_review_still_posts(self):
        def broken():
            raise ValueError("cannot read profile.json")
        self.blocked_read()
        line = self.watch([cli("supported", quote=NEW_LINE)], routes=("local",), guarded=broken)
        self.assertEqual(line, f"#5 posted: {REQUEST_CHANGES} at {self.head[:12]}")
        self.assertIn("cannot read profile.json", self.record()["shadow"]["error"])


def source(b):
    if b["claim"] == "unreadable":
        raise OSError("gone")
    return "+" + NEW_LINE, b.get("pack", "")


def hosted_item(**kw):
    b = blocker(**kw)
    return {**b, "blocker": pr_hosted.text_of(b)}


def local(record, replies, guarded=quiet, budget=1000.0):
    runner = Runner(*replies)
    pr_shadow.local_step(record.setdefault("shadow", {"items": []}), [hosted_item()], source,
                         lambda: None, runner, guarded, budget_s=budget)
    return runner, record["shadow"]["items"]


class LocalTests(unittest.TestCase):

    def test_a_busy_gpu_skips_without_a_try_and_a_later_step_checks(self):
        record = {}
        runner, rows = local(record, [], busy)
        self.assertEqual((runner.calls, rows[0]["verdict"], rows[0]["attempts"]),
                         ([], "skipped", 0))
        self.assertIn("GPU not quiet: running: build.exe", rows[0]["error"])
        runner, rows = local(record, [cli("refuted", quote=NEW_LINE, cost=0.0)])
        self.assertEqual((len(rows), rows[0]["verdict"], rows[0]["attempts"]), (1, "refuted", 1))

    def test_rows_are_retried_like_hosted_rows_and_final_rows_never(self):
        for name, steps, want, attempts in (
                ("failed every try", [[TIMEOUT, TIMEOUT]] * 4, "failed", 3),
                ("failed then supported", [[TIMEOUT, TIMEOUT], [cli("supported", quote=NEW_LINE)], []],
                 "supported", 2),
                ("refuted is final", [[cli("refuted", quote=NEW_LINE)], []], "refuted", 1)):
            with self.subTest(name):
                record = {}
                for replies in steps:
                    local(record, replies)
                row = record["shadow"]["items"][0]
                self.assertEqual((row["verdict"], row["attempts"], row["model"]),
                                 (want, attempts, config.SHADOW_LOCAL_MODEL))

    def test_the_pack_is_cut_to_the_input_limit_and_an_oversized_diff_is_skipped(self):
        text = pr_hosted.text_of(blocker())
        fixed = len(hosted_check.system_prompt("+" + NEW_LINE, "")) + len(hosted_check.finding_msg(text))
        room = pr_shadow.INPUT_LIMIT_CHARS - pr_shadow.SEND_BACK_CHARS - fixed
        self.assertEqual(len(pr_shadow.fit("+" + NEW_LINE, "x" * (room + 500), text)), room)
        self.assertEqual(pr_shadow.fit("+" + NEW_LINE, "short", text), "short")
        self.assertIsNone(pr_shadow.fit("+" + "y" * pr_shadow.INPUT_LIMIT_CHARS, "", text))
        with mock.patch.object(pr_shadow, "fit", return_value=None):
            runner, rows = local({}, [])
        self.assertEqual((runner.calls, rows[0]["verdict"], rows[0]["error"]),
                         ([], "skipped", pr_shadow.TOO_LARGE))

    def test_a_local_model_that_never_answers_costs_the_step_no_more_than_its_budget(self):
        asked, never = [], threading.Event()

        def hang(spec, payload, timeout):
            asked.append(timeout)
            never.wait(min(timeout, 0.2))
            raise requests.exceptions.Timeout()
        record, started = {"shadow": {"items": []}}, time.monotonic()
        with mock.patch.object(agent_client, "_post", side_effect=hang):
            pr_shadow.local_step(record["shadow"], [hosted_item()], source, lambda: None,
                                 guarded=quiet, budget_s=2.0)
        row, = record["shadow"]["items"]
        self.assertLessEqual(max(asked), 2.0)
        self.assertLess(time.monotonic() - started, 10.0)
        self.assertEqual(row["verdict"], hosted_check.FAILED)
        self.assertIn("call timeout after", row["error"])

    def test_a_registry_host_s_server_takes_the_check_holding_its_place_until_the_step_ends(self):
        url = "http://gpu2:11434/api/chat"
        gpu = {"os": "linux", "roles": ["review_read"], "model_url_env": "GPU2_URL"}
        ssh = hosts.parse_host("gpu2", {**gpu, "transport": "ssh", "address_env": "GPU2_HOST"})
        desk = hosts.parse_host("desk", {**gpu, "transport": "local", "os": "windows"})

        def broken():
            raise ValueError("cannot read profile.json")
        cases = [("an ssh host's server, outside this machine's guard", ssh, None, url, [], "host: review on gpu2 (bare: x)"),
                 ("a server on this machine, inside it", desk, None, url, ["guard"], "host: review on desk (bare: x)"),
                 ("none: this machine's server, inside it", None, None, None, ["guard"], "host: review on desk (bare: x)"),
                 ("a step that breaks still drops the place", desk, broken, None, [], None)]
        for label, host, guard, sent, guarded, line in cases:
            with self.subTest(label):
                dropped, checks, calls, entered = [], [], [], []

                @contextlib.contextmanager
                def watched(entered=entered):
                    entered.append("guard")
                    yield

                place = SimpleNamespace(drop=lambda dropped=dropped: dropped.append(1)) if host else None
                found = host_place.Reached(host, url if host else "", ("bare: x",), place, "desk")
                entry = {"items": []}
                with mock.patch.object(agent_client, "call_agent", side_effect=lambda *a, calls=calls, **kw:
                                       calls.append(kw["url"]) or {"failure_reason": "quiet"}), \
                        mock.patch.object(pr_shadow, "_guarded", guard or watched):
                    try:
                        pr_shadow.local_step(entry, [hosted_item()], source, lambda: None, budget_s=1000.0,
                                             server=lambda refused, checks=checks, found=found:
                                             checks.append(refused) or found)
                    except ValueError:
                        self.assertIsNone(line)
                self.assertEqual((dropped, len(checks), entered), ([1] if host else [], 1, guarded))
                if line:
                    self.assertEqual((calls[:1], entry["items"][0]["host"]), ([sent], line))
                    self.assertEqual(checks[0]("http://127.0.0.1:11434/api/chat"), "")

    def test_the_profile_s_lanes_json_names_the_review_host_and_the_place_names_the_project_and_head(self):
        with tempfile.TemporaryDirectory() as tmp:
            proj = SimpleNamespace(name="demo", profile=Path(tmp), root=Path(tmp) / "tree")
            self.assertIsNone(pr_verify.review_server(proj, {"head": "abcdef1234"}))
            (Path(tmp) / "lanes.json").write_text("{}", encoding="utf-8")
            with mock.patch.object(host_place, "model_server", return_value="reached") as asked:
                self.assertEqual(pr_verify.review_server(proj, {"head": "abcdef1234"})(str), "reached")
            step, lanes, _, refused, label, top = asked.call_args.args
            self.assertEqual((step, lanes, refused, label, top),
                             ("review", Path(tmp) / "lanes.json", str, "demo review abcdef1", str(Path(tmp) / "tree")))

    def test_no_blocker_starts_past_the_step_budget(self):
        runner, rows = local({}, [], budget=0.0)
        self.assertEqual((runner.calls, rows), ([], []))

    def test_the_local_check_waits_for_the_review_and_reads_each_hosted_row_s_blocker(self):
        item = hosted_item(finding=1, claim="the claim the hosted check saw")
        for review, calls in ((None, 0), ({"event": REQUEST_CHANGES}, 1)):
            with self.subTest(review=review):
                record = {"hosted": {"items": [item]}, "review": review}
                runner = Runner(cli("unclear", cost=0.0))
                pr_shadow.after_post(record, source, lambda: None, routes=("local",),
                                     runner=runner, guarded=quiet)
                self.assertEqual(len(runner.calls), calls)
        self.assertIn(item["blocker"], runner.calls[0][1])
        self.assertEqual([i["finding"] for i in record["shadow"]["items"]], [1])

    def test_before_the_post_only_lumo_is_posted_and_only_for_hosted_rows(self):
        posted = []
        lumo = pr_shadow.Lumo(post=lambda b: posted.append(b["finding"]) or "task_x",
                              answer=lambda t: {"verdict": "pending"})
        record = {"hosted": {"items": [hosted_item(finding=1)]}}
        pr_shadow.step(record, [blocker(finding=0), blocker(finding=1)], lambda: None, lumo,
                       routes=BOTH)
        self.assertEqual(posted, [1])
        self.assertEqual([(i["route"], i["verdict"]) for i in record["shadow"]["items"]],
                         [("lumo", "pending")])

    def test_the_local_runner_gives_the_cli_shape_at_no_cost(self):
        for name, out, want in (
                ("an answer", {"verdict": "refuted", "quote": "q", "reason": "r"},
                 {"is_error": False, "subtype": "success", "total_cost_usd": 0.0,
                  "result": json.dumps({"verdict": "refuted", "quote": "q", "reason": "r"})}),
                ("a failure", agent_client.failure_result("timeout after 600s"),
                 {"is_error": True, "subtype": "error", "total_cost_usd": 0.0,
                  "result": "timeout after 600s"})):
            with self.subTest(name), mock.patch.object(agent_client, "call_agent",
                                                       return_value=out) as call:
                self.assertEqual(pr_shadow.local_runner("m")("sys", "user"), want)
                self.assertEqual(call.call_args.args[:3], ("m", "sys", "user"))
        shape = mock.patch.object(agent_client, "call_agent", return_value={}).start()
        self.addCleanup(mock.patch.stopall)
        pr_shadow.local_runner("m")("s", "u")
        check = shape.call_args.args[4]
        self.assertEqual(check({"verdict": "unclear"})[1], None)
        self.assertIsNotNone(check({"verdict": "maybe"})[1])


class ConfigTests(unittest.TestCase):

    def test_a_pass_spends_60_seconds_on_shadows_unless_set(self):
        env = {k: v for k, v in os.environ.items() if k != "LLMORCH_SHADOW_STEP_BUDGET_S"}
        done = subprocess.run([sys.executable, "-c", "from llmorch import config; print(config.SHADOW_STEP_BUDGET_S)"],
                              cwd=TESTS.parent, env=env, capture_output=True, text=True, check=True)
        self.assertEqual(done.stdout.strip(), "60.0")

    def test_a_pass_starts_no_head_s_shadows_once_the_budget_is_spent(self):
        calls, ticks = [], iter([0.0, 0.0, 61.0])
        heads = [{"number": n, "head": f"{n:040d}"} for n in (1, 2)]
        with tempfile.TemporaryDirectory() as tmp,                 mock.patch.object(config, "SHADOW_CHECKERS", ("local",)),                 mock.patch.object(config, "SHADOW_STEP_BUDGET_S", 60.0),                 mock.patch.object(pr_verify, "shadows_after",
                                  side_effect=lambda *a: calls.append(a[-1])):
            board = mock.Mock(dir=Path(tmp) / "tasks")
            proj = mock.Mock(github="owner/demo")
            for pull in heads:
                path = pr_review.record_path(board, "owner/demo", pull["number"], pull["head"])
                pr_review._save(path, {"review": {"event": REQUEST_CHANGES},
                                       "hosted": {"items": [{"finding": 0}]}})
            pr_watch.shadows(board, proj, heads, clock=lambda: next(ticks))
        self.assertEqual(calls, [60.0])

    def test_a_pass_names_each_shadow_timeout_and_error_it_made_and_no_older_one(self):
        stuck = {"finding": 0, "route": "local", "verdict": "failed", "attempts": 1,
                 "error": "cli: call timeout after 60s; last attempt: timeout after 60s"}
        heads = [{"number": n, "head": f"{n:040d}"} for n in (1, 2)]

        def after(board, proj, record, save, left):
            record["shadow"] = {"items": [stuck], "error": "OSError: gone"}
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.object(config, "SHADOW_CHECKERS", ("local",)), \
                mock.patch.object(pr_verify, "shadows_after", side_effect=after):
            board = mock.Mock(dir=Path(tmp) / "tasks")
            proj = mock.Mock(github="owner/demo")
            for pull, shadow in zip(heads, ({"items": [stuck], "error": "OSError: gone"}, None)):
                path = pr_review.record_path(board, "owner/demo", pull["number"], pull["head"])
                pr_review._save(path, {"review": {"event": REQUEST_CHANGES}, "shadow": shadow,
                                       "hosted": {"items": [{"finding": 0}]}})
            lines = pr_watch.shadows(board, proj, heads)
        self.assertEqual(lines, ["#2 shadow: error: OSError: gone",
                                 f"#2 shadow: finding 0 local check: {stuck['error']}"])

    def test_the_routes_setting_takes_known_routes_once_and_refuses_others(self):
        for raw, want in (("", ()), ("lumo", ("lumo",)), (" local , lumo,local", ("local", "lumo"))):
            with self.subTest(raw), mock.patch.dict(os.environ, {"X": raw}):
                self.assertEqual(config._env_routes("X", config.SHADOW_ROUTES), want)
        with mock.patch.dict(os.environ, {"X": "lumo,opus"}), \
                self.assertRaisesRegex(ValueError, "no route opus"):
            config._env_routes("X", config.SHADOW_ROUTES)


def rec(pr, head, hosted, shadow=()):
    return {"pr": pr, "head": head, "hosted": {"items": list(hosted)},
            "shadow": {"items": list(shadow)}}


def row(finding, verdict, route=None, cost=0.0, secs=None):
    out = {"finding": finding, "verdict": verdict, "cost_usd": cost}
    if route:
        out["route"] = route
    if secs is not None:
        out["secs"] = secs
    return out


class ScoreTests(unittest.TestCase):

    def joined(self):
        h = "a" * 40
        return shadow_score.join([rec(7, h, [row(0, "supported", cost=0.04, secs=30),
                                             row(1, "refuted", cost=0.06, secs=50),
                                             row(2, "unclear", cost=0.02), row(3, "supported")],
                                      [row(0, "refuted", "local"), row(1, "refuted", "local"),
                                       row(2, "failed", "local"), row(3, "failed", "local"),
                                       row(0, "supported", "lumo"),
                                       row(1, "pending", "lumo")])])

    def test_each_route_is_scored_on_the_blockers_it_has_a_verdict_for(self):
        labels = {"pr7_aaaaaaaaaaaa#0": "valid", "pr7_aaaaaaaaaaaa#1": "false",
                  "pr7_aaaaaaaaaaaa#2": "false", "pr7_aaaaaaaaaaaa#3": "valid",
                  "pr7_aaaaaaaaaaaa#9": "valid"}
        out = shadow_score.score(labels, self.joined())
        hosted, local, lumo = (out["routes"][r] for r in ("hosted", "local", "lumo"))
        self.assertEqual(out["unmatched"], ["pr7_aaaaaaaaaaaa#9"])
        self.assertEqual((hosted["n"], hosted["accuracy"], hosted["false_refutes"],
                          hosted["unclear_rate"], hosted["cost_usd"], hosted["mean_secs"]),
                         (4, 1.0, 0, 0.25, 0.12, 40.0))
        self.assertEqual((local["n"], local["accuracy"], local["answered_accuracy"],
                          local["false_refutes"], local["valid_demoted"], local["false_kept"],
                          local["no_verdict"]), (4, 0.5, 0.5, 1, 1, 1, 2))
        self.assertEqual((lumo["n"], lumo["pending"], lumo["accuracy"]), (1, 1, 1.0))
        self.assertEqual(out["paired"]["n"], 1)
        paired = shadow_score.score(labels, self.joined(), routes=("hosted", "local"))["paired"]
        self.assertEqual((paired["n"], paired["routes"]["local"]["accuracy"]), (4, 0.5))

    def test_a_label_other_than_valid_or_false_is_refused(self):
        with self.assertRaisesRegex(ValueError, "valid or false"):
            shadow_score.score({"pr7_aaaaaaaaaaaa#0": "real-defect"}, self.joined())

    def test_the_command_reads_the_records_folder_and_prints_the_scores(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            (folder / "r.json").write_text(json.dumps(rec(7, "a" * 40, [row(0, "refuted")])),
                                           encoding="utf-8")
            (folder / "none.json").write_text(json.dumps({"pr": 8, "head": "b" * 40}),
                                              encoding="utf-8")
            labels = folder / "labels.txt"
            labels.write_text(json.dumps({"labels": {"pr7_aaaaaaaaaaaa#0": "valid"}}),
                              encoding="utf-8")
            with mock.patch("builtins.print") as out:
                code = shadow_score.main(["--labels", str(labels), "--records", str(folder)])
        self.assertEqual(code, 0)
        printed = json.loads(out.call_args.args[0])
        self.assertEqual((printed["routes"]["hosted"]["false_refutes"],
                          printed["routes"]["lumo"]["n"]), (1, 0))


if __name__ == "__main__":
    unittest.main()
