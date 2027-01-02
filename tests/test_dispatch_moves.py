"""The dispatcher job's life cycle table (tasks/dispatch_moves.py) against every state write in tasks/dispatch*.py, and its model check."""

import clean_env  # noqa: F401  # isort: skip
import ast
import sys
import unittest
from pathlib import Path
from typing import Dict, List, NamedTuple, Optional, Set, Tuple

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from tasks import (  # noqa: E402
    dispatch_batch_run,
    dispatch_drop,
    dispatch_end,
    dispatch_own,
    dispatch_retry,
    dispatch_run,
    dispatch_state,
    dispatch_stop,
)
from tasks import dispatch_moves as dm  # noqa: E402
from tests import dispatch_moves_model as model  # noqa: E402

TASKS = REPO_ROOT / "tasks"
COMPUTED = "<computed>"
MODULES_WITH_RECORDS_OF_THEIR_OWN = ("dispatch_canary", "dispatch_hand_read", "dispatch_hand_replay", "dispatch_list_check",
                                     "dispatch_plant_read", "dispatch_preread", "dispatch_push_read", "dispatch_safety_read")
PULL_STATES_AND_WIP_INPUT_NOT_JOB_WRITES = {("dispatch_end.others", "OPEN"), ("dispatch_hub._pull", COMPUTED), ("dispatch_hub.issue", COMPUTED),
                                            ("dispatch_strand.sweep", "lost")}


class Site(NamedTuple):
    module: str
    line: int
    writer: str
    state: str
    src: Tuple[str, ...] = ()


def _strings(node: ast.AST) -> Optional[Tuple[str, ...]]:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return (node.value,)
    if isinstance(node, (ast.Tuple, ast.List, ast.Set)) and all(
            isinstance(e, ast.Constant) and isinstance(e.value, str) for e in node.elts):
        return tuple(e.value for e in node.elts)
    return None


def _constants(tree: ast.Module) -> Dict[str, str]:
    """The module's top-level names bound to a string."""
    out = {}
    for node in tree.body:
        if isinstance(node, ast.Assign) and isinstance(node.value, ast.Constant) and isinstance(node.value.value, str):
            out.update({t.id: node.value.value for t in node.targets if isinstance(t, ast.Name)})
    return out


def _tuples(tree: ast.Module) -> Dict[str, Tuple[str, ...]]:
    """The module's top-level names bound to a tuple, list or set of strings."""
    out = {}
    for node in tree.body:
        found = _strings(node.value) if isinstance(node, ast.Assign) and not isinstance(node.value, ast.Constant) else None
        if found is not None:
            out.update({t.id: found for t in node.targets if isinstance(t, ast.Name)})
    return out


def _exits(body: List[ast.stmt]) -> bool:
    return len(body) == 1 and isinstance(body[0], (ast.Continue, ast.Return, ast.Raise))


class _Scan(ast.NodeVisitor):
    """The state writes of one module; a write under a readable guard on its own record's state (`if rec["state"] in (...)`
    or `== "x"` around it, or an earlier `if rec["state"] not in (...)` or `!= "x"` that leaves) carries the guard's states
    as its sources."""

    def __init__(self, module: str, consts: Dict[str, Dict[str, str]], tuples: Optional[Dict[str, Dict[str, tuple]]] = None):
        self.module, self.consts, self.tuples, self.stack = module, consts, tuples or {}, []
        self.sites: List[Site] = []
        self.starts: Set[str] = set()
        self.marks: Set[str] = set()
        self.guards: List[Tuple[str, Tuple[str, ...]]] = []

    def _listed(self, node: ast.AST) -> Optional[Tuple[str, ...]]:
        found = _strings(node)
        if found is None and isinstance(node, ast.Name):
            found = self.tuples.get(self.module, {}).get(node.id)
        if found is None and isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name):
            found = self.tuples.get(node.value.id, {}).get(node.attr)
        return found if found and set(found) <= set(dm.STATES) else None

    def guard(self, test: ast.AST) -> Optional[Tuple[bool, str, Tuple[str, ...]]]:
        """(whether the test holds inside, the record's name, the states) when it tests a record's state against states."""
        if not (isinstance(test, ast.Compare) and len(test.ops) == 1):
            return None
        left, op = test.left, test.ops[0]
        if not (isinstance(left, ast.Subscript) and isinstance(left.slice, ast.Constant) and left.slice.value == "state"
                and isinstance(left.value, ast.Name)):
            return None
        states = self._listed(test.comparators[0])
        if states is None or not isinstance(op, (ast.In, ast.Eq, ast.NotIn, ast.NotEq)):
            return None
        return isinstance(op, (ast.In, ast.Eq)), left.value.id, states

    def block(self, stmts: List[ast.stmt]) -> None:
        held = len(self.guards)
        for st in stmts:
            self.visit(st)
            found = self.guard(st.test) if isinstance(st, ast.If) else None
            if found and not found[0] and _exits(st.body):
                self.guards.append(found[1:])
        del self.guards[held:]

    def generic_visit(self, node):
        for _, value in ast.iter_fields(node):
            if isinstance(value, list) and value and all(isinstance(v, ast.stmt) for v in value):
                self.block(value)
            elif isinstance(value, list):
                for v in value:
                    if isinstance(v, ast.AST):
                        self.visit(v)
            elif isinstance(value, ast.AST):
                self.visit(value)

    def visit_If(self, node):
        found = self.guard(node.test)
        if found is None:
            return self.generic_visit(node)
        self.visit(node.test)
        for inside, stmts in ((found[0], node.body), (not found[0], node.orelse)):
            if inside:
                self.guards.append(found[1:])
            self.block(stmts)
            if inside:
                self.guards.pop()
        return None

    def sources(self, receiver: Optional[str]) -> Tuple[str, ...]:
        return next((states for name, states in reversed(self.guards) if name == receiver), ())

    def writer(self) -> str:
        return f"{self.module}.{'.'.join(self.stack) or '-'}"

    def values(self, node: ast.AST) -> Tuple[str, ...]:
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            return (node.value,)
        if isinstance(node, ast.IfExp):
            return (*self.values(node.body), *self.values(node.orelse))
        if isinstance(node, ast.Name) and node.id in self.consts.get(self.module, {}):
            return (self.consts[self.module][node.id],)
        if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name) and node.attr in self.consts.get(node.value.id, {}):
            return (self.consts[node.value.id][node.attr],)
        return (COMPUTED,)

    def add(self, node: ast.AST, value: ast.AST, receiver: Optional[ast.AST] = None) -> None:
        src = self.sources(receiver.id) if isinstance(receiver, ast.Name) else ()
        for state in self.values(value):
            self.sites.append(Site(self.module, node.lineno, self.writer(), state, src))

    def visit_FunctionDef(self, node):
        self.stack.append(node.name)
        outer, self.guards = self.guards, []
        self.generic_visit(node)
        self.stack.pop()
        self.guards = outer

    visit_AsyncFunctionDef = visit_FunctionDef

    def visit_Call(self, node):
        name = node.func.attr if isinstance(node.func, ast.Attribute) else getattr(node.func, "id", "")
        if name == "new_record":
            self.starts.add(self.writer())
        if name in ("mark", "fields") and isinstance(node.func, ast.Attribute) and getattr(node.func.value, "id", "") == "dispatch_cause":
            self.marks.add(self.writer())
        for kw in node.keywords:
            if kw.arg == "state":
                self.add(node, kw.value, node.func.value if name == "update" else None)
        self.generic_visit(node)

    def visit_Assign(self, node):
        for target in node.targets:
            if isinstance(target, ast.Subscript) and isinstance(target.slice, ast.Constant) and target.slice.value == "state":
                self.add(node, node.value, target.value)
        self.generic_visit(node)

    def visit_Dict(self, node):
        for key, value in zip(node.keys, node.values):
            if isinstance(key, ast.Constant) and key.value == "state":
                self.add(node, value)
        self.generic_visit(node)


def scan(sources: Optional[Dict[str, str]] = None) -> Tuple[List[Site], Set[str]]:
    """Every state write under tasks/dispatch*.py (or the given module sources) and every function that makes a new record."""
    if sources is None:
        sources = {p.stem: p.read_text(encoding="utf-8") for p in sorted(TASKS.glob("dispatch*.py"))}
    trees = {name: ast.parse(text) for name, text in sources.items()}
    consts = {name: _constants(tree) for name, tree in trees.items()}
    tuples = {name: _tuples(tree) for name, tree in trees.items()}
    sites, starts = [], set()
    for name, tree in trees.items():
        if name in MODULES_WITH_RECORDS_OF_THEIR_OWN:
            continue
        found = _Scan(name, consts, tuples)
        found.visit(tree)
        sites += [s for s in found.sites if (s.writer, s.state) not in PULL_STATES_AND_WIP_INPUT_NOT_JOB_WRITES]
        starts |= found.starts
    return sites, starts


def cause_marks(sources: Optional[Dict[str, str]] = None) -> Set[str]:
    """Every function under tasks/dispatch*.py (or the given module sources) that calls dispatch_cause.mark."""
    if sources is None:
        sources = {p.stem: p.read_text(encoding="utf-8") for p in sorted(TASKS.glob("dispatch*.py"))}
    found: Set[str] = set()
    for name, text in sources.items():
        tree = ast.parse(text)
        scan_ = _Scan(name, {}, {})
        scan_.visit(tree)
        found |= scan_.marks
    return found


def uncaused(marks: Set[str], starts: Set[str], moves=dm.MOVES) -> List[str]:
    """Each writer of a row marked `fix` that makes a new record and does not write the round's cause, and each writer that
    writes one with no row marked `fix`."""
    fixing = {m.writer for m in moves if m.fix}
    out = [f"{w} starts a fix round and writes no cause (dispatch_cause.mark)" for w in sorted((fixing & starts) - marks)]
    out += [f"{w} writes a cause and no row of it is marked fix" for w in sorted(marks - fixing)]
    out += [f"row {w} is marked fix and the writer makes no new record" for w in sorted(fixing - starts)]
    return out


def unheld(sites: List[Site], starts: Set[str], moves=dm.MOVES, computed=dm.COMPUTED) -> List[str]:
    """Each write the table does not hold, and each row no code writes, one line each."""
    rows = {(m.writer, m.dst) for m in moves}
    out = [f"{s.module}.py:{s.line} {s.writer} writes {s.state}, which the table does not hold"
           for s in sites if s.state != COMPUTED and (s.writer, s.state) not in rows]
    out += [f"{s.module}.py:{s.line} {s.writer} writes a computed state and is not in COMPUTED"
            for s in sites if s.state == COMPUTED and s.writer not in computed]
    out += [f"{w} makes a new record and has no new row" for w in sorted(starts)
            if not any(m.writer == w and m.new for m in moves)]
    literal = {(s.writer, s.state) for s in sites}
    for m in moves:
        backed = (m.writer, m.dst) in literal or m.dst in computed.get(m.writer, ()) or (
            m.new and m.dst == "running" and m.writer in starts)
        if not backed:
            out.append(f"row {m.writer} -> {m.dst}: no code writes it")
        if m.new and m.writer not in starts:
            out.append(f"row {m.writer} -> {m.dst} is new, and the writer makes no new record")
    for writer, states in computed.items():
        if not any(s.writer == writer and s.state == COMPUTED for s in sites):
            out.append(f"COMPUTED names {writer}, which computes no state")
        out += [f"COMPUTED {writer} -> {st} has no row" for st in states if (writer, st) not in rows]
    return sorted(set(out))


def unguarded(sites: List[Site], moves=dm.MOVES) -> List[str]:
    """Each source a write's readable guard lets through whose move (from, to) the table does not hold, one line each; a
    write with no readable guard is pinned on (writer, to) alone."""
    return sorted({f"{s.module}.py:{s.line} {s.writer} moves {src} -> {s.state}, which the table does not hold"
                   for s in sites if s.state != COMPUTED for src in s.src if not dm.allowed(src, s.state, s.writer, moves)})


class Table(unittest.TestCase):
    def test_the_states_are_the_records(self):
        self.assertEqual(dm.STATES, dispatch_state.STATES)
        self.assertEqual(set(dm.TERMINAL), set(dispatch_state.SETTLED))

    def test_every_retry_pass_row_has_a_fill_and_an_event_twin(self):
        retry_pass = {"dispatch_retry.block", "dispatch_retry._push_retries", "dispatch_retry.dispose", "dispatch_batch_run._settle"}
        for writer in retry_pass:
            self.assertEqual({m.by for m in dm.MOVES if m.writer == writer} - {dm.PERSON}, {dm.FILL, dm.EVENT}, writer)
        pushes = [m for m in dm.MOVES if m.writer in ("dispatch_retry._push_retries", "dispatch_batch_run._settle")]
        self.assertTrue(pushes and all(dm.PUSH in m.acts and dm.STOP_WRITES in m.checks for m in pushes))

    def test_a_lost_rounds_pass_end_unarms_before_it_pushes_and_starts_its_runner(self):
        """end_one's push goes through dispatch_strand._origin, which unarms the pull request first."""
        self.assertEqual({m.acts for m in dm.MOVES if m.writer == "dispatch_resume.end_one"}, {(dm.DISARM, dm.PUSH, dm.START)})

    def test_every_state_write_is_a_move_the_table_holds_and_every_row_is_written(self):
        sites, starts = scan()
        self.assertGreater(len(sites), 100)
        self.assertEqual(unheld(sites, starts), [])

    def test_the_guard_lists_the_code_keeps_agree_with_the_table(self):
        def src(writer, dst):
            return {s for m in dm.MOVES if m.writer == writer and m.dst == dst for s in m.src}
        self.assertEqual(src("dispatch_drop.drop", "dropped"), set(dispatch_drop.OPEN_PULL_DROPPABLE))
        self.assertEqual(src("dispatch_stop.stop", "stopped"), set(dispatch_stop.OURS))
        self.assertEqual(set(dm.RESUMABLE), set(dispatch_retry.RESUMABLE))
        self.assertEqual(src("dispatch_retry._round", "running") - {"question"}, set(dispatch_retry.RESUMABLE))
        self.assertEqual(set(dm.RETRY_ENDS), set(dispatch_batch_run.RETRY_ENDS))
        self.assertEqual(set(dm.OWN_ENDED), set(dispatch_own.ENDED))
        self.assertEqual(set(dm.PR_OPEN), set(dispatch_run.KEEPS))
        self.assertLessEqual(set(dispatch_end.LIFTED), {m.dst for m in dm.MOVES if m.by == dm.EVENT})
        self.assertEqual(src("dispatch_state.reap_lost", "lost"), {"running"})

    def test_a_write_the_table_lacks_or_a_row_no_code_writes_is_named(self):
        planted = {"dispatch_x": 'def f(rec):\n    rec.update(state="armed")\n    rec["state"] = WHO\n'
                                 'WHO = "merged"\n'
                                 'def g(rec):\n    return {"state": rec["s"].lower()}\n'
                                 'def h():\n    return dispatch_state.new_record("i", "task", "", "", "", False, None)\n'}
        sites, starts = scan(planted)
        self.assertEqual({(s.writer, s.state) for s in sites},
                         {("dispatch_x.f", "armed"), ("dispatch_x.f", "merged"), ("dispatch_x.g", COMPUTED)})
        self.assertEqual(starts, {"dispatch_x.h"})
        got = unheld(sites, starts, moves=(dm.Move((dm.NONE,), "held", dm.PERSON, "dispatch_x.gone", "no code"),),
                     computed={})
        self.assertEqual(got, sorted([
            "dispatch_x.py:2 dispatch_x.f writes armed, which the table does not hold",
            "dispatch_x.py:3 dispatch_x.f writes merged, which the table does not hold",
            "dispatch_x.py:6 dispatch_x.g writes a computed state and is not in COMPUTED",
            "dispatch_x.h makes a new record and has no new row",
            "row dispatch_x.gone -> held: no code writes it"]))
        held = (dm.Move(("draft",), "armed", dm.EVENT, "dispatch_x.f", ""), dm.Move(("draft",), "merged", dm.EVENT, "dispatch_x.f", ""),
                dm.Move((dm.NONE,), "running", dm.FILL, "dispatch_x.h", "", new=True))
        self.assertEqual(unheld(sites, starts, moves=held, computed={"dispatch_x.g": ("merged",)}),
                         ["COMPUTED dispatch_x.g -> merged has no row"])

    def test_each_source_a_readable_guard_lets_through_is_a_move_the_table_holds(self):
        sites, _ = scan()
        guarded = {(s.writer, s.src, s.state) for s in sites if s.src}
        self.assertLessEqual({("dispatch_merge.merge", ("armed", "merge-ready"), "ready"),
                              ("dispatch_end.disarm_held", ("armed", "merge-ready"), "ready"),
                              ("dispatch_state.reap_lost", ("running",), "lost"),
                              ("dispatch_batch_rebuild.detect", ("batched",), "dropped")}, guarded)
        self.assertEqual(unguarded(sites), [])

    def test_a_guarded_write_from_a_source_the_table_lacks_is_named(self):
        planted = {"dispatch_x": 'KEEP = ("armed", "held")\n'
                                 'def f(rec):\n    if rec["state"] in ("armed", "merge-ready"):\n        rec["state"] = "ready"\n'
                                 'def g(recs):\n    for rec in recs:\n        if rec["state"] not in KEEP:\n            continue\n'
                                 '        rec.update(state="ready")\n'
                                 'def h(rec, other):\n    if other["state"] == "draft":\n        rec.update(state="ready")\n'}
        sites, _ = scan(planted)
        self.assertEqual({(s.writer, s.src) for s in sites},
                         {("dispatch_x.f", ("armed", "merge-ready")), ("dispatch_x.g", ("armed", "held")), ("dispatch_x.h", ())})
        rows = (dm.Move(("armed",), "ready", dm.EVENT, "dispatch_x.f", ""), dm.Move(("armed", "held"), "ready", dm.EVENT, "dispatch_x.g", ""))
        self.assertEqual(unguarded(sites, rows),
                         ["dispatch_x.py:4 dispatch_x.f moves merge-ready -> ready, which the table does not hold"])

    def test_every_road_that_starts_a_fix_round_writes_its_cause(self):
        _, starts = scan()
        self.assertEqual({m.writer for m in dm.MOVES if m.fix},
                         {"dispatch_run._fix_locked", "dispatch_retry.start", "dispatch_retry._continue", "dispatch_resume.resume_one",
                          "dispatch_reprepare._again"})
        self.assertEqual(uncaused(cause_marks(), starts), [])

    def test_a_fix_road_with_no_cause_a_cause_with_no_row_and_a_row_with_no_writer_are_named(self):
        planted = {"dispatch_x": 'def f(rec):\n    return dispatch_state.new_record("i", "fix", "", "", "", False, None)\n'
                                 'def g(new):\n    dispatch_cause.mark(new, "resend")\n'
                                 'def h(rec):\n    new = dispatch_state.new_record("i", "fix", "", "", "", False, None)\n'
                                 '    dispatch_cause.mark(new, "note")\n'}
        marks, (_, starts) = cause_marks(planted), scan(planted)
        self.assertEqual((marks, starts), ({"dispatch_x.g", "dispatch_x.h"}, {"dispatch_x.f", "dispatch_x.h"}))
        rows = tuple(dm.Move((dm.NONE,), "running", dm.FILL, w, "", new=True, fix=True) for w in ("dispatch_x.f", "dispatch_x.h", "dispatch_x.gone"))
        self.assertEqual(uncaused(marks, starts, rows),
                         ["dispatch_x.f starts a fix round and writes no cause (dispatch_cause.mark)",
                          "dispatch_x.g writes a cause and no row of it is marked fix",
                          "row dispatch_x.gone is marked fix and the writer makes no new record"])

    def test_a_real_write_taken_out_of_the_table_is_named(self):
        sites, starts = scan()
        less = tuple(m for m in dm.MOVES if (m.writer, m.dst) != ("dispatch_drop.drop", "dropped"))
        self.assertTrue(any("dispatch_drop.drop writes dropped, which the table does not hold" in line
                            for line in unheld(sites, starts, moves=less)))


class Model(unittest.TestCase):
    def test_the_walk_finds_only_the_pinned_follow_ups(self):
        self.assertEqual(model.findings(), sorted(dm.FOLLOW_UPS))

    def test_every_live_state_reaches_a_settled_end_and_a_new_item_reaches_every_state(self):
        found = model.findings()
        self.assertFalse([f for f in found if f.startswith(("unreached", "no settled end", "unknown state"))])

    def _planted(self, moves):
        return set(model.findings(moves)) - set(dm.FOLLOW_UPS)

    def test_a_start_without_the_stop_writes_switch_is_found(self):
        row = next(m for m in dm.MOVES if m.writer == "dispatch._new")
        moves = tuple(m._replace(checks=tuple(c for c in m.checks if c != dm.STOP_WRITES)) if m is row else m for m in dm.MOVES)
        self.assertEqual(self._planted(moves), {"start skips stop_writes: dispatch._new by fill (none -> running)"})

    def test_an_arm_without_the_arm_hold_is_found(self):
        moves = tuple(m._replace(checks=(dm.STOP_WRITES,)) if (m.writer, m.dst) == ("dispatch_end.settle", "armed") else m
                      for m in dm.MOVES)
        self.assertIn("arm skips arm_hold: dispatch_end.settle by event", " ".join(self._planted(moves)))

    def test_a_fill_pass_start_without_the_fill_hold_is_found(self):
        moves = tuple(m._replace(checks=tuple(c for c in m.checks if c != dm.FILL_HOLD))
                      if (m.writer, m.by) == ("dispatch_reprepare._again", dm.FILL) else m for m in dm.MOVES)
        self.assertEqual(self._planted(moves), {"start skips fill_hold: dispatch_reprepare._again by fill (blocked -> running)"})

    def test_a_state_left_with_only_a_persons_move_is_found(self):
        moves = tuple(m for m in dm.MOVES if not ("question" in m.src and m.by != dm.PERSON))
        self.assertEqual(self._planted(moves), {"no pass picks up question: only a person moves it (dispatch_drop.drop, "
                                                "dispatch_retry._round)",
                                                "no pass picks up waiting: only a person moves it (dispatch_drop.drop, "
                                                "dispatch_retry._round)"})

    def test_a_dead_end_an_unreached_state_and_no_settled_end_are_found(self):
        moves = tuple(m for m in dm.MOVES if "batched" not in m.src and m.dst != "question")
        found = self._planted(moves)
        self.assertIn("unreached: no move from a new item reaches question", found)
        self.assertIn("dead end: no move leaves batched", found)
        cut = (dm.Move((dm.NONE,), "running", dm.FILL, "x", ""), dm.Move(("running",), "held", dm.RUNNER, "x", ""),
               dm.Move(("held",), "running", dm.EVENT, "x", ""))
        found = model.findings(cut, ("running", "held", "merged"), ("merged",))
        self.assertEqual(found, ["no settled end: nothing from held reaches merged", "no settled end: nothing from running reaches merged",
                                 "unreached: no move from a new item reaches merged"])


if __name__ == "__main__":
    unittest.main()
