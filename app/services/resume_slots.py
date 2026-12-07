"""Enforce the per-profile resume cap (Phase R1.4) without a COUNT(*)-then-INSERT race.

The naive version -- read `COUNT(*) FROM resumes WHERE profile_id = ?`, compare to the max,
insert if under it -- is wrong under concurrency on both databases this project supports, for
different reasons:

* On PostgreSQL, two concurrent transactions at the default READ COMMITTED isolation can both
  run that SELECT before either commits its INSERT, both see count = max - 1, and both proceed.
  Nothing about the SELECT takes a lock that would stop the other one from doing the same read.
* On SQLite there is no row-level locking to reach for instead: `.with_for_update()` compiles
  to a no-op there (verified directly against this project's pinned SQLAlchemy 2.0.52 -- it
  silently drops the clause rather than raising). SQLite's single database-wide writer lock
  only serialises the two INSERT statements' *execution*; it does nothing to stop the second
  session from having already decided, from its own earlier COUNT, that it was allowed to run
  one at all.

So this follows the one pattern in this codebase already proven to enforce an N-slot cap:
`app/models/job_hunt_usage.py`'s single free-use slot, done via `UNIQUE (profile_id,
free_use_slot)` rather than a lock. `ResumeSlotClaim` generalises that from one slot to
`settings.resume_max_per_profile` slots, numbered 1..max under `UNIQUE (profile_id,
slot_number)`. Claiming a slot is attempting an INSERT for each candidate slot number in turn;
a collision means that slot is taken, not that the whole claim should be retried against a
fresh read, so the loop just moves to the next candidate. The constraint is checked by the
storage engine itself at INSERT time on both databases, so there is no window between "I
checked" and "I wrote" for a second request to land in.

Claim / finalize / release mirrors the shape `app/services/idempotency.py` and
`app/services/job_hunt/entitlement.py` already use elsewhere in this codebase: claim before the
expensive work, finalize on success, release on failure so a failed attempt never permanently
costs a slot.
"""

import datetime
import logging

from sqlalchemy import delete, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.models.resume_slot_claim import ResumeSlotClaim

logger = logging.getLogger(__name__)


class ResumeLimitReached(Exception):
    """The profile already holds `max_resumes` resumes; this upload is refused."""

    def __init__(self, max_resumes: int) -> None:
        super().__init__(
            f"You have reached the maximum of {max_resumes} resumes. Delete an existing "
            "resume before uploading another."
        )
        self.max_resumes = max_resumes


def _utcnow() -> datetime.datetime:
    # Naive UTC, matching every other DateTime column in this schema (see idempotency.py's
    # own _utcnow for why an aware value would compare wrongly rather than loudly here).
    return datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None)


def claim_resume_slot(db: Session, profile_id: int, *, max_resumes: int) -> int:
    """Reserve one of this profile's slots, or raise ResumeLimitReached. Returns a claim id.

    The caller MUST eventually call exactly one of `finalize_resume_slot` (the resulting
    Resume row was created) or `release_resume_slot` (it was not) -- see
    resume_service.process_resume_upload for the one call site and its try/except.
    """
    now = _utcnow()
    for slot_number in range(1, max_resumes + 1):
        claim = ResumeSlotClaim(
            profile_id=profile_id, slot_number=slot_number, resume_id=None, created_at=now
        )
        try:
            # A savepoint, not a bare try: an IntegrityError on a plain flush poisons the
            # whole transaction (same reasoning as idempotency.py's _insert), and this may be
            # one of several attempts in this loop, each needing its own undo.
            with db.begin_nested():
                db.add(claim)
                db.flush()
        except IntegrityError:
            # This slot number is already claimed by another row -- not necessarily a
            # concurrent request; just as often the profile's own earlier, still-live claims.
            # Try the next slot number rather than re-reading anything: the constraint already
            # gave a definitive answer for this one.
            db.rollback()
            continue
        db.commit()
        db.refresh(claim)
        return claim.id

    raise ResumeLimitReached(max_resumes)


def finalize_resume_slot(db: Session, claim_id: int, resume_id: int) -> None:
    """Link a successfully created Resume row to the slot that was claimed for it."""
    db.execute(
        update(ResumeSlotClaim).where(ResumeSlotClaim.id == claim_id).values(resume_id=resume_id)
    )
    db.commit()


def release_resume_slot(db: Session, claim_id: int) -> None:
    """Hand back a slot whose upload did not produce a Resume row.

    The rollback first matters for the same reason it does in idempotency.py's `release`: the
    failure that triggered this may have left uncommitted work in the session (a partial parse
    attempt touches no DB row today, but a future change might), and dropping it first means
    this delete is the only thing that lands. The `resume_id.is_(None)` guard is defensive: a
    claim this function is ever called for should never have been finalized yet, but refusing
    to delete a finalized (real, in-use) claim is cheap insurance against calling this function
    at the wrong time.
    """
    db.rollback()
    db.execute(
        delete(ResumeSlotClaim).where(
            ResumeSlotClaim.id == claim_id, ResumeSlotClaim.resume_id.is_(None)
        )
    )
    db.commit()


def release_slot_for_resume(db: Session, resume_id: int) -> None:
    """Free the slot a resume occupied. Caller commits; see resume_service.delete_resume,
    which calls this only after the resume's file has been proven erased, alongside its other
    FK clean-up, in the same transaction as the Resume row's own deletion."""
    db.execute(delete(ResumeSlotClaim).where(ResumeSlotClaim.resume_id == resume_id))
