"""One row per resume a profile is allowed to hold, enforcing the Phase R1 per-profile cap.

Same technique as `app/models/job_hunt_usage.py`'s single free-use slot, generalised from one
slot to `settings.resume_max_per_profile`: `slot_number` holds 1..max under
`UNIQUE (profile_id, slot_number)`, so claiming a slot *is* inserting the row and being refused
*is* the constraint rejecting a (profile_id, slot_number) pair that already exists. Neither
SQLite nor PostgreSQL needs to be asked to lock anything for this to hold -- the guarantee is
the constraint, which both enforce identically, rather than a locking strategy that would have
to be reasoned about separately for each (see app/services/resume_slots.py for the full
reasoning on why a plain COUNT(*)-then-INSERT does not work here).

`resume_id` is nullable because a slot is claimed *before* the Resume row exists (before the PDF
is even parsed, so a profile already at its cap never pays for a parse that will be refused
anyway) and is filled in once the Resume row is committed. A claim whose upload then fails before
a Resume row is created is deleted outright by `release_resume_slot` rather than left behind with
a NULL resume_id forever -- so every surviving row either names a real resume or is mid-request.

Deleting a resume deletes its claim row too (`release_slot_for_resume`, called from
resume_service.delete_resume only after the file's erasure is proven), which is what lets the
freed slot_number be claimed again by a later upload.

`slot_number` can exceed `settings.resume_max_per_profile`. That happens only through the
backfill migration (11e05e7b72ac), never through `claim_resume_slot` -- which only ever tries
1..max_resumes (see its own docstring) -- so a profile that already held more resumes than the
cap when R1.4 shipped keeps every one of them, in slots 1..N for N > max. `claim_resume_slot`
treats the mere existence of such an "overflow" claim as "this profile is over its cap, full
stop": it refuses before even looking at which numbered slots are free, which is what stops a
profile at 21/20 from being able to upload again just because deleting resume #1 (not #21) freed
its low-numbered slot. Because overflow claims are only ever removed (never created outside the
migration), that check can never flip from "no overflow" to "overflow" for a profile already
checked clear -- there is no race to win against, only one to lose by finding the row still
there.

`pending_storage_key` closes the other gap R1.4 originally left (see resume_slots.py and
resume_service.process_resume_upload): a slot is claimed before the resume's object is written
to storage, but the two were linked -- Resume row created, claim.resume_id set -- as two
separate commits. A crash or a database failure between them left a real object in storage with
no committed Resume row and a claim stuck at resume_id=NULL forever, permanently costing the
profile a slot. This column is set, in its own commit, the moment the object is durably saved
and before the Resume row is even built, so that an interruption anywhere after that point still
leaves a durable trail of exactly which key to erase -- and the Resume insert and the claim
update that follows now land in one transaction, so there is no window between them for a crash
to land in at all. Cleared back to NULL in the same update that sets `resume_id`.
"""

import datetime
from typing import Optional

from sqlalchemy import DateTime, ForeignKey, Integer, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.database.base import Base


class ResumeSlotClaim(Base):
    __tablename__ = "resume_slot_claims"

    id: Mapped[int] = mapped_column(primary_key=True)
    profile_id: Mapped[int] = mapped_column(
        ForeignKey("student_profiles.id"), nullable=False, index=True
    )
    # 1..max_resumes_per_profile under ordinary operation; can exceed max only for a legacy
    # "overflow" claim created by the 11e05e7b72ac backfill (see module docstring). Never reused
    # while its claim is live; freed for reuse only when the row is deleted (upload failure, or
    # the owning resume being deleted).
    slot_number: Mapped[int] = mapped_column(Integer, nullable=False)
    # NULL while the upload that claimed this slot is still in flight. Unique once set, so a
    # resume can never occupy two slots.
    resume_id: Mapped[int] = mapped_column(
        ForeignKey("resumes.id"), nullable=True, unique=True
    )
    # The storage key of an object already durably saved for this claim, while resume_id is
    # still NULL -- i.e. "an object exists that MUST end up either linked to a Resume row or
    # erased, never silently forgotten". NULL before the object is saved and again once
    # finalize_resume_slot_in_transaction links the claim to its Resume row. See module
    # docstring and app/services/resume_service.py's process_resume_upload.
    pending_storage_key: Mapped[Optional[str]] = mapped_column(String(500), nullable=True)
    created_at: Mapped[datetime.datetime] = mapped_column(
        DateTime, nullable=False, default=lambda: datetime.datetime.now(datetime.timezone.utc)
    )

    __table_args__ = (
        UniqueConstraint("profile_id", "slot_number", name="uq_resume_slot_claims_profile_slot"),
    )
