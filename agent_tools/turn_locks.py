"""A turn's build slot, its memory floor and its test lock taken together, in that one order and only once both lines are free; a run waiting on one of them holds none of the others, and a wait has a bound."""

import time

from agent_tools import build_lock, test_lock

BOUND_POLLS = 12


def take_both(slot: build_lock.BuildLock, tests: test_lock.Queue, priority: bool, label: str, command: str,
              say=print, bound_s: float | None = None) -> None:
    """Waits, holding nothing, until this run is first in the build line and in the test line with a place free in
    each; then takes the build place, waits for the memory floor holding that place alone, and takes the test lock.
    A test lock someone took in between gives the build place back, the ticket kept where it stood, and the wait goes
    on; a slot the caller already holds is given back the same way when the test lock is busy.

    While one line is not ready for the run, its ticket in the other steps out of that line (into `<line>.yield`,
    its name kept), so every run behind it goes by, a shell script's or an older version's too. That lasts only
    `bound_s` (BOUND_POLLS polls; from the start for a priority run): past it the run's build ticket stays in line,
    so the build line drains to it, and its test ticket stays in line from the moment the build line is ready for
    it, so the test line drains to it next. A test ticket never stands while the run waits for the slot, so a run
    that holds the slot and waits for the test lock (an older version's) is never held up by it."""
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
    done = False
    try:
        while True:
            urgent = build_prio or tests.clock() - began >= bound
            free_build, free_tests = q.ready(build_prio), tests.ready(priority)
            q.let_pass(not (urgent or free_tests))
            tests.let_pass(not free_build)
            if free_build and free_tests and q.attempt(build_prio, "", command):
                tests.let_pass(not urgent)
                slot.nested = False
                slot.claim(say, command)
                if tests.attempt(priority, label):
                    done = True
                    return
                slot.give_back()
            text = f"{slot.what()}: {q.waiting_text(True)}; test lock: {tests.waiting_text(True)}"
            tests.say_once(say, f"both {text}", f"waiting for the build slot and the test lock together ({text})")
            (tests.sleep or time.sleep)(test_lock.POLL_S)
    finally:
        if not done:
            tests.release()
            slot.drop()


def lend(slot: build_lock.BuildLock, outer: test_lock.Lent, priority: bool, command: str, say=print) -> None:
    """A build nested in a command that holds the test lock, and that would wait for its slot or the memory floor:
    the test lock goes back to the test line while it waits, its ticket aside at the holder's place, and comes back
    with the build place, both taken together. A build refused for memory still takes the test lock back alone
    before it raises, so the holder's command never goes on without it."""
    outer.give()
    try:
        take_both(slot, outer, priority, "", command, say)
    except Exception:
        outer.reclaim(say)
        raise
    finally:
        outer.settle()
