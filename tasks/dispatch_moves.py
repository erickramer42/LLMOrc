"""The dispatcher job's life cycle as one table: each job state and each allowed move between them (ADR-0143, State)."""

from typing import Dict, NamedTuple, Tuple

NONE = "none"
STATES = ("running", "draft", "ready", "held", "armed", "merge-ready", "blocked", "unfinished", "question", "stopped", "lost",
          "failed", "unverified", "merged", "closed", "dropped", "stale", "reported", "batched", "done", "unreadable", "waiting")
TERMINAL = ("merged", "closed", "dropped", "stale", "reported", "done")
DERIVED_AT = "9e5c60d"
ITEM_STATE = ("an item's state is its newest record's; a move in place changes that record, and a `new` move writes the next "
              "round's record, so the item moves from the newest record's state to the new one's")

RUNNER, FILL, EVENT, READ, PERSON = "runner", "fill", "event", "read", "person"
PASSES: Dict[str, str] = {
    RUNNER: "a job's runner around its client run",
    FILL: "the fill pass: by hand, scheduled, at a merge's webhook or at a runner's exit",
    EVENT: "a pull request event: a pr-watch pass, a CI line, or `dispatch fix` routing the pull request",
    READ: "any read of the records: a fill, `status`, an event",
    PERSON: "a command a person runs",
}
AUTOMATIC = (RUNNER, FILL, EVENT, READ)

START, ARM, DISARM, PUSH, OPEN = "start", "arm", "disarm", "push", "open"
ACTS: Dict[str, str] = {
    START: "starts a client round", ARM: "arms auto-merge", DISARM: "turns auto-merge off and reads it back",
    PUSH: "pushes a job branch", OPEN: "opens a pull request",
}

STOP_WRITES, FILL_HOLD, ARM_HOLD, START_LOCK, START_GATE = "stop_writes", "fill_hold", "arm_hold", "start_lock", "start_gate"
SLOTS, MEMORY, MACHINE, ROUND_CAP, FIX_ROUNDS = "slots", "memory", "machine", "round_cap", "fix_rounds"
CANARY, SAFETY, OVERLAP = "canary", "safety", "overlap"
CHECKS: Dict[str, str] = {
    STOP_WRITES: "the stop-writes switch (ADR-0103)",
    FILL_HOLD: "the fill hold (`dispatch hold-fill`) on the scheduled, webhook and exit fills and on an event's job recovery, which "
               "under it starts and pushes nothing but still settles its own merged or closed pull request; a fill by hand and "
               "`dispatch fix` by hand run despite it",
    ARM_HOLD: "the arm hold and `arm: hold`",
    START_LOCK: "the start lock",
    START_GATE: "dispatch_run.start_gate: the stop-writes switch, job slots, memory, the machine gate and the usage hold (the "
                "client's window over dispatch.usage_hold, or its open breaker)",
    SLOTS: "a free job slot, checked on its own", MEMORY: "min_free_gb, checked on its own",
    MACHINE: "the machine gate, checked on its own", ROUND_CAP: "dispatch.round_cap", FIX_ROUNDS: "dispatch.fix_rounds",
    CANARY: "the prepare check and its canary", SAFETY: "the safety check on files and labels",
    OVERLAP: "the hold behind a lower-numbered overlapping job pull request",
}

PR_OPEN = ("draft", "ready", "held", "armed", "merge-ready")
OWN_ENDED = ("blocked", "stopped", "unfinished")
HANDLED = ("running", *PR_OPEN, "unverified", *OWN_ENDED)
FAULTED = ("lost", "failed", "blocked", "stopped")
PAUSED = ("stopped", "unfinished", "lost", "failed", "blocked")
RESUMABLE = ("unfinished", "stopped", "blocked", "waiting", "unverified")
RETRY_ENDS = ("stopped", "blocked", "failed", "lost", "unfinished")
DROPPABLE = ("blocked", "unfinished", "question", "stopped", "failed", "unverified", "lost", "batched", "waiting", *PR_OPEN)
DISPOSABLE = (*PR_OPEN, "blocked", "unfinished", "question", "stopped", "lost", "failed", "unverified", "batched", "merged",
              "closed")
CAPPED = ("lost", "failed", "blocked", "stopped", "unfinished", "question", *PR_OPEN)


class Move(NamedTuple):
    src: Tuple[str, ...]
    dst: str
    by: str
    writer: str
    cause: str
    acts: Tuple[str, ...] = ()
    checks: Tuple[str, ...] = ()
    new: bool = False
    fill_pass: bool = False
    fix: bool = False


RETRY_CHECKS = (STOP_WRITES, START_LOCK, START_GATE, ROUND_CAP)
GATED = (START_LOCK, STOP_WRITES, START_GATE, ROUND_CAP)
FIX_CHECKS = (*GATED, FIX_ROUNDS)


def _starts(src, writer, cause, acts, checks, by=(FILL, EVENT), fill_pass=True, fix=False) -> Tuple[Move, ...]:
    """One start row per pass that reaches the writer; a fill's row and an event's recovery row (a fill pass) carry the fill hold,
    an event's other row carries what its path checks. `fix` marks a writer whose new record can be a fix round: it writes the
    round's cause (dispatch_cause.mark), which tests/test_dispatch_moves.py pins."""
    return tuple(Move(src, "running", b, writer, cause, acts, (*checks, FILL_HOLD) if b == FILL or (b == EVENT and fill_pass) else checks,
                      True, fill_pass, fix)
                 for b in by)


RECHECK_CHECKS = (STOP_WRITES, START_LOCK)


def _retry_pass(src, dst, writer, cause, acts=(), checks=(), settles=False) -> Tuple[Move, ...]:
    """One row per pass that runs the retry pass (dispatch_retry.retry_all): a fill's, and an event's recovery (dispatch._recover).
    Both obey the fill hold, except that an event under it still settles its own merged or closed pull request (settles)."""
    return tuple(Move(src, dst, b, writer, cause, acts, checks if b == EVENT and settles else (*checks, FILL_HOLD))
                 for b in (FILL, EVENT))


MOVES: Tuple[Move, ...] = (
    Move((NONE,), "running", FILL, "dispatch_state.new_record", "the record every new round starts from; the caller's row is the move"),
    Move((NONE,), "running", FILL, "dispatch._new", "fill starts a queued item that passed the plan, admission and the stale check",
         (START,), (STOP_WRITES, FILL_HOLD, START_LOCK, SLOTS, MEMORY, MACHINE, CANARY), True, True),
    Move((NONE,), "stale", FILL, "dispatch_stale.skip", "an item about to start whose branch is on the remote, whose text merged "
         "under another id or whose dated line the trunk took", (), (STOP_WRITES, START_LOCK), True),
    Move((NONE,), "held", PERSON, "dispatch_orphan.adopt", "`dispatch fix` on an open pull request no record holds, a review item "
         "holding at its head", (), (), True),
    Move((NONE,), "unreadable", READ, "dispatch_state.unreadable_record", "a record file that does not parse, read as a record "
         "that holds its slot; never written", (), (), True),
    *_starts(PR_OPEN + OWN_ENDED, "dispatch_run._fix_locked", "a fix round: red, held or in conflict at an event, or notes "
             "left on a running job at its runner's close", (DISARM, START), FIX_CHECKS, by=(EVENT, RUNNER), fill_pass=False, fix=True),
    *_starts(PR_OPEN + OWN_ENDED, "dispatch_run._fix_locked", "a kept fix round the start gate refused (fix_due), started by the "
             "retry pass of a fill or of an event's recovery (dispatch._recover)", (DISARM, START), FIX_CHECKS, fix=True),
    Move(PR_OPEN + OWN_ENDED, "running", PERSON, "dispatch_run._fix_locked", "`dispatch fix <pr>` with trouble, a note or an extra "
         "round", (DISARM, START), FIX_CHECKS, True, fix=True),
    *_starts(FAULTED, "dispatch_retry.start", "the one automatic retry of a lost or failed round, a block on a passing cause or a "
             "tool stop", (DISARM, START), RETRY_CHECKS, fix=True),
    *_starts(PAUSED, "dispatch_retry._continue", "the one continued round in the kept worktree after a wall, token or tool stop, "
             "uncommitted work, a build-lock block or a lost or failed safety round, and each fresh-context handover's round (no fix "
             "round of the cap, at most dispatch.fresh_context's `max` per item)", (DISARM, START), RETRY_CHECKS, fix=True),
    *_starts(("lost",), "dispatch_resume.resume_one", "a lost round whose runner died is resumed in its worktree",
             (DISARM, START), (*GATED,), by=(FILL, EVENT), fix=True),
    Move(("lost",), "running", PERSON, "dispatch_resume.resume_one", "`dispatch resume-lost` (or its logon task)", (DISARM, START),
         (*GATED, FILL_HOLD), True, True, True),
    *(Move(("lost",), "running", b, "dispatch_resume.end_one", "a lost round whose clean head, which it moved, precheck passed "
           "since its start runs again under a runner of its own that ends it with no model round (pass_end); its push "
           "(dispatch_strand._origin) unarms the pull request first", (DISARM, PUSH, START),
           (*GATED, FILL_HOLD), False, True) for b in (FILL, EVENT, PERSON)),
    *_starts(("blocked",), "dispatch_reprepare._again", "a prepare restart after the canary passed, or a memory restart once the "
             "GB the build needs is free", (DISARM, START), (*GATED, CANARY), by=(FILL,), fix=True),
    Move(RESUMABLE + ("question",), "running", PERSON, "dispatch_retry._round", "`dispatch resume` or `dispatch answer` with the "
         "start gate open", (START,), GATED, True),
    *_starts(RESUMABLE + ("question",), "dispatch_retry._round", "a kept answer, resume or lean started by fill once the gate opens",
             (START,), GATED, by=(FILL,)),

    Move(("running",), "running", RUNNER, "dispatch_run.claim", "the runner takes the record: its pid and start time, refused "
         "while another live runner holds it"),
    Move(("running",), "blocked", FILL, "dispatch_run.launch", "a fix round of a lineage at its round cap, or a runner that could "
         "not spawn", (), (ROUND_CAP,)),
    Move(("running",), "failed", RUNNER, "dispatch_run._exit", "the client exited non-zero with no result"),
    Move(("running",), "waiting", RUNNER, "dispatch_run._waiting", "the client ended on an authentication, usage, rate or server "
         "error: no retry is spent, the worktree is kept, and a fill's resume pass starts the next round once the window resets or "
         "a cheap check passes, never while the breaker is open (dispatch_wait.resume)"),
    Move(("running",), "held", RUNNER, "dispatch_run._waiting", "a fix round's client ended on such an error: its pull request is "
         "held with the round kept (fix_due) for the start gate, which holds it under the usage hold"),
    Move(("running",), "failed", RUNNER, "dispatch_run._waiting", "the item's rounds ended on such an error more than "
         "dispatch_usage.WAITS_MAX times: it fails and report_to is told, so no round waits for good"),
    Move(("running",), "done", RUNNER, "dispatch_run._exit", "nothing changed and nothing pushed (dispatch_done.no_change)"),
    Move(("running",), "blocked", RUNNER, "dispatch_run._unrun", "the job could not run: a passing cause, a config or environment "
         "fault, a failed prepare"),
    Move(("running",), "unfinished", RUNNER, "dispatch_run._unrun", "the branch's base predates the trunk's prepare files"),
    Move(("running",), "done", RUNNER, "dispatch_run._finish", "an answered round that changed nothing"),
    Move(("running",), "blocked", RUNNER, "dispatch_run._finish", "the branch head moved off the job's last push"),
    Move(("running",), "draft", RUNNER, "dispatch_run._finish", "a fix round whose pull request the handler leaves as it was"),
    *(Move(("running",), dst, RUNNER, "dispatch_end.ci_wait", f"under dispatch.end_at_push a fix round that ended at its push "
           f"while CI runs at that head ({how}): waiting on CI, nothing settled or armed") for dst, how in
      (("ready", "a ready pull request"), ("draft", "a draft one"))),
    Move(("running",), "blocked", RUNNER, "dispatch_run._reported", "a report job with no final message, or that pushed"),
    Move(("running",), "reported", RUNNER, "dispatch_run._reported", "a report job's final message kept in the state folder"),
    Move(("running",), "question", RUNNER, "dispatch_run._question", "the final line asks `QUESTION:` and no pull request is open"),
    Move(("running",), "stopped", RUNNER, "dispatch_run._stopped", "a budget trip, the client's own cost cap or the stop-writes "
         "switch"),
    Move(("running",), "merged", RUNNER, "dispatch_run._gone", "the round's pull request merged before or while it ran"),
    Move(("running",), "closed", RUNNER, "dispatch_run._gone", "the round's pull request closed before or while it ran"),
    Move(("running",), "unfinished", RUNNER, "dispatch_run._kept", "uncommitted work and no pull request", (PUSH,), (STOP_WRITES,)),
    Move(("running",), "stopped", RUNNER, "dispatch_run._kept", "uncommitted work beside an open pull request",
         (DISARM, PUSH), (STOP_WRITES,)),
    Move(("running",), "blocked", RUNNER, "dispatch_run._left", "a run_in clone holds work origin's branch lacks", (DISARM,)),
    Move(("running",), "blocked", RUNNER, "dispatch_round_push.push",
         "the hook-on push of a commit the round made that origin's branch lacks failed and the round ended by itself "
         "(a client stop, its cost cap and its outage keep their own end)", (PUSH,), (STOP_WRITES,)),
    Move(("running",), "stopped", RUNNER, "dispatch_pause.ended", "a told job ended on its `RESUME:` line"),
    Move(("running",), "blocked", RUNNER, "dispatch_docs._blocked", "a docs job whose diff the docs rule does not pass"),
    Move(("running",), "blocked", RUNNER, "dispatch_end.open_safety", "a safety job's draft could not be opened as a labeled draft",
         (OPEN,), (STOP_WRITES,)),
    Move(("running", "unverified"), "unverified", RUNNER, "dispatch_end.end_check", "GitHub or the action record could not be read"),
    Move(("running", "unverified"), "blocked", RUNNER, "dispatch_end.end_check", "no pull request, or one not a draft at exit"),
    Move(("running", "unverified"), "done", RUNNER, "dispatch_end.end_check", "a person readied the job's pull request"),
    Move(("running", "unverified"), "draft", RUNNER, "dispatch_end.end_check", "a draft pull request for the branch's head"),
    Move(("running", "unverified"), "blocked", RUNNER, "dispatch_end.base_check", "a task's draft pull request targets a base other than "
         "the job's own, the trunk or its batch branch, and the set-back failed", (), (STOP_WRITES,)),
    Move(("running", "unverified"), "unverified", RUNNER, "dispatch_end.base_check", "a task's draft pull request whose base GitHub "
         "would not show, read again at the next check"),
    Move(("running", "blocked"), "blocked", RUNNER, "dispatch_batch_run.finish", "a batch member whose push to the batch branch "
         "did not land, or that pushed nothing of its own", (PUSH,), (STOP_WRITES,)),
    Move(("running", "blocked"), "batched", RUNNER, "dispatch_batch_run.finish", "a batch member's head on the batch branch, read "
         "back", (PUSH,), (STOP_WRITES,)),

    Move(HANDLED, "unverified", EVENT, "dispatch_end.handle", "the pull request could not be read"),
    Move(HANDLED, "merged", EVENT, "dispatch_end.handle", "the pull request merged"),
    Move(HANDLED, "closed", EVENT, "dispatch_end.handle", "the pull request closed"),
    Move(HANDLED, "held", EVENT, "dispatch_end._text_held", "the text check holds the title or body", (DISARM,)),
    Move(HANDLED, "held", EVENT, "dispatch_end._trouble", "red, a red run still running, a held review item, a person's review, "
         "red only as main is, or unread review records"),
    Move(HANDLED, "draft", EVENT, "dispatch_end._draft", "a draft pull request, the cold-read wait told once"),
    Move(HANDLED, "blocked", EVENT, "dispatch_end._draft", "a safety label or body write failed, or a cold read that will not count"),
    Move(HANDLED, "blocked", EVENT, "dispatch_end._moved", "the head is not the job's last push", (DISARM,)),
    Move(HANDLED, "blocked", EVENT, "dispatch_end._disarmed", "a safety disarm that could not be confirmed", (DISARM,)),
    Move(HANDLED, "blocked", EVENT, "dispatch_end._safety", "a safety gap: a label, an intent, a body or who armed it", (DISARM,),
         (SAFETY,)),
    Move(HANDLED, "held", EVENT, "dispatch_end._safety", "a tag and file mismatch, or an arm not the owner's, disarmed",
         (DISARM,), (SAFETY,)),
    Move(HANDLED, "ready", EVENT, "dispatch_end._safety", "a safety pull request waiting on its cold read, checks or review",
         (), (SAFETY,)),
    Move(HANDLED, "merge-ready", EVENT, "dispatch_end._safety", "a safety pull request green with its cold read, for the owner to "
         "arm, or armed by the owner", (), (SAFETY,)),
    Move(HANDLED, "armed", EVENT, "dispatch_end._safety", "armed by the owner, checks not yet green", (), (SAFETY,)),
    Move(HANDLED, "merge-ready", EVENT, "dispatch_end.settle", "armed and green with no hold"),
    Move(HANDLED, "armed", EVENT, "dispatch_end.settle", "armed by the handler after the head, safety and overlap checks, or "
         "found armed", (ARM,), (STOP_WRITES, ARM_HOLD, SAFETY, OVERLAP)),
    Move(HANDLED, "held", EVENT, "dispatch_end.settle", "files overlap a lower open job pull request, or it cannot be read",
         (), (OVERLAP,)),
    Move(HANDLED, "ready", EVENT, "dispatch_end.settle", "ready and unarmed under the arm hold", (), (ARM_HOLD,)),
    Move(HANDLED, "blocked", EVENT, "dispatch_end.settle", "GitHub refused the arm, or did not read it back armed", (ARM,),
         (STOP_WRITES, ARM_HOLD)),

    Move(("unverified",), "held", EVENT, "dispatch_run.recheck", "an end recheck finds trouble: a fix round follows"),
    Move(("unverified",), "blocked", EVENT, "dispatch_run.recheck", "an end recheck finds the head moved"),
    Move(PR_OPEN + OWN_ENDED, "merged", EVENT, "dispatch_run._unneeded", "merged before the fix round starts"),
    Move(PR_OPEN + OWN_ENDED, "closed", EVENT, "dispatch_run._unneeded", "closed before the fix round starts"),
    Move(PR_OPEN + OWN_ENDED, "blocked", EVENT, "dispatch_run._fix_locked", "trouble left after fix_rounds rounds", (),
         (FIX_ROUNDS,)),
    Move(PR_OPEN, "held", EVENT, "dispatch_run._hand_held", "a posted hand check is the only cause and starts no round"),
    Move(("armed", "merge-ready"), "ready", EVENT, "dispatch_merge.merge", "the trunk merged into a branch behind it and pushed, "
         "no model", (DISARM, PUSH), (STOP_WRITES,)),
    Move(CAPPED, "blocked", FILL, "dispatch_cap.block", "a round of a lineage at its round cap, from any path", (PUSH,),
         (STOP_WRITES, ROUND_CAP)),
    Move(("armed", "merge-ready"), "ready", PERSON, "dispatch_end.disarm_held", "`dispatch hold-arm on` disarms what is armed",
         (DISARM,), (ARM_HOLD,)),

    *_retry_pass(FAULTED, "blocked", "dispatch_retry.block", "a second fault after the one retry"),
    *_retry_pass(FAULTED, "unfinished", "dispatch_retry.start", "a faulted round whose kept worktree holds work: no retry"),
    *_retry_pass(PAUSED, "unfinished", "dispatch_retry._continue", "the trunk changed the files the job changed: a person decides"),
    *_retry_pass(RETRY_ENDS, "blocked", "dispatch_retry._push_retries", "a push-only retry whose push, tried again by "
                 "dispatch_batch_run.recheck, still does not land", (PUSH,), RECHECK_CHECKS),
    *_retry_pass(DISPOSABLE, "merged", "dispatch_retry.dispose", "the sweep finds the pull request merged", settles=True),
    *_retry_pass(DISPOSABLE, "closed", "dispatch_retry.dispose", "the sweep finds the pull request closed", settles=True),
    *_retry_pass(RETRY_ENDS, "dropped", "dispatch_batch_run._settle", "a push-only retry round settled under the blocked round its "
                 "recheck finished, with or without the push", (PUSH,), RECHECK_CHECKS),
    Move(RETRY_ENDS, "dropped", PERSON, "dispatch_batch_run._settle", "`dispatch recheck <item>` (by_hand) settles the retry round "
         "under the blocked round its push finished", (PUSH,), RECHECK_CHECKS),
    Move(("batched",), "draft", FILL, "dispatch_batch_run.open_pull", "a batch's pull request opened, its newest member taking it",
         (OPEN,), (STOP_WRITES,)),
    Move(("batched",), "dropped", FILL, "dispatch_batch_rebuild.detect", "every commit of a batched member is on the trunk"),
    Move(("running",), "lost", READ, "dispatch_state.reap_lost", "a running record whose runner is dead, or that never got a pid"),
    Move(("running", "lost"), "stopped", PERSON, "dispatch_stop.stop", "`dispatch stop <item> --why`"),
    Move(DROPPABLE, "dropped", PERSON, "dispatch_drop.drop", "`dispatch drop <item> --why`, an open pull request's states only "
         "while it is open"),
)

COMPUTED: Dict[str, Tuple[str, ...]] = {
    "dispatch_end.handle": ("merged", "closed"),
    "dispatch_run._gone": ("merged", "closed"),
    "dispatch_run._unneeded": ("merged", "closed"),
    "dispatch_retry.dispose": ("merged", "closed"),
}

FOLLOW_UPS: Dict[str, str] = {
    "dead end: no move leaves unreadable": "an unreadable record holds its slot until a person fixes or removes the file; a fill "
                                           "tells report_to once per file (dispatch_run.tell_unreadable), naming the path",
}


def moves_from(state: str) -> Tuple[Move, ...]:
    """The rows that move an item out of the state."""
    return tuple(m for m in MOVES if state in m.src)


def allowed(src: str, dst: str, writer: str, moves: Tuple[Move, ...] = ()) -> bool:
    """Whether the table (or the given rows) holds the writer's move from src to dst."""
    return any(src in m.src and m.dst == dst and m.writer == writer for m in moves or MOVES)
