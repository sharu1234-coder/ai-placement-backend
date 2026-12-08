"""PR #21 remediation, Finding B: an uploaded object and the Resume row meant to point at it
must land together or not at all.

Before this fix, `process_resume_upload` wrote the object to storage, then committed the Resume
row, then committed the claim-to-resume link as a THIRD, separate transaction. A crash or a
database failure in either gap after the object was saved left either:

* a real object in storage with no Resume row ever pointing at it (the gap
  tests/unit/test_resume_storage_identity.py::TestTheFileIsStoredButTheDatabaseFails pinned and
  explicitly called "the known gap"), or
* a real Resume row whose claim was never linked, permanently costing the profile a slot,
  because `release_slot_for_resume` looks a claim up *by* resume_id and would never find it.

The fix: `mark_slot_pending_upload` durably records the storage key the moment the object is
saved (before the Resume row is even built), and the Resume insert and the claim-to-resume link
now land in ONE commit (`finalize_resume_slot_in_transaction` + `db.commit()`). Any failure from
that point on is caught by `_cleanup_after_storage_failure`, which erases the object via the
same version-aware `storage.erase()` contract `delete_resume` already relies on, and only
releases the slot once that erasure is actually confirmed.

These tests inject failures at each of the boundaries the remediation brief asked for and prove
what survives: no orphaned object, no permanently-stuck claim, and -- when erasure itself cannot
be confirmed -- no slot released and no pretence that cleanup succeeded.
"""

import uuid
from pathlib import Path

import pytest
from sqlalchemy import create_engine, delete, event
from sqlalchemy.orm import sessionmaker

from app.ai.provider import AIProvider
from app.ai.schemas.resume import ParsedResume
from app.core.config import settings
from app.database.base import Base
from app.models.profile import StudentProfile
from app.models.resume import Resume
from app.models.resume_slot_claim import ResumeSlotClaim
from app.models.user import User
from app.services import account_service, deletion_outbox, resume_service
from app.services.resume_slots import (
    ResumeSlotLinkError,
    claim_resume_slot,
    finalize_resume_slot_in_transaction,
    mark_slot_pending_upload,
)
from app.storage.local_provider import LocalStorageProvider
from app.storage.provider import StorageError
from tests.fixtures.pdf_helpers import make_pdf_with_text

PARSED = ParsedResume(
    skills=["Python"],
    education=[],
    experience=[],
    projects=[],
    certifications=[],
    ats_score=70.0,
    weak_sections=[],
    extraction_confidence=0.8,
)


class StubAI(AIProvider):
    def generate_structured(self, prompt, schema):
        return PARSED

    def generate_text(self, prompt):  # pragma: no cover - not reached
        return ""


@pytest.fixture()
def db(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'upload_atomicity.db'}")

    @event.listens_for(engine, "connect")
    def _enforce_foreign_keys(dbapi_connection, _record):
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()

    Base.metadata.create_all(bind=engine)
    session = sessionmaker(autocommit=False, autoflush=False, bind=engine)()
    try:
        yield session
    finally:
        session.close()
        engine.dispose()


@pytest.fixture()
def local_storage(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "upload_dir", str(tmp_path / "uploads"))
    monkeypatch.setattr(settings, "storage_provider", "local")
    return LocalStorageProvider()


def make_profile(db) -> int:
    user = User(email=f"{uuid.uuid4().hex}@example.com", password_hash="x")
    db.add(user)
    db.commit()
    profile = StudentProfile(user_id=user.id)
    db.add(profile)
    db.commit()
    return profile.id


def upload(db, profile_id, storage, text="Python SQL") -> int:
    created = resume_service.process_resume_upload(
        db, profile_id, "cv.pdf", make_pdf_with_text(text), StubAI(), storage
    )
    return created.id


def claims_for(db, profile_id: int) -> list[ResumeSlotClaim]:
    return db.query(ResumeSlotClaim).filter(ResumeSlotClaim.profile_id == profile_id).all()


class TestFailuresBeforeAnyObjectExistsReleaseThePlainWay:
    """Unchanged from before the remediation: nothing was ever written to storage, so handing
    the slot back is a plain delete. Pinned here so the remediation's restructuring of
    process_resume_upload is proven not to have disturbed this path."""

    def test_a_parsing_failure_releases_the_slot_and_saves_nothing(self, db, local_storage, monkeypatch):
        profile_id = make_profile(db)
        monkeypatch.setattr(settings, "resume_max_pdf_pages", 100)

        with pytest.raises(resume_service.ResumeProcessingError):
            resume_service.process_resume_upload(
                db, profile_id, "bad.pdf", b"%PDF-not a real pdf", StubAI(), local_storage
            )

        assert claims_for(db, profile_id) == []
        assert db.query(Resume).count() == 0

    def test_a_storage_save_failure_releases_the_slot_and_saves_nothing(self, db, local_storage, monkeypatch):
        profile_id = make_profile(db)

        def explode(key, data):
            raise OSError("disk full")

        monkeypatch.setattr(local_storage, "save", explode)

        with pytest.raises(OSError):
            upload(db, profile_id, local_storage)

        assert claims_for(db, profile_id) == []
        assert db.query(Resume).count() == 0


class TestFailuresAfterTheObjectIsSavedAreCleanedUpRatherThanOrphaned:
    """The core of the fix: once `_save_upload` has returned, every one of these failures used
    to risk leaving the object behind with nothing pointing at it, or the claim permanently
    stuck. Each of these now erases the object and frees the slot instead."""

    def test_a_failure_recording_the_pending_upload_still_erases_the_object_and_frees_the_slot(
        self, db, local_storage, monkeypatch
    ):
        """mark_slot_pending_upload's own commit -- the very first durability checkpoint after
        the object is saved -- fails. This is the exact scenario
        test_resume_storage_identity.py::test_the_object_is_orphaned_and_that_is_the_known_gap
        used to pin as unfixed."""
        uploads = Path(settings.upload_dir)
        profile_id = make_profile(db)
        real_commit = db.commit
        calls = {"count": 0}

        def commit_explode_once():
            calls["count"] += 1
            # Exactly call #2 (mark_slot_pending_upload's) fails, once. Every other call --
            # including claim_resume_slot's own before it, and _cleanup_after_storage_failure's
            # recovery commits after it -- must go through for real, or this test would be
            # unable to tell "cleanup ran and succeeded" from "cleanup never got the chance to
            # commit either".
            if calls["count"] == 2:
                raise RuntimeError("database went away")
            return real_commit()

        monkeypatch.setattr(db, "commit", commit_explode_once)

        with pytest.raises(RuntimeError):
            upload(db, profile_id, local_storage)

        monkeypatch.undo()
        db.rollback()
        assert db.query(Resume).count() == 0
        assert claims_for(db, profile_id) == [], "the slot must be handed back, not stuck"
        assert list(uploads.rglob("*.pdf")) == [], "the object must be erased, not left behind"

    def test_a_flush_failure_building_the_resume_row_still_erases_the_object_and_frees_the_slot(
        self, db, local_storage, monkeypatch
    ):
        """The Resume insert's own flush fails -- after the object is saved and
        mark_slot_pending_upload has already committed the pending key."""
        uploads = Path(settings.upload_dir)
        profile_id = make_profile(db)
        real_flush = db.flush
        calls = {"count": 0}

        def flush_or_explode():
            calls["count"] += 1
            if calls["count"] == 1:  # claim_resume_slot's own nested-savepoint flush
                return real_flush()
            raise RuntimeError("insert rejected")

        monkeypatch.setattr(db, "flush", flush_or_explode)

        with pytest.raises(RuntimeError):
            upload(db, profile_id, local_storage)

        monkeypatch.undo()
        db.rollback()
        assert db.query(Resume).count() == 0
        assert claims_for(db, profile_id) == []
        assert list(uploads.rglob("*.pdf")) == []

    def test_a_failure_in_the_final_atomic_commit_still_erases_the_object_and_frees_the_slot(
        self, db, local_storage, monkeypatch
    ):
        """The commit that is supposed to land the Resume row and the claim link together
        fails. Before the fix this was two separate commits and this test's old counterpart
        (test_the_object_is_orphaned_and_that_is_the_known_gap) explicitly documented the
        object as left behind; now it is erased."""
        uploads = Path(settings.upload_dir)
        profile_id = make_profile(db)
        real_commit = db.commit
        calls = {"count": 0}

        def commit_explode_once():
            calls["count"] += 1
            # Exactly call #3 -- the atomic Resume+claim-link commit -- fails, once. Calls #1
            # and #2 (claim_resume_slot's, mark_slot_pending_upload's) must succeed for real so
            # the object is genuinely saved and durably pending by the time this one fails, and
            # every call after it (the recovery path's own commits) must succeed for real too.
            if calls["count"] == 3:
                raise RuntimeError("database went away")
            return real_commit()

        monkeypatch.setattr(db, "commit", commit_explode_once)

        with pytest.raises(RuntimeError):
            upload(db, profile_id, local_storage)

        monkeypatch.undo()
        db.rollback()
        assert db.query(Resume).count() == 0
        assert claims_for(db, profile_id) == []
        assert list(uploads.rglob("*.pdf")) == []

    def test_a_claim_already_gone_when_finalization_is_attempted_raises_and_does_not_link_a_ghost(
        self, db
    ):
        """Direct proof of finalize_resume_slot_in_transaction's own guarantee: if the claim it
        was asked to link no longer exists (deleted, or already finalized by someone else), it
        raises rather than silently doing nothing or linking the wrong row."""
        profile_id = make_profile(db)
        claim_id = claim_resume_slot(db, profile_id, max_resumes=5)
        db.execute(delete(ResumeSlotClaim).where(ResumeSlotClaim.id == claim_id))
        db.commit()

        with pytest.raises(ResumeSlotLinkError):
            finalize_resume_slot_in_transaction(db, claim_id, resume_id=999999)


class TestErasureItselfCanFail:
    def test_when_erasure_cannot_be_confirmed_the_claim_and_key_are_preserved(
        self, db, local_storage, monkeypatch
    ):
        """The object is saved, the pending key is durably recorded, and then the erasure
        attempt itself fails (a throttle, a transport fault, anything `storage.erase` raises
        StorageError for). The claim must stay exactly as mark_slot_pending_upload left it --
        unfinalized, still naming the key -- so nothing is silently released while the object
        might still be there."""
        profile_id = make_profile(db)
        real_commit = db.commit
        calls = {"count": 0}

        def commit_or_explode():
            calls["count"] += 1
            if calls["count"] <= 2:
                return real_commit()
            raise RuntimeError("database went away")

        monkeypatch.setattr(db, "commit", commit_or_explode)
        monkeypatch.setattr(
            local_storage,
            "erase",
            lambda key: (_ for _ in ()).throw(StorageError("refused", code="SlowDown")),
        )

        with pytest.raises(resume_service.ResumeErasureFailed):
            upload(db, profile_id, local_storage)

        monkeypatch.undo()
        db.rollback()
        remaining = claims_for(db, profile_id)
        assert len(remaining) == 1, "the slot must stay spent -- it was never confirmed free"
        assert remaining[0].resume_id is None
        assert remaining[0].pending_storage_key is not None, "the key must still be there to retry"
        assert db.query(Resume).count() == 0


class TestARetryAfterACleanedUpFailureSucceeds:
    def test_a_retry_after_cleanup_uploads_successfully_without_double_spending_a_slot(
        self, db, local_storage, monkeypatch
    ):
        profile_id = make_profile(db)
        real_commit = db.commit
        calls = {"count": 0}

        def commit_or_explode_once():
            calls["count"] += 1
            if calls["count"] == 2:
                raise RuntimeError("transient")
            return real_commit()

        monkeypatch.setattr(db, "commit", commit_or_explode_once)
        with pytest.raises(RuntimeError):
            upload(db, profile_id, local_storage)
        monkeypatch.undo()
        db.rollback()
        assert claims_for(db, profile_id) == [], "cleanup must have freed the slot"

        resume_id = upload(db, profile_id, local_storage, text="the retry")
        assert db.get(Resume, resume_id) is not None
        claims = claims_for(db, profile_id)
        assert len(claims) == 1, "exactly one slot spent by the retry, none left stuck from before"
        assert claims[0].resume_id == resume_id


class TestAccountDeletionRacingAnInFlightUpload:
    def test_deleting_the_account_mid_upload_enqueues_the_pending_key_and_leaves_no_claim(
        self, db, local_storage
    ):
        """Models the window between `_save_upload` returning and the Resume row landing: the
        object is on disk, the claim durably names it, and no Resume row exists yet. Account
        deletion must not destroy that claim without first handing the key to the deletion
        outbox -- collect_storage_keys has to see pending_storage_key, not just resumes.file_path,
        or this exact window turns Finding B's own fix into a new orphan source for account
        deletion to race against."""
        profile_id = make_profile(db)
        claim_id = claim_resume_slot(db, profile_id, max_resumes=5)
        key = local_storage.save("resumes/in-flight.pdf", b"%PDF-1.4 fake bytes")
        mark_slot_pending_upload(db, claim_id, key)

        keys = deletion_outbox.collect_storage_keys(db, profile_id)
        assert (None, key) in keys, "the in-flight upload's key must be tracked"

        user = db.get(User, db.query(StudentProfile).filter_by(id=profile_id).one().user_id)
        account_service.delete_account(db, user, local_storage)

        assert claims_for(db, profile_id) == [], "the claim must not survive account deletion"
        from app.models.deletion_job import DeletionJob

        jobs = db.query(DeletionJob).filter(DeletionJob.storage_key == key).all()
        assert len(jobs) == 1, "exactly one durable job for the orphaned key, not zero"
