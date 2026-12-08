"""Phase R1.4: the per-profile resume cap, and specifically that it holds under concurrency.

Mirrors tests/unit/test_business_claim.py's fixture shape exactly, for the same reason that
file gives at length: a file-backed SQLite database (not conftest's shared in-memory one, whose
StaticPool would make two "concurrent" sessions commit into each other's transaction) so a race
is a real race, and the same engine fixture against PostgreSQL when TEST_DATABASE_URL is set --
SQLite serialises writers with one database-level lock, PostgreSQL arbitrates per row, and a
unique-constraint race is worth proving on both rather than trusting it generalises.
"""

import os
import threading
from concurrent.futures import ThreadPoolExecutor

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import NullPool

from app.database.base import Base
from app.models.profile import StudentProfile
from app.models.resume import Resume
from app.models.resume_slot_claim import ResumeSlotClaim
from app.models.user import User
from app.services.resume_slots import (
    ResumeLimitReached,
    claim_resume_slot,
    finalize_resume_slot,
    release_resume_slot,
    release_slot_for_resume,
)
from tests import db_safety

_TEST_DATABASE_URL = db_safety.resolve_test_database_url()

MAX_RESUMES = 3


@pytest.fixture()
def engine(tmp_path):
    if _TEST_DATABASE_URL:
        eng = create_engine(
            _TEST_DATABASE_URL, poolclass=NullPool, connect_args={"options": "-c lock_timeout=15000"}
        )
        db_safety.drop_all_safely(eng)
    else:
        eng = create_engine(f"sqlite:///{tmp_path / 'resume_slots.db'}", connect_args={"timeout": 30})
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


def make_resume(db, profile_id: int) -> Resume:
    resume = Resume(
        profile_id=profile_id,
        file_path=f"resumes/{os.urandom(4).hex()}.pdf",
        raw_text="dummy",
        parse_status="completed",
    )
    db.add(resume)
    db.commit()
    db.refresh(resume)
    return resume


def claims_for(db, profile_id: int) -> list[ResumeSlotClaim]:
    return (
        db.query(ResumeSlotClaim)
        .filter(ResumeSlotClaim.profile_id == profile_id)
        .order_by(ResumeSlotClaim.slot_number)
        .all()
    )


def upload_one(db, profile_id: int, max_resumes: int = MAX_RESUMES) -> int:
    """The full claim -> create resume -> finalize sequence a real upload performs."""
    claim_id = claim_resume_slot(db, profile_id, max_resumes=max_resumes)
    resume = make_resume(db, profile_id)
    finalize_resume_slot(db, claim_id, resume.id)
    return resume.id


class TestBelowAtAndOverTheLimit:
    def test_uploads_below_the_limit_all_succeed(self, db):
        profile = make_profile(db)
        for _ in range(MAX_RESUMES - 1):
            upload_one(db, profile.id)
        assert len(claims_for(db, profile.id)) == MAX_RESUMES - 1

    def test_the_upload_that_reaches_the_limit_succeeds(self, db):
        profile = make_profile(db)
        for _ in range(MAX_RESUMES):
            upload_one(db, profile.id)
        claims = claims_for(db, profile.id)
        assert len(claims) == MAX_RESUMES
        assert sorted(c.slot_number for c in claims) == list(range(1, MAX_RESUMES + 1))

    def test_one_upload_over_the_limit_is_refused(self, db):
        profile = make_profile(db)
        for _ in range(MAX_RESUMES):
            upload_one(db, profile.id)
        with pytest.raises(ResumeLimitReached):
            claim_resume_slot(db, profile.id, max_resumes=MAX_RESUMES)
        # Refused, not partially applied: still exactly MAX_RESUMES claims, no stray row.
        assert len(claims_for(db, profile.id)) == MAX_RESUMES


class TestProfilesAreIsolated:
    def test_different_profiles_do_not_share_or_block_each_others_limit(self, db):
        """Also the whole of what stops an upload from bypassing another student's limit:
        profile_id always comes from the server-resolved profile of the authenticated caller
        (app.api.deps.get_or_create_profile), never from client input, so there is no path by
        which a request could even attempt to claim a slot under a profile_id it does not own.
        What's left to prove at this layer is that the limit itself is scoped correctly."""
        profile_a = make_profile(db)
        profile_b = make_profile(db)
        for _ in range(MAX_RESUMES):
            upload_one(db, profile_a.id)

        with pytest.raises(ResumeLimitReached):
            claim_resume_slot(db, profile_a.id, max_resumes=MAX_RESUMES)

        # profile_b, having uploaded nothing, is completely unaffected.
        upload_one(db, profile_b.id)
        assert len(claims_for(db, profile_b.id)) == 1


class TestFailureAndRetryDoNotLeakOrDoubleSpendSlots:
    def test_a_released_claim_frees_its_slot_for_the_next_attempt(self, db):
        """Models a failed upload attempt (parsing/storage raised after the slot was
        claimed): release_resume_slot must hand the slot back rather than burn it."""
        profile = make_profile(db)
        claim_id = claim_resume_slot(db, profile.id, max_resumes=1)
        release_resume_slot(db, claim_id)

        assert claims_for(db, profile.id) == []
        # The freed slot_number is claimable again, not permanently retired.
        upload_one(db, profile.id, max_resumes=1)
        assert len(claims_for(db, profile.id)) == 1

    def test_releasing_a_finalized_claim_is_refused(self, db):
        """Defensive guard: release_resume_slot must never delete a claim that already
        names a real resume -- the resume_id IS NULL filter in its DELETE is what this
        proves actually does something, not just defensive-looking dead code."""
        profile = make_profile(db)
        resume_id = upload_one(db, profile.id)
        claim = claims_for(db, profile.id)[0]

        release_resume_slot(db, claim.id)

        surviving = claims_for(db, profile.id)
        assert len(surviving) == 1
        assert surviving[0].resume_id == resume_id

    def test_an_idempotent_replay_never_calls_claim_a_second_time(self, db):
        """The real protection against a retry consuming an extra slot lives one layer up,
        in app.services.idempotency: a true replay (same Idempotency-Key, same body digest)
        is answered from the first attempt's stored result without perform() -- and
        therefore without claim_resume_slot -- running again at all. This test documents
        that division of responsibility by proving the slot layer itself does the obviously
        correct, narrower thing it actually owns: calling claim twice for what the upload
        route would treat as two independent attempts spends two slots, because distinguishing
        a replay from a deliberate second upload is the idempotency layer's job, not this
        one's."""
        profile = make_profile(db)
        upload_one(db, profile.id, max_resumes=MAX_RESUMES)
        upload_one(db, profile.id, max_resumes=MAX_RESUMES)
        assert len(claims_for(db, profile.id)) == 2


class TestDeletionReleasesCapacity:
    def test_deleting_a_resume_frees_its_slot_for_another_upload(self, db):
        profile = make_profile(db)
        for _ in range(MAX_RESUMES):
            upload_one(db, profile.id)
        with pytest.raises(ResumeLimitReached):
            claim_resume_slot(db, profile.id, max_resumes=MAX_RESUMES)

        to_delete = claims_for(db, profile.id)[0]
        deleted_resume_id = to_delete.resume_id
        # Mirrors resume_service.delete_resume's own ordering: release the slot alongside the
        # other FK clean-up, in the same transaction as deleting the Resume row itself, and
        # only ever after the file's erasure would already have been proven.
        release_slot_for_resume(db, deleted_resume_id)
        db.query(Resume).filter(Resume.id == deleted_resume_id).delete()
        db.commit()

        assert len(claims_for(db, profile.id)) == MAX_RESUMES - 1
        upload_one(db, profile.id)
        assert len(claims_for(db, profile.id)) == MAX_RESUMES


class TestConcurrency:
    def test_concurrent_uploads_racing_for_the_final_slot_never_exceed_the_cap(self, sessions):
        """Ten requests, one slot left. Exactly one must win; the other nine must be
        refused -- never eleven claims, never zero.

        `profile_id` is captured as a plain int once, in this (the main) thread, right after
        `make_profile` returns. Every worker below uses only that int, never the `profile` ORM
        object itself: `profile` stays attached to `setup`'s session, and `setup.commit()` in
        the loop above expires it (SQLAlchemy's default `expire_on_commit=True`), so a later
        `profile.id` read -- from inside a worker thread, which is where the previous version
        of this test read it -- reloads it by issuing a SELECT over `setup`'s own connection.
        Ten threads doing that at once against one SQLite connection is a data race, not a
        business-logic race, and it surfaced as `sqlite3.InterfaceError: bad parameter or other
        API misuse` rather than as a wrong claim count. A plain int has no session to expire
        from and nothing to refresh, so there is no query left for the threads to race on."""
        setup = sessions()
        profile = make_profile(setup)
        profile_id = profile.id
        for _ in range(MAX_RESUMES - 1):
            upload_one(setup, profile_id)
        # Exactly one slot remains.

        started = threading.Barrier(10, timeout=60)

        def attempt():
            own = sessions()
            started.wait()
            try:
                claim_id = claim_resume_slot(own, profile_id, max_resumes=MAX_RESUMES)
                return ("claimed", claim_id)
            except ResumeLimitReached:
                return ("refused", None)
            finally:
                own.close()

        with ThreadPoolExecutor(max_workers=10) as pool:
            results = [f.result(timeout=60) for f in [pool.submit(attempt) for _ in range(10)]]

        claimed = [r for r in results if r[0] == "claimed"]
        refused = [r for r in results if r[0] == "refused"]
        assert len(claimed) == 1, f"expected exactly 1 winner, got {len(claimed)}: {results}"
        assert len(refused) == 9

        verify = sessions()
        assert len(claims_for(verify, profile_id)) == MAX_RESUMES

    def test_concurrent_uploads_well_under_the_cap_all_succeed(self, sessions):
        """The race itself must not manufacture spurious refusals for requests that would
        have fit comfortably -- five concurrent attempts against a cap of 10 must all win.

        Same `profile_id`-as-plain-int discipline as the test above, for the same reason: this
        test did not fail in CI, but it reads the same shared, expired-after-commit `profile`
        ORM attribute from inside worker threads, which is exactly the pattern that failure
        exposed -- CI simply never happened to schedule the threads such that two reloads
        landed on the connection at once. A latent race that has not fired yet is still the
        race to fix."""
        setup = sessions()
        profile = make_profile(setup)
        profile_id = profile.id
        started = threading.Barrier(5, timeout=60)

        def attempt():
            own = sessions()
            started.wait()
            try:
                return claim_resume_slot(own, profile_id, max_resumes=10)
            finally:
                own.close()

        with ThreadPoolExecutor(max_workers=5) as pool:
            claim_ids = [f.result(timeout=60) for f in [pool.submit(attempt) for _ in range(5)]]

        assert len(set(claim_ids)) == 5
        verify = sessions()
        assert len(claims_for(verify, profile_id)) == 5
