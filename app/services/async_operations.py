"""Deferred AI work: what "in progress" means, and what happens to it when the process dies.

Two operations in this app take minutes rather than milliseconds -- a resume parse (98-183s
measured) and a placement-path generation (~163-202s). Both ran inside the request that asked
for them, which meant the student's phone held an HTTP connection open for three minutes and
any proxy, load balancer or radio handover in between could end the request while the work
carried on. This module is what moves that work off the request and gives the client something
honest to poll.

**Why there is no queue, broker or worker process here.**

The question a durable job system answers is "how does this work *resume* after the process
running it dies". That is the right question for a payment capture or an outbound email -- work
somebody else is owed, which must happen whether or not anyone is still watching. It is the
wrong question for these two operations, for a reason worth stating precisely:

* The **state** is already durable, and it is the state that matters. `OperationClaim` is a row
  in the same PostgreSQL database as everything else, with a status of claimed/succeeded/
  failed/abandoned, the result's kind and row id, and a `UNIQUE (profile_id, idempotency_key)`
  that makes duplicate suppression a storage-engine guarantee rather than a Python one. A
  process dying does not lose that row.
* The **executor** is not durable, and does not need to be. `BackgroundTasks` runs in the web
  server process; a restart mid-parse abandons the work. What it cannot do is lose track of the
  work, because `idempotency.CLAIM_TIMEOUT` already defines exactly this case: a claim still
  "claimed" past the timeout is a worker that died, and is reclaimable. See `_state_of` below,
  which reports that as `unconfirmed` rather than inventing either a success or a failure.
* There is **nothing to resume**. Neither operation is a multi-step saga with durable partial
  effects. A resume parse either writes a ResumeAnalysis or leaves `parse_status="failed"`; a
  placement-path generation either commits a path or commits nothing. A crash half way through
  leaves no half-finished thing that a worker would need to pick up -- only work that was not
  done, which the student redoes with one tap.
* The person who wants the answer is **holding the phone**. Nobody else is waiting on a resume
  parse. "Tell the student honestly that we cannot confirm it and let them retry" is a complete
  answer here in a way it would never be for somebody else's money.

So the trade is explicit: a queue would buy automatic resumption after a crash, at the cost of
a broker, a worker deployment, a second thing to monitor and a new class of failure -- in a
product that has no production environment at all yet. What we buy instead, for the price of
this module, is that an interrupted operation is always *knowable*: processing, completed,
failed, or unconfirmed, with no fifth state where the client waits forever.

If that trade ever stops holding -- work that must complete with no one watching, or an
operation with durable partial effects -- the honest fix is a durable queue, not a bigger
version of this. This docstring is where that decision is recorded, so the next person changing
it knows it was a decision.
"""

import datetime
import logging
from dataclasses import dataclass
from typing import Callable, Optional

from sqlalchemy.orm import Session, sessionmaker

from app.models.operation_claim import OperationClaim
from app.services import idempotency

logger = logging.getLogger(__name__)

#: The work is running now, or was running recently enough that it still might be.
STATE_PROCESSING = "processing"
#: It finished and produced a durable result; `result_id` names the row.
STATE_COMPLETED = "completed"
#: It ran and did not produce a result. A retry is a real retry.
STATE_FAILED = "failed"
#: We cannot say. The claim outlived `idempotency.CLAIM_TIMEOUT` without being settled, which
#: in practice means the process running it was killed. Deliberately NOT reported as a failure:
#: the work may well have completed and died before recording it, and telling a student their
#: resume failed to parse when it may have parsed is the kind of wrong that erodes trust in
#: everything else on the screen.
STATE_UNCONFIRMED = "unconfirmed"
#: This profile has never asked for this operation.
STATE_NONE = "none"

#: Said to the student, per state. Written here rather than in the client so the two cannot
#: drift, and so "unconfirmed" reads as the honest uncertainty it is rather than as an error.
_DETAIL = {
    STATE_PROCESSING: "Still working on this -- it usually takes a couple of minutes.",
    STATE_COMPLETED: "Finished.",
    STATE_FAILED: "That didn't finish. You can try again.",
    STATE_UNCONFIRMED: (
        "We lost track of this one and can't confirm whether it finished. "
        "Check below, and start it again if it isn't there."
    ),
    STATE_NONE: "Not started.",
}

#: States from which starting the operation again is the right move.
RETRYABLE_STATES = (STATE_FAILED, STATE_UNCONFIRMED, STATE_NONE)


def detail_for(state: str) -> str:
    """The sentence shown for a state, for the deferred operations that do not keep their
    progress in an OperationClaim -- a resume parse tracks itself on `Resume.parse_status`.
    Shared rather than re-written per caller so "unconfirmed" is phrased the same way wherever
    it surfaces; a student meeting the same situation twice should not meet two explanations."""
    return _DETAIL[state]


@dataclass(frozen=True)
class OperationStatus:
    """Everything a polling client needs, and nothing it doesn't.

    No progress percentage. The work is one AI call -- there is no measurable fraction of it
    done, and a number that climbs on a timer rather than on progress is a lie told smoothly.
    """

    operation: str
    state: str
    detail: str
    result_id: Optional[int]
    started_at: Optional[datetime.datetime]
    settled_at: Optional[datetime.datetime]

    @property
    def is_terminal(self) -> bool:
        """Whether a client can stop polling. `unconfirmed` is terminal: it will not resolve
        itself, because the process that would have resolved it is gone."""
        return self.state != STATE_PROCESSING


def background_session_factory(db: Session) -> Callable[[], Session]:
    """A session factory on the same engine this request is using.

    Deferred work runs after the response, when the request's own session is closed, so it
    needs one of its own. Bound to the request's engine rather than importing SessionLocal, so
    it always writes to whatever database the app is actually configured with -- and so the
    test suite, whose engine is deliberately not SessionLocal's, can observe the deferred write.

    This is `career_path.service.explanation_session_factory` generalised: that function
    established the pattern (and the reason for it) for the deferred skill-explanation pass, and
    now delegates here so there is one definition of "a session for work that outlives the
    request" rather than one per caller.
    """
    return sessionmaker(autocommit=False, autoflush=False, bind=db.get_bind())


def _state_of(record: Optional[OperationClaim], now: datetime.datetime) -> str:
    if record is None:
        return STATE_NONE
    if record.status == "succeeded":
        return STATE_COMPLETED
    if record.status == "failed":
        return STATE_FAILED
    if record.status == "abandoned":
        return STATE_UNCONFIRMED
    # Still "claimed". Whether that means "running" or "the worker died" is decided by exactly
    # the rule idempotency already uses to decide whether the row may be re-taken, so the state
    # a client is shown and the state the next request acts on can never disagree.
    if record.created_at < now - idempotency.CLAIM_TIMEOUT:
        return STATE_UNCONFIRMED
    return STATE_PROCESSING


def latest_status(db: Session, profile_id: int, operation: str) -> OperationStatus:
    """This profile's most recent attempt at `operation`.

    Keyed on profile and operation rather than on an idempotency key, deliberately: a client
    that has just been restarted knows which operation it started but may no longer hold the
    key it used, and "what is the state of my placement-path generation" has exactly one
    sensible answer per student. Ownership comes from `profile_id` being in the filter, the same
    way `idempotency._find_by_key` gets it -- there is no path by which one student reads
    another's operation.

    Read-only, including for a stale claim. Nothing here writes `abandoned` back: the read path
    stays read-only on purpose (see `idempotency._is_stale`, where doing otherwise made five
    concurrent duplicates fight over SQLite's single write lock), and the next request to claim
    this operation reconciles the row anyway.
    """
    record = (
        db.query(OperationClaim)
        .filter(OperationClaim.profile_id == profile_id, OperationClaim.operation == operation)
        .order_by(OperationClaim.created_at.desc(), OperationClaim.id.desc())
        .first()
    )
    now = datetime.datetime.utcnow()
    state = _state_of(record, now)
    return OperationStatus(
        operation=operation,
        state=state,
        detail=_DETAIL[state],
        # Only ever the id of a result that actually exists. A failed or abandoned claim has
        # result_id NULL in the table, and an unconfirmed one must not be given a row id it
        # cannot vouch for.
        result_id=record.result_id if (record is not None and state == STATE_COMPLETED) else None,
        started_at=record.created_at if record is not None else None,
        settled_at=record.completed_at if record is not None else None,
    )


def run_detached(
    *,
    operation: str,
    work: Callable[[Session], object],
    session_factory: Callable[[], Session],
) -> None:
    """Run `work` after the response, for work that records its own state.

    The sibling of `run_deferred`, for the case where an OperationClaim is the wrong place to
    track progress. A resume parse is that case: the claim for `resume.upload` is settled the
    moment the Resume row commits -- the upload *did* happen, and a replayed key must read that
    row back -- so the parse that follows is a second, later phase whose state belongs on
    `Resume.parse_status`, the column that already carries it and that
    `resume_service.parse_state_for` already interprets. Settling the upload's claim a second
    time for the parse would conflate two questions with different answers: "was my file
    accepted" and "has it been read yet".

    So nothing here touches a claim. Failures are logged and swallowed for the same reason as in
    `run_deferred` -- there is no response left to attach them to -- and an operation that dies
    without recording anything is caught by the staleness rule rather than by this function.
    """
    session = session_factory()
    try:
        work(session)
    except Exception:
        logger.exception("Deferred operation %s failed", operation)
    finally:
        session.close()


def run_deferred(
    *,
    claim_id: int,
    operation: str,
    result_kind: str,
    work: Callable[[Session], Optional[int]],
    session_factory: Callable[[], Session],
) -> None:
    """Run `work` after the response has been sent, and settle the claim either way.

    This is the function handed to `BackgroundTasks.add_task`, and the whole contract is in the
    `finally`-shaped guarantee it makes: the claim this task was given is *always* moved out of
    "claimed" before this returns. A background task that raised and left the claim in place
    would block the student's own retry for `CLAIM_TIMEOUT` -- fifteen minutes of a button that
    does nothing, caused by an error they never saw.

    `work` is handed a session of its own and returns the row id of what it produced (or None
    for an operation whose durable effect is not a single row). It must not be given the
    request's session: that is closed by the time this runs, and a detached instance read
    through it raises in a place no client is listening.

    Exceptions are logged and swallowed, never re-raised. There is no longer a response to
    attach them to, and a traceback escaping into the ASGI server's task group helps nobody; the
    student learns about it by polling and finding `failed`, which is the channel built for it.
    """
    session = session_factory()
    try:
        result_id = work(session)
    except Exception:
        # Deliberately broad: whatever went wrong, the claim must not stay claimed. `release`
        # rolls the session back first, so a half-applied transaction cannot take the release
        # with it.
        logger.exception("Deferred operation %s failed (claim_id=%s)", operation, claim_id)
        try:
            idempotency.release(session, claim_id)
        except Exception:
            # The database itself is unreachable. Nothing further can be recorded; the claim
            # ages out to `abandoned` via CLAIM_TIMEOUT, which is precisely the fallback that
            # exists for "we could not even write down that it broke".
            logger.exception("Could not release claim %s after failure", claim_id)
    else:
        try:
            idempotency.settle(session, claim_id, result_kind=result_kind, result_id=result_id)
        except Exception:
            logger.exception("Could not settle claim %s after success", claim_id)
    finally:
        session.close()
