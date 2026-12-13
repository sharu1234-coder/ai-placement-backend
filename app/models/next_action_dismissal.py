import datetime
from typing import Optional

from sqlalchemy import DateTime, ForeignKey, Integer, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.database.base import Base


class NextActionDismissal(Base):
    """TALVIORA AI M4 -- an explicit "stop suggesting this for now" on one Next Actions
    recommendation (Phase 1 Revision 1 correction 7 / Revision 2 correction 4).

    Resolution is deliberately not based on the subject's own updated_at: a related row
    changing (e.g. a reminder being added to an application) does not reliably bump the
    application's own updated_at, and Revision 2 correction 4 explicitly rejected relying on
    that propagation. Instead, input_fingerprint is a short string built only from the exact
    fields the rule's own eligibility check reads for that subject -- computed and compared by
    the same rule definition in the Next Actions engine (app/services/job_applications/
    next_actions.py, a later phase), never a generic timestamp proxy. A dismissal is live only
    while a freshly computed fingerprint still matches the one stored here; the moment it
    differs, the dismissal is stale and the recommendation is shown again.

    subject_id is intentionally not a real foreign key: which table it names depends on
    subject_type (job_application / application_reminder / application_interview / profile,
    the last for the two singleton pipeline-level rules), and a dangling value after the
    subject is deleted is harmless -- the engine simply finds no current subject and treats
    the dismissal as moot rather than erroring.
    """

    __tablename__ = "next_action_dismissals"
    __table_args__ = (
        # Re-dismissing the same recommendation upserts this row rather than accumulating a
        # new one, keeping the table bounded by (profile x rule x live subject), not by how
        # many times a student has dismissed and re-triggered the same recommendation.
        UniqueConstraint(
            "profile_id", "rule_key", "subject_type", "subject_id", name="uq_next_action_dismissal"
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    profile_id: Mapped[int] = mapped_column(ForeignKey("student_profiles.id"), nullable=False, index=True)

    rule_key: Mapped[str] = mapped_column(String(50), nullable=False)
    subject_type: Mapped[str] = mapped_column(String(30), nullable=False)
    subject_id: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)

    input_fingerprint: Mapped[str] = mapped_column(String(300), nullable=False)
    dismissed_at: Mapped[datetime.datetime] = mapped_column(
        DateTime,
        nullable=False,
        default=lambda: datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None),
    )
