"""A model check of the dispatcher job's life cycle table (tasks/dispatch_moves.py), in ADR-0131's pattern."""

from collections import deque
from typing import Iterable, List, Sequence

from tasks import dispatch_moves as dm

NEEDS_ON_THE_PATH = {dm.START: (dm.STOP_WRITES, dm.START_LOCK), dm.ARM: (dm.STOP_WRITES, dm.ARM_HOLD), dm.PUSH: (dm.STOP_WRITES,),
         dm.OPEN: (dm.STOP_WRITES,)}


def _reach(moves: Sequence[dm.Move], start: str) -> set:
    seen, todo = {start}, deque([start])
    while todo:
        here = todo.popleft()
        for m in moves:
            if here in m.src and m.dst not in seen:
                seen.add(m.dst)
                todo.append(m.dst)
    return seen


def findings(moves: Sequence[dm.Move] = dm.MOVES, states: Iterable[str] = dm.STATES,
             terminal: Iterable[str] = dm.TERMINAL) -> List[str]:
    """Each fault the walk finds, one line each, sorted: an unknown state, a state a new item never reaches, a dead end, a
    state only a person moves, a state that reaches no settled end, and a move whose act skips a check it needs (a start the
    stop-writes switch and the start lock, and on the fill's retry pass the fill hold; an arm the switch and the arm hold;
    a push or an open the switch)."""
    states, terminal = tuple(states), set(terminal)
    known = {*states, dm.NONE}
    out = []
    for m in moves:
        for s in (*m.src, m.dst):
            if s not in known:
                out.append(f"unknown state: {m.writer} names {s}")
    live = [s for s in states if s not in terminal]
    reached = _reach(moves, dm.NONE)
    for s in states:
        if s not in reached:
            out.append(f"unreached: no move from a new item reaches {s}")
    for s in live:
        leave = [m for m in moves if s in m.src and m.dst != s]
        if not leave:
            out.append(f"dead end: no move leaves {s}")
            continue
        if not any(m.by in dm.AUTOMATIC for m in leave):
            out.append(f"no pass picks up {s}: only a person moves it ({', '.join(sorted({m.writer for m in leave}))})")
        if not (_reach(moves, s) & terminal):
            out.append(f"no settled end: nothing from {s} reaches {', '.join(sorted(terminal))}")
    for m in moves:
        for act in m.acts:
            for need in NEEDS_ON_THE_PATH.get(act, ()):
                if need not in m.checks:
                    out.append(f"{act} skips {need}: {m.writer} by {m.by} ({', '.join(m.src)} -> {m.dst})")
        if dm.START in m.acts and m.fill_pass and m.by != dm.PERSON and dm.FILL_HOLD not in m.checks:
            out.append(f"start skips {dm.FILL_HOLD}: {m.writer} by {m.by} ({', '.join(m.src)} -> {m.dst})")
    return sorted(set(out))
