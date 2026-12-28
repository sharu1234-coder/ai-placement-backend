"""M5.3 -- deferred AI work: the state machine, and what it says when the worker dies.

The point of these tests is the failure path, not the happy one. Moving a three-minute AI call
off the request is easy; the thing that makes it *safe* is that an operation can never end up in
a fifth state where the client polls forever. So what is asserted here is mostly:

  * A claim is always moved out of "claimed" -- on success, on failure, and when the work raised
    something nobody anticipated. A background task that left a claim behind would block the
    student's own retry for CLAIM_TIMEOUT: fifteen minutes of a button that does nothing,
    caused by an error they never saw.
  * A dead worker reads as `unconfirmed`, never as `failed` and never as `processing`. Telling
    a student their resume failed to parse when it may well have parsed is a specific kind of
    wrong, and so is leaving them watching a spinner that nothing will ever update.
  * The staleness rule the *client* is shown is the same rule the next request acts on. Two
    timeouts that could drift apart would mean the screen and the server disagreeing about
    whether a retry is allowed.
  * One student cannot read another's operation.
"""

import datetime

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.database.base import Base
from app.models.operation_claim import OperationClaim
from app.services import async_operations, idempotency

PROFILE_ID = 1
OTHER_PROFILE_ID = 2
OPERATION = "placement_path.generate"


@pytest.fixture()
def db():
    engine = create_engine(
        "sqlite:///:memory:", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    Base.metadata.create_all(bind=engine)
    session = sessionmaker(bind=engine)()
    yield session
    session.close()


def _claim(db, *, status="claimed", age=datetime.timedelta(0), profile_id=PROFILE_ID,
           operation=OPERATION, result_id=None, key=None):
    """A claim row at an arbitrary age, which is the only way to test a timeout without
    sleeping for it."""
    created = datetime.datetime.utcnow() - age
    record = OperationClaim(
        profile_id=profile_id,
        operation=operation,
        idempotency_key=key or f"k{profile_id}{operation}{status}{age.total_seconds()}",
        # The fingerprint the app itself would write for this operation with no parameters, not
        # a placeholder. `idempotency.claim` compares it and rejects a mismatch as "same key,
        # different request" -- so a row with a made-up fingerprint is not a row this system can
        # ever produce, and a test built on one would be testing a state that cannot occur.
        request_fingerprint=idempotency.fingerprint(operation, {}),
        status=status,
        result_id=result_id,
        result_kind="placement_path" if result_id is not None else None,
        created_at=created,
        updated_at=created,
        completed_at=created if status == "succeeded" else None,
    )
    db.add(record)
    db.commit()
    db.refresh(record)
    return record


class TestStatusReporting:
    def test_an_operation_never_asked_for_is_none(self, db):
        status = async_operations.latest_status(db, PROFILE_ID, OPERATION)
        assert status.state == async_operations.STATE_NONE
        assert status.result_id is None
        assert status.started_at is None

    def test_a_fresh_claim_is_processing(self, db):
        _claim(db)
        assert async_operations.latest_status(db, PROFILE_ID, OPERATION).state == (
            async_operations.STATE_PROCESSING
        )

    def test_a_succeeded_claim_is_completed_and_names_its_result(self, db):
        _claim(db, status="succeeded", result_id=77)
        status = async_operations.latest_status(db, PROFILE_ID, OPERATION)
        assert status.state == async_operations.STATE_COMPLETED
        assert status.result_id == 77
        assert status.settled_at is not None

    def test_a_failed_claim_is_failed(self, db):
        _claim(db, status="failed")
        assert async_operations.latest_status(db, PROFILE_ID, OPERATION).state == (
            async_operations.STATE_FAILED
        )

    def test_an_abandoned_claim_is_unconfirmed(self, db):
        _claim(db, status="abandoned")
        assert async_operations.latest_status(db, PROFILE_ID, OPERATION).state == (
            async_operations.STATE_UNCONFIRMED
        )

    def test_a_claim_that_outlived_the_timeout_is_unconfirmed_not_processing(self, db):
        """The whole reason this module exists. A worker killed mid-generation leaves the row
        exactly as it was; without this rule the client polls a "processing" that will never
        change, forever."""
        _claim(db, age=idempotency.CLAIM_TIMEOUT + datetime.timedelta(minutes=1))
        assert async_operations.latest_status(db, PROFILE_ID, OPERATION).state == (
            async_operations.STATE_UNCONFIRMED
        )

    def test_a_dead_worker_is_never_reported_as_a_failure(self, db):
        """`unconfirmed` and `failed` are different claims about the world. The work may have
        finished and died before recording it, so saying it failed asserts something we do not
        know -- and the student would re-run a generation they already paid for."""
        _claim(db, age=idempotency.CLAIM_TIMEOUT + datetime.timedelta(hours=5))
        status = async_operations.latest_status(db, PROFILE_ID, OPERATION)
        assert status.state != async_operations.STATE_FAILED
        assert status.state == async_operations.STATE_UNCONFIRMED

    def test_the_timeout_shown_is_the_timeout_acted_on(self, db):
        """A claim one second inside the window is still processing. If this module kept its own
        timeout, the screen could offer a retry that the next request would refuse as a
        duplicate, or refuse one the server would have allowed."""
        _claim(db, age=idempotency.CLAIM_TIMEOUT - datetime.timedelta(seconds=1))
        assert async_operations.latest_status(db, PROFILE_ID, OPERATION).state == (
            async_operations.STATE_PROCESSING
        )

    def test_an_unfinished_operation_never_offers_a_result_id(self, db):
        """A stale claim can carry a stale result_id from an earlier settled run of the same
        row. Handing that to a client would point it at a result this attempt did not produce."""
        _claim(db, age=idempotency.CLAIM_TIMEOUT * 2, result_id=99)
        assert async_operations.latest_status(db, PROFILE_ID, OPERATION).result_id is None

    def test_the_most_recent_attempt_is_the_one_reported(self, db):
        _claim(db, status="failed", age=datetime.timedelta(hours=2), key="old")
        _claim(db, status="succeeded", result_id=5, key="new")
        status = async_operations.latest_status(db, PROFILE_ID, OPERATION)
        assert status.state == async_operations.STATE_COMPLETED
        assert status.result_id == 5

    def test_one_student_cannot_read_anothers_operation(self, db):
        _claim(db, profile_id=OTHER_PROFILE_ID, status="succeeded", result_id=42)
        status = async_operations.latest_status(db, PROFILE_ID, OPERATION)
        assert status.state == async_operations.STATE_NONE
        assert status.result_id is None

    def test_operations_do_not_bleed_into_each_other(self, db):
        _claim(db, operation="resume.upload", status="succeeded", result_id=3)
        assert async_operations.latest_status(db, PROFILE_ID, OPERATION).state == (
            async_operations.STATE_NONE
        )

    def test_only_processing_is_non_terminal(self, db):
        """A client stops polling on anything else -- including `unconfirmed`, which will not
        resolve itself because whatever would have resolved it is gone."""
        for status_value, terminal in (
            ("claimed", False),
            ("succeeded", True),
            ("failed", True),
            ("abandoned", True),
        ):
            db.query(OperationClaim).delete()
            db.commit()
            _claim(db, status=status_value)
            assert async_operations.latest_status(db, PROFILE_ID, OPERATION).is_terminal is terminal

    def test_every_state_has_something_to_say_to_the_student(self):
        for state in (
            async_operations.STATE_PROCESSING,
            async_operations.STATE_COMPLETED,
            async_operations.STATE_FAILED,
            async_operations.STATE_UNCONFIRMED,
            async_operations.STATE_NONE,
        ):
            assert async_operations.detail_for(state).strip()


class TestTheClaimIsAlwaysSettled:
    """A background task owns a claim nobody else will clean up before CLAIM_TIMEOUT."""

    def test_success_settles_the_claim_against_its_result(self, db):
        record = _claim(db)
        async_operations.run_deferred(
            claim_id=record.id,
            operation=OPERATION,
            result_kind="placement_path",
            work=lambda session: 123,
            session_factory=async_operations.background_session_factory(db),
        )
        db.expire_all()
        settled = db.get(OperationClaim, record.id)
        assert settled.status == "succeeded"
        assert settled.result_id == 123
        assert settled.completed_at is not None

    def test_failure_releases_the_claim_so_a_retry_is_allowed(self, db):
        """The recovery property. Without the release, the student's next tap is refused as a
        duplicate of an operation that already died."""
        record = _claim(db)

        def explode(session):
            raise RuntimeError("the provider fell over")

        async_operations.run_deferred(
            claim_id=record.id,
            operation=OPERATION,
            result_kind="placement_path",
            work=explode,
            session_factory=async_operations.background_session_factory(db),
        )
        db.expire_all()
        released = db.get(OperationClaim, record.id)
        assert released.status == "failed"
        assert released.result_id is None

    def test_a_released_claim_really_can_be_retaken(self, db):
        """The recovery property, end to end through idempotency's own front door.

        The row is taken, lost to a dying worker, and taken again entirely through `claim` --
        no hand-built fixture row anywhere -- so this proves the retry is *permitted* rather
        than merely that a column changed. Re-taking the same row id also pins the behaviour
        that one logical operation stays one row instead of accumulating one per attempt.
        """
        first = idempotency.claim(
            db, PROFILE_ID, operation=OPERATION, idempotency_key="retry-me", params={}
        )
        assert first.is_replay is False

        async_operations.run_deferred(
            claim_id=first.claim_id,
            operation=OPERATION,
            result_kind="placement_path",
            work=lambda session: (_ for _ in ()).throw(RuntimeError("boom")),
            session_factory=async_operations.background_session_factory(db),
        )
        # The release landed through a different session, so this one is still holding the row
        # as it was before.
        db.expire_all()

        second = idempotency.claim(
            db, PROFILE_ID, operation=OPERATION, idempotency_key="retry-me", params={}
        )
        assert second.is_replay is False
        assert second.claim_id == first.claim_id

    def test_a_failing_background_task_never_raises(self, db):
        """There is no response left to attach an exception to, and one escaping into the ASGI
        server's task group helps nobody."""
        record = _claim(db)
        async_operations.run_deferred(
            claim_id=record.id,
            operation=OPERATION,
            result_kind="placement_path",
            work=lambda session: (_ for _ in ()).throw(ValueError("nope")),
            session_factory=async_operations.background_session_factory(db),
        )  # must not raise

    def test_work_that_produced_no_row_still_settles(self, db):
        record = _claim(db)
        async_operations.run_deferred(
            claim_id=record.id,
            operation=OPERATION,
            result_kind="placement_path",
            work=lambda session: None,
            session_factory=async_operations.background_session_factory(db),
        )
        db.expire_all()
        assert db.get(OperationClaim, record.id).status == "succeeded"

    def test_the_work_gets_a_session_of_its_own(self, db):
        """Not the request's. By the time a background task runs, FastAPI has already closed the
        request's session, so work handed that one would fail where no client is listening."""
        seen = {}

        def record_session(session):
            seen["session"] = session
            return None

        record = _claim(db)
        async_operations.run_deferred(
            claim_id=record.id,
            operation=OPERATION,
            result_kind="placement_path",
            work=record_session,
            session_factory=async_operations.background_session_factory(db),
        )
        assert seen["session"] is not db


class TestDetachedWork:
    """Work whose state lives on its own row rather than on a claim -- the resume parse."""

    def test_it_runs_the_work(self, db):
        ran = []
        async_operations.run_detached(
            operation="resume.parse",
            work=lambda session: ran.append(session),
            session_factory=async_operations.background_session_factory(db),
        )
        assert len(ran) == 1

    def test_a_failure_is_swallowed_not_raised(self, db):
        async_operations.run_detached(
            operation="resume.parse",
            work=lambda session: (_ for _ in ()).throw(RuntimeError("provider down")),
            session_factory=async_operations.background_session_factory(db),
        )  # must not raise

    def test_it_touches_no_claim(self, db):
        """The upload's claim is already settled against the Resume row. Settling it again for
        the parse would conflate "was my file accepted" with "has it been read yet"."""
        record = _claim(db, operation="resume.upload", status="succeeded", result_id=8)
        async_operations.run_detached(
            operation="resume.parse",
            work=lambda session: (_ for _ in ()).throw(RuntimeError("boom")),
            session_factory=async_operations.background_session_factory(db),
        )
        db.expire_all()
        unchanged = db.get(OperationClaim, record.id)
        assert unchanged.status == "succeeded"
        assert unchanged.result_id == 8
