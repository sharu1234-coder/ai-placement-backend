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


class ResumeSlotLinkError(Exception):
    """A claim could not be linked to its Resume row: it was missing, deleted, or already
    finalized by the time the link was attempted. See finalize_resume_slot_in_transaction."""


def _utcnow() -> datetime.datetime:
    # Naive UTC, matching every other DateTime column in this schema (see idempotency.py's
    # own _utcnow for why an aware value would compare wrongly rather than loudly here).
    return datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None)


def _has_overflow_claim(db: Session, profile_id: int, *, max_resumes: int) -> bool:
    """True if this profile holds a claim numbered above the current cap.

    Only the 11e05e7b72ac backfill migration has ever created a claim with
    `slot_number > max_resumes` -- this function's own loop below never tries a slot number
    outside 1..max_resumes, and no other code path inserts a ResumeSlotClaim row at all. That
    makes the population of overflow claims for any one profile monotonically non-increasing:
    it can only shrink, one row at a time, as resumes are deleted, and nothing can ever add to
    it. So there is no COUNT-then-INSERT-shaped race to guard against here the way
    claim_resume_slot's own loop has to for ordinary slots -- whatever this query sees was
    already true (an overflow claim that is about to be deleted by a concurrent request either
    was already gone, in which case this sees none, or was not, in which case refusing is
    exactly as correct as having refused a moment earlier would have been). Without this check,
    a profile that already held more resumes than the cap when R1.4 shipped could delete any
    one of its *low-numbered* resumes and upload again, because the ordinary loop below only
    asks "is slot N free", never "does this profile hold more resumes than it is allowed to" --
    see the Finding A writeup for the exact sequence.
    """
    return (
        db.query(ResumeSlotClaim.id)
        .filter(ResumeSlotClaim.profile_id == profile_id, ResumeSlotClaim.slot_number > max_resumes)
        .first()
        is not None
    )


def claim_resume_slot(db: Session, profile_id: int, *, max_resumes: int) -> int:
    """Reserve one of this profile's slots, or raise ResumeLimitReached. Returns a claim id.

    The caller MUST eventually call exactly one of `finalize_resume_slot` /
    `finalize_resume_slot_in_transaction` (the resulting Resume row was created) or
    `release_resume_slot` (it was not) -- see resume_service.process_resume_upload for the one
    call site and its try/except.
    """
    if _has_overflow_claim(db, profile_id, max_resumes=max_resumes):
        raise ResumeLimitReached(max_resumes)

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


def mark_slot_pending_upload(db: Session, claim_id: int, storage_key: str) -> None:
    """Record, durably and on its own, that an object now exists in storage for this claim.

    Called the moment `storage.save()` returns, before the Resume row for it is even built --
    see process_resume_upload. From this commit onward, the claim is the only record of that
    object until `finalize_resume_slot_in_transaction` links it to a real Resume row; if the
    process dies or the database rejects that later step, this row -- `resume_id` still NULL,
    `pending_storage_key` naming exactly the object that needs attention -- is what lets the
    failure handler (resume_service._cleanup_after_storage_failure) find and erase it instead
    of leaving it as a silent orphan.

    Committed by itself, deliberately: this must be durable *before* the Resume row is built,
    not bundled with it, or a failure in the Resume insert would roll this back too and the
    claim would go back to naming nothing, which is the exact state that let an object be
    written with no durable trail at all.
    """
    db.execute(
        update(ResumeSlotClaim)
        .where(ResumeSlotClaim.id == claim_id, ResumeSlotClaim.resume_id.is_(None))
        .values(pending_storage_key=storage_key)
    )
    db.commit()


def finalize_resume_slot_in_transaction(db: Session, claim_id: int, resume_id: int) -> None:
    """Link a successfully created Resume row to the slot claimed for it -- update only, no
    commit, so the caller can land this in the same transaction as the Resume row's own insert.

    That atomicity is the whole fix for Finding B's second failure window: before this, the
    Resume insert and this update were committed separately, and a crash or a database failure
    between the two left a real Resume row whose claim never got linked -- permanently costing
    the profile a slot, since `release_slot_for_resume` looks a claim up *by* resume_id and
    would never find it. Folding both into one `db.commit()` (see process_resume_upload) means
    either both land or neither does; there is no longer a window between them for anything to
    land in.

    The `resume_id.is_(None)` filter is not defensive dead code: it is what makes the rowcount
    check below mean something. Exactly one row should ever match -- the claim this resume_id's
    own upload reserved, still unfinalized -- and raising when it does not catches a claim that
    was deleted, already finalized, or never existed, rather than silently proceeding to commit
    a Resume row with no slot actually backing it.
    """
    result = db.execute(
        update(ResumeSlotClaim)
        .where(ResumeSlotClaim.id == claim_id, ResumeSlotClaim.resume_id.is_(None))
        .values(resume_id=resume_id, pending_storage_key=None)
    )
    if result.rowcount != 1:
        raise ResumeSlotLinkError(
            f"Expected to finalize exactly one unfinalized claim (claim_id={claim_id}), "
            f"matched {result.rowcount}"
        )


def finalize_resume_slot(db: Session, claim_id: int, resume_id: int) -> None:
    """Link a successfully created Resume row to the slot that was claimed for it, and commit.

    A standalone convenience over `finalize_resume_slot_in_transaction` for callers (tests, and
    any future caller outside process_resume_upload's own atomic commit) that want claim and
    commit as one step rather than folding the update into a larger transaction themselves.
    """
    finalize_resume_slot_in_transaction(db, claim_id, resume_id)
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

    Also the second half of resume_service._cleanup_after_storage_failure, called only once an
    object's erasure has actually been verified -- the delete does not look at
    `pending_storage_key` because by that point there is nothing left for it to name.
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
