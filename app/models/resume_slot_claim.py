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
"""

import datetime

from sqlalchemy import DateTime, ForeignKey, Integer, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.database.base import Base


class ResumeSlotClaim(Base):
    __tablename__ = "resume_slot_claims"

    id: Mapped[int] = mapped_column(primary_key=True)
    profile_id: Mapped[int] = mapped_column(
        ForeignKey("student_profiles.id"), nullable=False, index=True
    )
    # 1..max_resumes_per_profile. Never reused while its claim is live; freed for reuse only
    # when the row is deleted (upload failure, or the owning resume being deleted).
    slot_number: Mapped[int] = mapped_column(Integer, nullable=False)
    # NULL while the upload that claimed this slot is still in flight. Unique once set, so a
    # resume can never occupy two slots.
    resume_id: Mapped[int] = mapped_column(
        ForeignKey("resumes.id"), nullable=True, unique=True
    )
    created_at: Mapped[datetime.datetime] = mapped_column(
        DateTime, nullable=False, default=lambda: datetime.datetime.now(datetime.timezone.utc)
    )

    __table_args__ = (
        UniqueConstraint("profile_id", "slot_number", name="uq_resume_slot_claims_profile_slot"),
    )
