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
MODULES_WITH_RECORDS_OF_THEIR_OWN = ("dispatch_canary", "dispatch_preread", "dispatch_safety_read")
PULL_STATES_AND_WIP_INPUT_NOT_JOB_WRITES ={("dispatch_end.others", "OPEN"), ("dispatch_hub._pull", COMPUTED), ("dispatch_strand.sweep", "lost")}


class Site(NamedTuple):
    module: str
    line: int
    writer: str
    state: str


def _constants(tree: ast.Module) -> Dict[str, str]:
    """The module's top-level names bound to a string."""
    out = {}
    for node in tree.body:
        if isinstance(node, ast.Assign) and isinstance(node.value, ast.Constant) and isinstance(node.value.value, str):
            out.update({t.id: node.value.value for t in node.targets if isinstance(t, ast.Name)})
    return out


class _Scan(ast.NodeVisitor):
    def __init__(self, module: str, consts: Dict[str, Dict[str, str]]):
        self.module, self.consts, self.stack = module, consts, []
        self.sites: List[Site] = []
        self.starts: Set[str] = set()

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

    def add(self, node: ast.AST, value: ast.AST) -> None:
        for state in self.values(value):
            self.sites.append(Site(self.module, node.lineno, self.writer(), state))

    def visit_FunctionDef(self, node):
        self.stack.append(node.name)
        self.generic_visit(node)
        self.stack.pop()

    visit_AsyncFunctionDef = visit_FunctionDef

    def visit_Call(self, node):
        name = node.func.attr if isinstance(node.func, ast.Attribute) else getattr(node.func, "id", "")
        if name == "new_record":
            self.starts.add(self.writer())
        for kw in node.keywords:
            if kw.arg == "state":
                self.add(node, kw.value)
        self.generic_visit(node)

    def visit_Assign(self, node):
        for target in node.targets:
            if isinstance(target, ast.Subscript) and isinstance(target.slice, ast.Constant) and target.slice.value == "state":
                self.add(node, node.value)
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
    sites, starts = [], set()
    for name, tree in trees.items():
        if name in MODULES_WITH_RECORDS_OF_THEIR_OWN:
            continue
        found = _Scan(name, consts)
        found.visit(tree)
        sites += [s for s in found.sites if (s.writer, s.state) not in PULL_STATES_AND_WIP_INPUT_NOT_JOB_WRITES]
        starts |= found.starts
    return sites, starts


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


class Table(unittest.TestCase):
    def test_the_states_are_the_records(self):
        self.assertEqual(dm.STATES, dispatch_state.STATES)
        self.assertEqual(set(dm.TERMINAL), set(dispatch_state.SETTLED))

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
