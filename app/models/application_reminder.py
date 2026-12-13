import datetime
from typing import Optional

from sqlalchemy import DateTime, ForeignKey, Index, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.database.base import Base

APPLICATION_REMINDER_KINDS = ("follow_up", "deadline", "custom")

# "overdue" is deliberately not a stored status -- it is always the derived comparison
# due_at < now (Phase 1 section 5.1), computed at request time, so it can never drift out of
# sync with the clock the way a stored flag would the moment it is read a day late.
APPLICATION_REMINDER_STATUSES = ("pending", "completed", "snoozed", "cancelled")


class ApplicationReminder(Base):
    """TALVIORA AI M4 -- one reminder nested under a JobApplication (Phase 1 decision 6:
    reminders live under applications, never a top-level entity).

    Server-authoritative by design (Revision 2 section 5): this row -- not a device alarm --
    is the single source of truth for both the notification-feed and every Android local
    alarm. due_at/snoozed_until are naive UTC on the wire; Android converts to local time only
    when arming an AlarmManager entry, never before. profile_id is denormalized from the
    parent application for the same reason job_alert_deliveries denormalizes it: reconciliation
    (GET /job-applications/reminders/active, Revision 2 section 5.3) and the dashboard feed
    both list every active reminder for a profile without a join.
    """

    __tablename__ = "application_reminders"
    __table_args__ = (
        # Backs both GET /job-applications/reminders/active (reconciliation, Revision 2
        # section 5.3 -- every pending/snoozed row for a profile) and .../upcoming (the
        # dashboard's windowed view, additionally ordered by due_at).
        Index("ix_application_reminders_profile_status_due", "profile_id", "status", "due_at"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    # ondelete is not declared here because deletion is handled explicitly in
    # account_service.py and in the JobApplication delete route (which reports the deleted
    # reminder ids to the client so it can cancel the matching device alarms -- Revision 2
    # section 5.3.2), in an order chosen to satisfy real foreign keys -- matching this
    # codebase's existing convention (no FK anywhere in this schema uses
    # ondelete="CASCADE").
    job_application_id: Mapped[int] = mapped_column(
        ForeignKey("job_applications.id"), nullable=False, index=True
    )
    profile_id: Mapped[int] = mapped_column(ForeignKey("student_profiles.id"), nullable=False, index=True)

    kind: Mapped[str] = mapped_column(String(20), nullable=False, default="custom")
    title: Mapped[str] = mapped_column(String(300), nullable=False)
    notes: Mapped[Optional[str]] = mapped_column(Text, nullable=True)

    due_at: Mapped[datetime.datetime] = mapped_column(DateTime, nullable=False, index=True)
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="pending")
    snoozed_until: Mapped[Optional[datetime.datetime]] = mapped_column(DateTime, nullable=True)
    completed_at: Mapped[Optional[datetime.datetime]] = mapped_column(DateTime, nullable=True)

    created_at: Mapped[datetime.datetime] = mapped_column(
        DateTime,
        nullable=False,
        default=lambda: datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None),
    )
    updated_at: Mapped[datetime.datetime] = mapped_column(
        DateTime,
        nullable=False,
        default=lambda: datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None),
        index=True,
    )
