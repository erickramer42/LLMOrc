"""A turn's build slot, its memory floor and its test lock taken together, in that one order and only once both lines are free; a run waiting on one of them holds none of the others, and a wait has a bound."""

import time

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
        and test_lock.ticket_alive(path, q.me, now, q.is_alive, q.windows, q.table)
        for path in (q.queue / name for name in q.listed(q.queue)))


def take_both(slot: build_lock.BuildLock, tests: test_lock.Queue, priority: bool, label: str, command: str,
              say=print, bound_s: float | None = None) -> None:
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
    line through the settle wait and the memory floor, so no tests-only run passes it there. A run that is not
    urgent lets the test line by through those waits."""
    bound = BOUND_POLLS * test_lock.POLL_S if bound_s is None else bound_s
    build_prio = priority or slot.priority
    q = slot.q
    if tests.ticket is None:
        tests.enter(priority)
    if q.held is not None:
        if tests.attempt(priority, label):
            return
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
                slot.claim(say, command, lambda: tests.let_pass(not urgent()))
                if tests.attempt(priority, label):
                    done = True
                    return
                slot.give_back()
                gave += 1
            text = f"{slot.what()}: {q.waiting_text(True)}; test lock: {tests.waiting_text(True)}"
            tests.say_once(say, f"both {text}", f"waiting for the build slot and the test lock together ({text})")
            (tests.sleep or time.sleep)(test_lock.POLL_S)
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
