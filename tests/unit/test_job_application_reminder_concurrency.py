"""M4 Phase 3: reminder completion/cancellation under real concurrency.

A device can fire "complete" from a notification action while the same student taps "cancel"
in the app, or a flaky network can deliver one request twice at once. The guarantee under
test: exactly one request moves the reminder out of its active state, and exactly one
reminder_* feed event is written for it -- never two, never zero.

Same fixture shape as tests/unit/test_job_application_duplicate_claim.py, for the reason that
file gives: a file-backed SQLite database (conftest's in-memory StaticPool would make two
sessions share one connection, so nothing would actually race), and PostgreSQL when
TEST_DATABASE_URL is set. SQLite serialises the two UPDATEs on its database-level write lock;
PostgreSQL blocks the second on the row lock and re-evaluates its WHERE after the first
commits. The conditional UPDATE in reminders._transition_from_active must pick one winner on
both. Named explicitly in .github/workflows/ci.yml's test-postgres job.
"""

import datetime
import os
import threading
from concurrent.futures import ThreadPoolExecutor

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import NullPool

from app.database.base import Base
from app.models.application_reminder import ApplicationReminder
from app.models.notification_event import NotificationEvent
from app.models.profile import StudentProfile
from app.models.user import User
from app.services.job_applications import reminders
from app.services.job_applications.exceptions import ReminderNotActiveError
from app.services.job_applications.service import create_job_application
from tests import db_safety

_TEST_DATABASE_URL = db_safety.resolve_test_database_url()


@pytest.fixture()
def engine(tmp_path):
    if _TEST_DATABASE_URL:
        eng = create_engine(
            _TEST_DATABASE_URL, poolclass=NullPool, connect_args={"options": "-c lock_timeout=15000"}
        )
        db_safety.drop_all_safely(eng)
    else:
        eng = create_engine(f"sqlite:///{tmp_path / 'reminder_concurrency.db'}", connect_args={"timeout": 30})
    Base.metadata.create_all(bind=eng)
    try:
        yield eng
    finally:
        if _TEST_DATABASE_URL:
            db_safety.drop_all_safely(eng)
        eng.dispose()


@pytest.fixture()
def sessions(engine):
    factory = sessionmaker(autocommit=False, autoflush=False, bind=engine)
    made = []

    def make():
        s = factory()
        made.append(s)
        return s

    try:
        yield make
    finally:
        for s in made:
            s.close()


def _reminder(sessions) -> tuple[int, int]:
    """A profile with one pending reminder; returns (profile_id, reminder_id)."""
    setup = sessions()
    user = User(email=f"r{os.urandom(4).hex()}@example.com", password_hash="x")
    setup.add(user)
    setup.commit()
    profile = StudentProfile(user_id=user.id)
    setup.add(profile)
    setup.commit()
    application = create_job_application(setup, profile.id, role_title="Backend Engineer", company_name="Acme")
    due = datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(days=1)
    created = reminders.create(
        setup, profile.id, application.id, kind="follow_up", title="Email the recruiter", notes=None, due_at=due
    )
    ids = (profile.id, created.id)
    setup.close()
    return ids


def _race(sessions, profile_id, reminder_id, operations):
    """Run every operation at once (a barrier releases them together); collect outcomes."""
    barrier = threading.Barrier(len(operations))
    results = []
    lock = threading.Lock()

    def attempt(operation):
        session = sessions()
        try:
            barrier.wait(timeout=10)
            read = operation(session, profile_id, reminder_id)
            outcome = ("ok", read.status)
        except ReminderNotActiveError:
            outcome = ("not_active", None)
        finally:
            session.close()
        with lock:
            results.append((operation.__name__, outcome))

    with ThreadPoolExecutor(max_workers=len(operations)) as pool:
        list(pool.map(attempt, operations))
    return results


def _events(sessions, profile_id, reminder_id) -> list[str]:
    verify = sessions()
    rows = (
        verify.query(NotificationEvent.kind)
        .filter(NotificationEvent.profile_id == profile_id, NotificationEvent.reference_id == reminder_id)
        .order_by(NotificationEvent.id)
        .all()
    )
    return [row[0] for row in rows]


def _status(sessions, reminder_id) -> str:
    verify = sessions()
    return verify.query(ApplicationReminder.status).filter(ApplicationReminder.id == reminder_id).scalar()


class TestConcurrentFinish:
    def test_simultaneous_completes_succeed_once_and_write_one_event(self, sessions):
        profile_id, reminder_id = _reminder(sessions)
        results = _race(sessions, profile_id, reminder_id, [reminders.complete] * 4)
        assert [outcome for _, outcome in results] == [("ok", "completed")] * 4
        assert _status(sessions, reminder_id) == "completed"
        assert _events(sessions, profile_id, reminder_id) == ["reminder_created", "reminder_completed"]

    def test_complete_racing_cancel_has_exactly_one_winner(self, sessions):
        profile_id, reminder_id = _reminder(sessions)
        results = dict(_race(sessions, profile_id, reminder_id, [reminders.complete, reminders.cancel]))
        winners = [name for name, outcome in results.items() if outcome[0] == "ok"]
        losers = [name for name, outcome in results.items() if outcome[0] == "not_active"]
        assert len(winners) == 1 and len(losers) == 1, results
        final = "completed" if winners == ["complete"] else "cancelled"
        assert _status(sessions, reminder_id) == final
        assert _events(sessions, profile_id, reminder_id) == ["reminder_created", f"reminder_{final}"]

    def test_simultaneous_cancels_succeed_once_and_write_one_event(self, sessions):
        profile_id, reminder_id = _reminder(sessions)
        results = _race(sessions, profile_id, reminder_id, [reminders.cancel] * 3)
        assert [outcome for _, outcome in results] == [("ok", "cancelled")] * 3
        assert _events(sessions, profile_id, reminder_id) == ["reminder_created", "reminder_cancelled"]
