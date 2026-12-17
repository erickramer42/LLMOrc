"""An explicit-state model of the task board's claim, lease and finish protocol (ADR-0131)."""

from collections import deque
from typing import NamedTuple, Optional

OPEN, CLAIMED, DONE = "open", "claimed", "done"
LEASE_TICKS = 2
MAX_GRANTS = 3
FINAL, REJECT = "final", "reject"
NOBODY = -1


class Variant(NamedTuple):
    locked_claim: bool = True
    locked_answer: bool = True
    checks_lease: bool = True
    lapse_reopens: bool = True


class State(NamedTuple):
    state: str
    holder: int
    gen: int
    answered: bool
    age: int
    grants: int
    finishes: int
    held: tuple
    pending: tuple
    flags: frozenset


class Result(NamedTuple):
    states: int
    violation: Optional[str]
    trace: tuple


def initial(workers: int) -> State:
    return State(OPEN, NOBODY, 0, False, 0, 0, 0, (0,) * workers, (None,) * workers, frozenset())


def _set(items: tuple, index: int, value) -> tuple:
    return items[:index] + (value,) + items[index + 1:]


def _live(s: State, w: int) -> bool:
    return (s.state == CLAIMED and s.holder == w and s.gen == s.held[w]
            and s.age < LEASE_TICKS)


def _finished(s: State) -> State:
    flags = s.flags | {"double_finish"} if s.finishes else s.flags
    return s._replace(state=DONE, finishes=s.finishes + 1, age=0, flags=flags)


def _reopened(s: State) -> State:
    return s._replace(state=OPEN, holder=NOBODY, answered=False, age=0)


def lapse(s: State, v: Variant) -> State:
    if s.state != CLAIMED or s.age < LEASE_TICKS:
        return s
    if s.answered:
        return _finished(s)
    return _reopened(s) if v.lapse_reopens else s


def _grant(s: State, w: int) -> State:
    taken = s.state == DONE or (s.state == CLAIMED and s.age < LEASE_TICKS and s.holder != w)
    flags = s.flags | {"double_grant"} if taken else s.flags
    gen = s.grants + 1
    return s._replace(state=CLAIMED, holder=w, gen=gen, grants=gen, answered=False, age=0,
                      held=_set(s.held, w, gen), flags=flags)


def _write_answer(s: State, w: int, kind: str, truth: State) -> State:
    flags = s.flags if _live(truth, w) else s.flags | {"stale_finish"}
    if kind == FINAL or s.answered:
        return _finished(s._replace(flags=flags, held=_set(s.held, w, 0)))
    return s._replace(state=CLAIMED, holder=w, gen=s.held[w], answered=True, age=0, flags=flags)


def _claim(s, v, w):
    s1 = lapse(s, v)
    if s1.state == OPEN:
        return (_grant(s1, w), True) if s1.grants < MAX_GRANTS else None
    if s1.state == CLAIMED and s1.holder == w:
        return s1._replace(held=_set(s1.held, w, s1.gen)), True
    return s1, False


def _answer(s, v, w, kind):
    if not s.held[w]:
        return None
    s1 = lapse(s, v) if v.checks_lease else s
    if s1.state == CLAIMED and s1.holder == w and s1.gen == s.held[w]:
        return _write_answer(s1, w, kind, s), True
    return s1._replace(held=_set(s1.held, w, 0)), False


def _claim_read(s, v, w):
    if s.pending[w] is None and s.grants < MAX_GRANTS and lapse(s, v).state == OPEN:
        return s._replace(pending=_set(s.pending, w, ("claim",))), True
    return None


def _claim_write(s, v, w):
    if s.pending[w] != ("claim",):
        return None
    return _grant(s._replace(pending=_set(s.pending, w, None)), w), True


def _answer_read(s, v, w, kind):
    s1 = lapse(s, v)
    if (s.pending[w] is None and s.held[w] and s1.state == CLAIMED and s1.holder == w
            and s1.gen == s.held[w]):
        return s._replace(pending=_set(s.pending, w, ("answer", kind))), True
    return None


def _answer_write(s, v, w):
    if s.pending[w] is None or s.pending[w][0] != "answer":
        return None
    cleared = s._replace(pending=_set(s.pending, w, None))
    return _write_answer(cleared, w, s.pending[w][1], s), True


def _release(s, v):
    s1 = lapse(s, v)
    if s1.state == CLAIMED and not s1.answered:
        return _reopened(s1), True
    return (s1, False) if s1 != s else None


def _read(s, v):
    s1 = lapse(s, v)
    return (s1, True) if s1 != s else None


def _tick(s, v):
    if s.state != CLAIMED or s.age >= LEASE_TICKS:
        return None
    return s._replace(age=s.age + 1), True


def moves(workers: int, v: Variant) -> list:
    out = [("release",), ("read",), ("tick",)]
    for w in range(workers):
        out += [("claim", w)] if v.locked_claim else [("claim_read", w), ("claim_write", w)]
        out += ([("answer", w, FINAL), ("answer", w, REJECT)] if v.locked_answer
                else [("answer_read", w, FINAL), ("answer_read", w, REJECT),
                      ("answer_write", w)])
    return out


def step(s: State, move: tuple, v: Variant):
    fn = {"claim": _claim, "answer": _answer, "claim_read": _claim_read,
          "claim_write": _claim_write, "answer_read": _answer_read,
          "answer_write": _answer_write, "release": _release, "read": _read,
          "tick": _tick}[move[0]]
    return fn(s, v, *move[1:])


def settles(s: State, v: Variant) -> bool:
    for _ in range(LEASE_TICKS):
        stepped = _tick(s, v)
        s = stepped[0] if stepped else s
    return lapse(s, v).state != CLAIMED


def check(v: Variant, workers: int = 2) -> Result:
    start = initial(workers)
    parent = {start: None}
    queue = deque([start])
    while queue:
        s = queue.popleft()
        if s.state == CLAIMED and not settles(s, v):
            return Result(len(parent), "liveness", _trace(parent, s))
        for move in moves(workers, v):
            got = step(s, move, v)
            if got is None or got[0] in parent:
                continue
            parent[got[0]] = (s, move)
            if got[0].flags:
                return Result(len(parent), sorted(got[0].flags)[0], _trace(parent, got[0]))
            queue.append(got[0])
    return Result(len(parent), None, ())


def _trace(parent: dict, s: State) -> tuple:
    out = []
    while parent[s] is not None:
        s, move = parent[s]
        out.append(move)
    return tuple(reversed(out))
