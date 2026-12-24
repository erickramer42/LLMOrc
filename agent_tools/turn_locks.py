"""A turn's build slot, its memory floor and its test lock taken together, in that one order and only once both lines are free; a run waiting on one of them holds none of the others."""

import time

from agent_tools import build_lock, test_lock


def take_both(slot: build_lock.BuildLock, tests: test_lock.Queue, priority: bool, label: str, command: str,
              say=print) -> None:
    """Waits, holding nothing, until this run is first in the build line and in the test line with a place free in
    each; then takes the build place, waits for the memory floor holding that place alone, and takes the test lock.
    A test lock someone took in between gives the build place back to the next in line, the ticket kept where it
    stood, and the wait goes on. While one line is not ready for the run, its ticket in the other lets the runs
    behind it by, so a run queued on the build slot or the memory floor never holds up the test line, nor one
    queued on the test lock the build line. A slot the caller already holds is given back the same way on a miss.
    A shell turn script reads no `.yield` mark: it waits behind such a ticket as before."""
    build_prio = priority or slot.priority
    q = slot.q
    if q.held is None:
        q.enter(build_prio)
    tests.enter(priority)
    done = False
    try:
        while True:
            if q.held is None:
                free_build, free_tests = q.ready(build_prio), tests.ready(priority)
                q.let_pass(not free_tests)
                tests.let_pass(not free_build)
                if free_build and free_tests and q.attempt(build_prio, "", command):
                    tests.let_pass(True)
                    slot.nested = False
                    slot.claim(say, command)
            if q.held is not None:
                tests.let_pass(False)
                if tests.attempt(priority, label):
                    done = True
                    return
                slot.give_back()
                q.let_pass(True)
            text = f"{slot.what()}: {q.waiting_text(True)}; test lock: {tests.waiting_text(True)}"
            tests.say_once(say, f"both {text}", f"waiting for the build slot and the test lock together ({text})")
            (tests.sleep or time.sleep)(test_lock.POLL_S)
    finally:
        if not done:
            tests.release()
            slot.drop()
