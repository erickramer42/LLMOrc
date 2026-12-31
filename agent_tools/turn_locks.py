"""A turn's build slot, its memory floor and its test lock taken together, in that one order and only once both lines are free; a run waiting on one of them holds none of the others, and a wait has a bound."""

from contextlib import contextmanager
from pathlib import Path
from typing import Callable

from agent_tools import build_lock, test_lock

BOUND_POLLS = 12
GIVE_BACKS = 2


def _holder_builds(q: test_lock.Queue, tests: test_lock.Queue) -> bool:
    """Whether a live test-lock holder waits on a build of its own tree: a ticket in the build line holds its tree (a
    build nested in its command that does not lend the lock: an older version's, or one under a shell script's lock),
    so a run that waits out that holder must let the build line by, or the two wait on each other."""
    trees = {build_lock.normal(test_lock.file_text(f / "tree").split(" (")[0]) for f in tests.locks() if tests.alive(f)}
    trees.discard("")
    now = q.clock()
    return bool(trees) and any(
        path != q.ticket and build_lock.normal(test_lock.file_text(path)) in trees
        and test_lock.ticket_alive(path, q.me, now, q.is_alive, q.windows, q.table, q.start_of)
        for path in (q.queue / name for name in q.listed(q.queue)))


def _floor_mark(tests: test_lock.Queue) -> Path:
    """`<name>.floor`: the ticket of the one run that keeps its test ticket at the head through its settle wait and
    memory floor, or `-` once that wait ended, then the tickets it held back, one per line."""
    return tests.root / f"{tests.name}.floor"


def _held_back(q: test_lock.Queue, tests: test_lock.Queue, *mine: str) -> list[str]:
    """The tickets in the test line other than `mine` and other than those of runs that also stand in the build line
    or hold a build place: the tests-only runs a run at the head holds back."""
    whole = {m.group(1) for name in q.listed(q.queue) + q.listed(q.yields) if (m := test_lock.WINPID.search(name))}
    whole |= {test_lock.file_text(f / "turnpid").split(" ")[0] for f in q.locks()}
    return [name for name in tests.listed(tests.queue)
            if name not in mine and not ((m := test_lock.WINPID.search(name)) and m.group(1) in whole)]


def _keep_head(q: test_lock.Queue, tests: test_lock.Queue) -> bool:
    """Whether this urgent run keeps its test ticket at the head through its settle wait and memory floor: only one run
    at a time does, and once one has, only after every tests-only run it held back has gone through, so a tests-only
    run waits behind one such wait at most; any other urgent run lets the test line by meanwhile."""
    mark, mine = _floor_mark(tests), tests.ticket.name
    lines = test_lock.file_text(mark).splitlines() or ["-"]
    if lines[0] == mine:
        return True
    present = tests.listed(tests.queue)
    if lines[0] != "-":
        other = tests.queue / lines[0]
        if lines[0] in present and test_lock.ticket_alive(other, tests.me, tests.clock(), tests.is_alive,
                                                          tests.windows, tests.table, tests.start_of):
            return False
        lines = ["-", *_held_back(q, tests, lines[0])]
        test_lock.write_file(mark, "\n".join(lines) + "\n")
    if any(name in present for name in lines[1:] if name != mine):
        return False
    test_lock.write_file(mark, f"{mine}\n")
    return True


def _end_head(q: test_lock.Queue, tests: test_lock.Queue, mine: str) -> None:
    """This run's wait at the head ended: the tickets it held back are named, so no other run keeps the head again
    before they go through."""
    mark = _floor_mark(tests)
    if test_lock.file_text(mark).splitlines()[:1] == [mine]:
        test_lock.write_file(mark, "\n".join(["-", *_held_back(q, tests, mine)]) + "\n")


def take_both(slot: build_lock.BuildLock, tests: test_lock.Queue, priority: bool, label: str, command: str,
              say=print, bound_s: float | None = None, until=None) -> bool:
    """Waits, holding nothing, until this run is first in the build line and in the test line with a place free in
    each; then takes the build place, waits for the memory floor holding that place alone, and takes the test lock.
    A test lock someone took in between gives the build place back, the ticket kept where it stood, and the wait goes
    on; a slot the caller already holds is given back the same way when the test lock is busy.

    While one line is not ready for the run, its ticket in the other steps out of that line (into `<line>.yield`,
    its name kept), so every run behind it goes by, a shell script's or an older version's too. Its test ticket
    always does while the run waits for the slot, so a run that holds the slot and waits for the test lock (an older
    version's) is never held up by it. The run is urgent past `bound_s` (BOUND_POLLS polls), after GIVE_BACKS build
    places given back, and from the start for a priority run. An urgent run's build ticket stays in line while it
    waits for the slot, so the build line drains to it; while it waits only for the test lock both its tickets stay
    in line, so the test line drains to it and no build behind it takes a free place meanwhile, unless a test holder
    waits on a build of its own tree, which then goes by; and while it holds a build place its test ticket stays in
    line through the settle wait and the memory floor, so no tests-only run passes it there, as long as no other run
    does so too or has held back tests-only runs that have not gone through yet (`_keep_head`). A run that is not
    urgent, or not the one, lets the test line by through those waits. A slot that counts in a pool takes its place in
    the pool first, as a build does, and holds it through this wait: every run takes a pool place before a place in
    the slot, so two such runs never wait on each other. True once both are taken; False, holding nothing, once
    `until()` holds while it waits."""
    bound = BOUND_POLLS * test_lock.POLL_S if bound_s is None else bound_s
    build_prio = priority or slot.priority
    q = slot.q
    if q.held is None and slot.quiet is not None:
        slot.quiet.wait(say, slot.environ)
    if slot.pool is not None:
        slot.pool.environ = slot.environ
        slot.pool.take(build_prio, command, say)
    if tests.ticket is None:
        tests.enter(priority)
    if q.held is not None:
        if tests.attempt(priority, label):
            return True
        slot.give_back()
    if q.ticket is None:
        q.enter(build_prio)
    began = tests.clock()
    gave = 0
    done = False

    def urgent() -> bool:
        return build_prio or gave >= GIVE_BACKS or tests.clock() - began >= bound

    try:
        while True:
            hurry = urgent()
            free_build, free_tests = q.ready(build_prio), tests.ready(priority)
            q.let_pass(not (free_tests or hurry and not _holder_builds(q, tests)))
            tests.let_pass(not free_build)
            if free_build and free_tests and q.attempt(build_prio, "", command):
                slot.nested = False
                mine = tests.ticket.name
                try:
                    slot.claim(say, command, lambda: tests.let_pass(not (urgent() and _keep_head(q, tests))))
                finally:
                    _end_head(q, tests, mine)
                if tests.attempt(priority, label):
                    done = True
                    return True
                slot.give_back()
                gave += 1
            if until is not None and until():
                return False
            q.say_gone(say)
            tests.say_gone(say)
            text = f"{slot.what()}: {q.waiting_text(True)}; test lock: {tests.waiting_text(True)}"
            tests.say_once(say, f"both {text}", f"waiting for the build slot and the test lock together ({text})")
            test_lock.pause(tests.sleep, "slot", tests.environ)
    finally:
        if not done:
            tests.release()
            slot.drop()


def lend(slot: build_lock.BuildLock, outer: test_lock.Lent, priority: bool, command: str, say=print) -> None:
    """A build nested in a command that holds the test lock, and that would wait for its slot, the settle wait or the
    memory floor: the test lock goes back to the test line while it waits, its ticket aside at the holder's place,
    and comes back with the build place, both taken together. A build refused for memory still takes the test lock
    back alone before it raises, so the holder's command never goes on without it."""
    outer.give()
    try:
        take_both(slot, outer, priority, "", command, say)
    except Exception:
        outer.reclaim(say)
        raise
    finally:
        outer.settle()


def same_line(outer: test_lock.Lent, tests: test_lock.Queue) -> bool:
    """Whether the test lock a command this run sits inside holds is this queue's own, in the same state folder."""
    return outer.name == tests.name and build_lock.normal(str(outer.root)) == build_lock.normal(str(tests.root))


def held_around(env: dict, tests: test_lock.Queue) -> bool:
    """Whether a command this run sits inside holds this queue's test lock now (`test_lock.lent`); read again while the
    run waits, since that lock may be lent to the line when the run starts (a sibling nested run lent it) and back
    with the holder later, and the holder waits on this run."""
    outer = test_lock.lent(env, tests)
    return outer is not None and same_line(outer, tests)


def inside(slot: build_lock.BuildLock, building: bool, priority: bool, command: str, env: dict,
           run: Callable[[dict, tuple], int], say=print) -> int:
    """A turn nested in a command that holds this queue's test lock (`test_lock.lent`: the marker's nonce is the lock
    folder's and its holder runs) runs under that hold and takes no test lock, so it never waits on the run it sits
    inside, a mutation run started by a verify command say; a step that builds takes the slot as any build
    nested in that command does, the test lock lent to the line while it waits for the slot or memory."""
    if not building:
        return run(env, ())
    try:
        slot.take(priority, command, say)
        return run(slot.child_env(env), (() if slot.nested else (slot.q,)) + slot.pool_queues())
    finally:
        slot.drop()


@contextmanager
def lent_out(outer: test_lock.Lent | None, say=print):
    """A turn nested in a command that holds another queue's test lock gives that lock back to its line for the
    nested run, the holder's ticket aside at its place, and takes it back after, so that line never waits on a run
    that waits for another queue's locks; with no such holder it takes nothing."""
    if outer is None:
        yield
        return
    outer.give()
    try:
        yield
    finally:
        try:
            outer.reclaim(say)
        finally:
            outer.settle()
