"""Phase 1 section 3 / section 9: uq_job_application_active_per_listing under real
concurrency, not just a second sequential call.

Mirrors tests/unit/test_resume_slot_claims.py's fixture shape exactly, for the reason that
file gives at length: a file-backed SQLite database (not conftest's shared in-memory one,
whose StaticPool would make two "concurrent" sessions commit into each other's transaction) so
a race is a real race, and the same engine fixture against PostgreSQL when TEST_DATABASE_URL
is set -- SQLite serialises writers with one database-level lock, PostgreSQL arbitrates per
row, and a unique-constraint race is worth proving on both rather than trusting it
generalises. Named explicitly in .github/workflows/ci.yml's test-postgres job (Phase 1
section 9), not folded into a wider, unnamed tests/unit run.
"""

import os
import threading
from concurrent.futures import ThreadPoolExecutor

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import NullPool

from app.database.base import Base
from app.models.job_listing import JobListing
from app.models.profile import StudentProfile
from app.models.user import User
from app.services.job_applications.exceptions import DuplicateActiveApplicationError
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
        eng = create_engine(f"sqlite:///{tmp_path / 'job_application_duplicate.db'}", connect_args={"timeout": 30})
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


@pytest.fixture()
def db(sessions):
    return sessions()


def make_profile(db) -> StudentProfile:
    user = User(email=f"p{os.urandom(4).hex()}@example.com", password_hash="x")
    db.add(user)
    db.commit()
    db.refresh(user)
    profile = StudentProfile(user_id=user.id)
    db.add(profile)
    db.commit()
    db.refresh(profile)
    return profile


def make_listing(db) -> JobListing:
    listing = JobListing(provider="adzuna", provider_job_id=os.urandom(4).hex(), title="Data Analyst")
    db.add(listing)
    db.commit()
    db.refresh(listing)
    return listing


class TestSequentialDuplicateRejection:
    def test_a_second_sequential_create_against_the_same_listing_is_rejected(self, db, sessions):
        profile = make_profile(db)
        listing = make_listing(db)
        create_job_application(
            db, profile.id, role_title="Backend Engineer", company_name="Acme", job_listing_id=listing.id
        )
        second_session = sessions()
        with pytest.raises(DuplicateActiveApplicationError):
            create_job_application(
                second_session,
                profile.id,
                role_title="Backend Engineer",
                company_name="Acme",
                job_listing_id=listing.id,
            )

    def test_reapplying_after_withdrawal_is_allowed(self, db, sessions):
        from app.services.job_applications.service import transition_job_application_status

        profile = make_profile(db)
        listing = make_listing(db)
        first = create_job_application(
            db, profile.id, role_title="Backend Engineer", company_name="Acme",
            job_listing_id=listing.id, status="applied",
        )
        transition_job_application_status(db, profile.id, first.id, to_status="withdrawn")

        second_session = sessions()
        second = create_job_application(
            second_session,
            profile.id,
            role_title="Backend Engineer",
            company_name="Acme",
            job_listing_id=listing.id,
        )
        assert second.id != first.id


class TestConcurrentDuplicateClaim:
    def test_exactly_one_of_two_concurrent_creates_against_the_same_listing_wins(self, sessions, engine):
        """Two real threads, each its own session and its own connection, racing to create an
        application against the same (profile, listing). Exactly one must win; the other must
        see DuplicateActiveApplicationError, never a silent second active row and never an
        unrelated 500."""
        setup = sessions()
        profile = make_profile(setup)
        listing = make_listing(setup)
        profile_id, listing_id = profile.id, listing.id
        setup.close()

        barrier = threading.Barrier(2)
        results = []

        def attempt():
            session = sessions()
            try:
                barrier.wait(timeout=5)
                app_row = create_job_application(
                    session,
                    profile_id,
                    role_title="Backend Engineer",
                    company_name="Acme",
                    job_listing_id=listing_id,
                )
                results.append(("ok", app_row.id))
            except DuplicateActiveApplicationError as exc:
                results.append(("duplicate", exc.existing_application_id))
            finally:
                session.close()

        with ThreadPoolExecutor(max_workers=2) as pool:
            list(pool.map(lambda _: attempt(), range(2)))

        outcomes = [r[0] for r in results]
        assert outcomes.count("ok") == 1
        assert outcomes.count("duplicate") == 1

        verify = sessions()
        from app.models.job_application import JobApplication

        active = (
            verify.query(JobApplication)
            .filter(JobApplication.profile_id == profile_id, JobApplication.job_listing_id == listing_id)
            .all()
        )
        assert len(active) == 1
