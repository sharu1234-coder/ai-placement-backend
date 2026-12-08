"""PR #21 remediation, Finding A: a profile already holding more resumes than its configured
cap must stay refused for every slot number, not just the ones a legacy backfill numbered above
the cap.

Before this fix, `claim_resume_slot` only ever asked "is slot N (1..max) free" -- so a profile
the 11e05e7b72ac migration backfilled into slots 1..21 (because it already held 21 resumes
against today's cap of 20) could delete resume #1 (freeing slot 1, not slot 21) and upload again,
reaching 21 resumes a second time. `_has_overflow_claim` closes that: any claim numbered above
the cap means this profile is refused outright, before the ordinary per-slot loop ever runs.

`TestTheRealMigrationProducesOverflowClaims` exercises the actual backfill migration against raw
`resumes` rows inserted the way a pre-R1.4 production database would have gotten them -- not a
manually constructed ResumeSlotClaim -- so the fix is proven against what 11e05e7b72ac really
produces. The remaining classes build their overflow claim directly, the same way
test_resume_slot_claims.py's own fixtures build ordinary ones, because what they exercise is
claim_resume_slot's behavior given an overflow claim, not the migration itself.
"""

import os
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor

import pytest
from alembic.config import Config
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url
from sqlalchemy.orm import sessionmaker

from alembic import command
from app.core.config import settings
from app.models.resume_slot_claim import ResumeSlotClaim
from app.services.resume_slots import (
    ResumeLimitReached,
    claim_resume_slot,
    finalize_resume_slot,
    release_slot_for_resume,
)
from tests import db_safety

_TEST_DATABASE_URL = db_safety.resolve_test_database_url()
_BEFORE_BACKFILL_REVISION = "b2e7f14ac903"
_BACKFILL_REVISION = "11e05e7b72ac"
MAX_RESUMES = 20


def _alembic_config() -> Config:
    root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    config = Config()
    config.set_main_option("script_location", os.path.join(root, "alembic"))
    return config


@pytest.fixture()
def legacy_overcap_profile(tmp_path, monkeypatch):
    """A profile with 21 resumes, produced by running the real backfill migration over raw
    `resumes` rows inserted before it -- mirroring a production database that already held
    more resumes than today's cap of 20 when Phase R1.4 shipped.

    Yields `(session_factory, profile_id)`. Runs on SQLite by default; against the real
    PostgreSQL target when TEST_DATABASE_URL is set, so the migration itself is exercised on
    both engines this project supports.
    """
    admin = None
    name = None
    if _TEST_DATABASE_URL:
        base = make_url(_TEST_DATABASE_URL)
        name = f"resume_overflow_mig_{uuid.uuid4().hex[:8]}"
        admin = db_safety.make_engine(base.set(database="postgres"), isolation_level="AUTOCOMMIT")
        with admin.connect() as connection:
            connection.execute(text(f'CREATE DATABASE "{name}"'))
        url = db_safety.hidden(base.set(database=name).render_as_string(hide_password=False))
    else:
        url = f"sqlite:///{tmp_path / 'resume_overflow.db'}"

    monkeypatch.setattr(settings, "database_url", url)
    config = _alembic_config()
    command.upgrade(config, _BEFORE_BACKFILL_REVISION)

    engine = db_safety.make_engine(url)
    try:
        with engine.begin() as connection:
            connection.execute(
                text(
                    "INSERT INTO users (email, password_hash, created_at, is_active, token_version) "
                    "VALUES (:email, 'x', CURRENT_TIMESTAMP, :active, 0)"
                ),
                {"email": f"overflow-{uuid.uuid4().hex[:8]}@example.com", "active": True},
            )
            user_id = connection.execute(text("SELECT MAX(id) FROM users")).scalar()
            connection.execute(
                text("INSERT INTO student_profiles (user_id) VALUES (:user_id)"), {"user_id": user_id}
            )
            profile_id = connection.execute(text("SELECT MAX(id) FROM student_profiles")).scalar()
            # 21 resumes against a cap of 20 -- one genuinely over. Inserted in ascending id
            # order within one connection, which is what the migration's own
            # "ORDER BY profile_id, id" backfill then numbers 1..21.
            for i in range(21):
                connection.execute(
                    text(
                        "INSERT INTO resumes (profile_id, file_path, raw_text, parse_status, created_at) "
                        "VALUES (:profile_id, :file_path, 'dummy', 'completed', CURRENT_TIMESTAMP)"
                    ),
                    {"profile_id": profile_id, "file_path": f"resumes/legacy-{i}-{uuid.uuid4().hex[:8]}.pdf"},
                )
    finally:
        engine.dispose()

    # "head", not _BACKFILL_REVISION: every test below queries through the ORM model, which
    # describes the *current* schema (it now also has `pending_storage_key`, added by a later
    # migration for Finding B). What this fixture is proving is what the backfill itself wrote
    # into slot_number, which a later, unrelated column addition cannot change.
    command.upgrade(config, "head")

    engine = db_safety.make_engine(url, connect_args={"timeout": 30} if not _TEST_DATABASE_URL else {})
    factory = sessionmaker(autocommit=False, autoflush=False, bind=engine)
    made = []

    def make():
        s = factory()
        made.append(s)
        return s

    try:
        yield make, profile_id
    finally:
        for s in made:
            s.close()
        engine.dispose()
        if _TEST_DATABASE_URL:
            db_safety.drop_temp_database(admin, name)


def claims_for(db, profile_id: int) -> list[ResumeSlotClaim]:
    return (
        db.query(ResumeSlotClaim)
        .filter(ResumeSlotClaim.profile_id == profile_id)
        .order_by(ResumeSlotClaim.slot_number)
        .all()
    )


class TestTheRealMigrationProducesOverflowClaims:
    def test_the_backfill_numbers_every_existing_resume_including_past_the_cap(
        self, legacy_overcap_profile
    ):
        make, profile_id = legacy_overcap_profile
        db = make()

        claims = claims_for(db, profile_id)

        assert len(claims) == 21
        assert sorted(c.slot_number for c in claims) == list(range(1, 22))
        assert all(c.resume_id is not None for c in claims), "every backfilled claim names a resume"

    def test_an_upload_is_refused_outright_for_a_profile_the_migration_put_over_the_cap(
        self, legacy_overcap_profile
    ):
        """Finding A, reproduced against real migration output rather than a hand-built claim."""
        make, profile_id = legacy_overcap_profile
        db = make()

        with pytest.raises(ResumeLimitReached):
            claim_resume_slot(db, profile_id, max_resumes=MAX_RESUMES)
        # Refused outright: no 21st (now 22nd) claim was inserted alongside the backfilled 21.
        assert len(claims_for(db, profile_id)) == 21

    def test_deleting_the_lowest_numbered_resume_still_leaves_the_upload_refused(
        self, legacy_overcap_profile
    ):
        """The exact sequence Finding A reported: free slot 1 (not slot 21), then try to
        upload. Before the fix this succeeded, taking the profile back to 21 resumes."""
        make, profile_id = legacy_overcap_profile
        db = make()
        slot_one = next(c for c in claims_for(db, profile_id) if c.slot_number == 1)

        release_slot_for_resume(db, slot_one.resume_id)
        db.commit()
        assert len(claims_for(db, profile_id)) == 20, "slot 1 is free; slots 2..21 remain"

        with pytest.raises(ResumeLimitReached):
            claim_resume_slot(db, profile_id, max_resumes=MAX_RESUMES)
        assert len(claims_for(db, profile_id)) == 20, "still refused -- no new claim was inserted"

    def test_clearing_every_overflow_claim_returns_exactly_to_the_cap_and_stays_refused(
        self, legacy_overcap_profile
    ):
        """Deleting the one genuinely-over-cap resume (slot 21) brings the profile to exactly
        20/20 -- still at the cap, so still correctly refused, the same as any profile sitting
        at its limit. This is not a special overflow case; it is the ordinary at-cap check,
        exercised on what overflow removal actually leaves behind."""
        make, profile_id = legacy_overcap_profile
        db = make()
        slot_21 = next(c for c in claims_for(db, profile_id) if c.slot_number == 21)

        release_slot_for_resume(db, slot_21.resume_id)
        db.commit()
        remaining = claims_for(db, profile_id)
        assert len(remaining) == 20
        assert max(c.slot_number for c in remaining) == 20, "no claim above the cap remains"

        with pytest.raises(ResumeLimitReached):
            claim_resume_slot(db, profile_id, max_resumes=MAX_RESUMES)
        assert len(claims_for(db, profile_id)) == 20

    def test_one_more_legitimate_deletion_then_lets_a_new_upload_through(
        self, legacy_overcap_profile
    ):
        """Picking up from the 20/20 state above: once genuinely under the cap, a new upload
        succeeds, and the total never exceeds 20 again."""
        make, profile_id = legacy_overcap_profile
        db = make()
        for slot_number in (21, 1):
            claim = next(c for c in claims_for(db, profile_id) if c.slot_number == slot_number)
            release_slot_for_resume(db, claim.resume_id)
            db.commit()
        assert len(claims_for(db, profile_id)) == 19

        claim_id = claim_resume_slot(db, profile_id, max_resumes=MAX_RESUMES)
        assert claim_id is not None
        after = claims_for(db, profile_id)
        assert len(after) == 20
        assert sum(1 for c in after if c.resume_id is None) == 1, "exactly the new, unfinalized claim"


class TestConcurrentUploadsCannotExploitFreedLowSlotsWhileOverflowRemains:
    @pytest.fixture()
    def engine(self, tmp_path):
        if _TEST_DATABASE_URL:
            from sqlalchemy.pool import NullPool

            eng = create_engine(
                _TEST_DATABASE_URL,
                poolclass=NullPool,
                connect_args={"options": "-c lock_timeout=15000"},
            )
            db_safety.drop_all_safely(eng)
        else:
            eng = create_engine(
                f"sqlite:///{tmp_path / 'resume_overflow_concurrency.db'}",
                connect_args={"timeout": 30},
            )
        from app.database.base import Base

        Base.metadata.create_all(bind=eng)
        try:
            yield eng
        finally:
            if _TEST_DATABASE_URL:
                db_safety.drop_all_safely(eng)
            eng.dispose()

    @pytest.fixture()
    def sessions(self, engine):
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

    def _make_profile(self, db) -> int:
        from app.models.profile import StudentProfile
        from app.models.user import User

        user = User(email=f"p{uuid.uuid4().hex[:8]}@example.com", password_hash="x")
        db.add(user)
        db.commit()
        profile = StudentProfile(user_id=user.id)
        db.add(profile)
        db.commit()
        return profile.id

    def _make_resume(self, db, profile_id: int):
        from app.models.resume import Resume

        resume = Resume(
            profile_id=profile_id,
            file_path=f"resumes/{uuid.uuid4().hex[:8]}.pdf",
            raw_text="dummy",
            parse_status="completed",
        )
        db.add(resume)
        db.commit()
        db.refresh(resume)
        return resume

    def test_ten_concurrent_uploads_against_a_profile_with_one_free_low_slot_and_an_overflow_claim_all_lose(
        self, sessions
    ):
        """One low-numbered slot is free (an earlier deletion), one overflow claim above the
        cap remains. Before the fix, up to 10 of these could have raced into that single free
        slot (one winning the unique-constraint race, the rest correctly losing it) -- but the
        fix must refuse every single one outright, because the profile is over its cap
        regardless of which numbered slots happen to be free."""
        setup = sessions()
        profile_id = self._make_profile(setup)
        for _slot_number in range(1, MAX_RESUMES + 2):  # 1..21: a full, over-cap profile
            resume = self._make_resume(setup, profile_id)
            claim_id = claim_resume_slot(setup, profile_id, max_resumes=MAX_RESUMES + 1)
            finalize_resume_slot(setup, claim_id, resume.id)
        # Free slot 1 specifically, leaving slot 21 (the overflow claim) in place.
        slot_one = next(
            c for c in claims_for(setup, profile_id) if c.slot_number == 1
        )
        release_slot_for_resume(setup, slot_one.resume_id)
        setup.commit()
        assert len(claims_for(setup, profile_id)) == MAX_RESUMES  # 20 left, including slot 21

        started = threading.Barrier(10, timeout=60)

        def attempt():
            own = sessions()
            started.wait()
            try:
                claim_id = claim_resume_slot(own, profile_id, max_resumes=MAX_RESUMES)
                return ("claimed", claim_id)
            except ResumeLimitReached:
                return ("refused", None)

        with ThreadPoolExecutor(max_workers=10) as pool:
            results = [f.result(timeout=60) for f in [pool.submit(attempt) for _ in range(10)]]

        assert all(outcome == "refused" for outcome, _ in results), (
            f"every attempt must be refused while an overflow claim remains, got: {results}"
        )
        verify = sessions()
        assert len(claims_for(verify, profile_id)) == MAX_RESUMES, (
            "no attempt may have claimed the freed low slot"
        )
