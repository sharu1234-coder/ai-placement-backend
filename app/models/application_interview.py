import datetime
from typing import Optional

from sqlalchemy import DateTime, ForeignKey, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.database.base import Base

# A scheduling-format taxonomy -- phone_screen/technical/behavioral/panel/final/other --
# deliberately distinct from the AI mock-interview feature's practice-category taxonomy
# (app/models/interview.py's technical/hr/project/behavioral/role_specific). The two tables
# share the word "interview" but not a schema, a route prefix, or this list: this one
# describes a real, scheduled, human interview nested under one application, and the other
# is an AI practice session with no application behind it at all.
#
# M4 Phase 3 added hr, managerial and assessment, the formats the Phase 3 specification names
# that the Phase 2 list lacked. Additive only: phone_screen, panel and final stay valid because
# rows may already hold them, and the column is a plain String(20) with no CHECK constraint, so
# no migration is involved. "assessment" here is the round's format (an aptitude or coding test
# scheduled as one round); the "online_assessment" mode below is how a round is delivered.
APPLICATION_INTERVIEW_TYPES = (
    "phone_screen",
    "technical",
    "hr",
    "managerial",
    "behavioral",
    "assessment",
    "panel",
    "final",
    "other",
)
APPLICATION_INTERVIEW_MODES = ("phone", "video", "onsite", "online_assessment")
APPLICATION_INTERVIEW_OUTCOMES = ("pending", "passed", "failed", "cancelled", "no_show")


class ApplicationInterview(Base):
    """TALVIORA AI M4 -- one scheduled interview round nested under a JobApplication (Phase 1
    decision 6: never a top-level /interviews resource, which already belongs to the AI
    mock-interview feature).

    recruiter_contact_id is optional and SET NULL on delete -- a scheduled interview outlives
    the contact record being tidied up, same reasoning as recruiter_contacts.company_id.
    feedback holds only the student's own words about how it went; nothing here is AI-scored or
    AI-generated, matching Phase 1 decision 5 (never fabricate candidate facts or scores).
    """

    __tablename__ = "application_interviews"

    id: Mapped[int] = mapped_column(primary_key=True)
    # ondelete is not declared here because deletion is handled explicitly in
    # account_service.py and in the JobApplication delete route, in an order chosen to satisfy
    # real foreign keys -- matching this codebase's existing convention (no FK anywhere in
    # this schema uses ondelete="CASCADE").
    job_application_id: Mapped[int] = mapped_column(
        ForeignKey("job_applications.id"), nullable=False, index=True
    )
    profile_id: Mapped[int] = mapped_column(ForeignKey("student_profiles.id"), nullable=False, index=True)
    recruiter_contact_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("recruiter_contacts.id", ondelete="SET NULL"), nullable=True, index=True
    )

    round: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    interview_type: Mapped[str] = mapped_column(String(20), nullable=False, default="other")
    mode: Mapped[str] = mapped_column(String(20), nullable=False, default="video")

    scheduled_at: Mapped[Optional[datetime.datetime]] = mapped_column(DateTime, nullable=True, index=True)
    duration_minutes: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    # Validated with job_hunt.normalization.safe_external_url when it looks like a URL (a
    # video-call link); left as free text otherwise (a physical address, "front desk, 4th
    # floor"). See app/services/job_applications/service.py.
    location_or_link: Mapped[Optional[str]] = mapped_column(String(1000), nullable=True)
    interviewer_name: Mapped[Optional[str]] = mapped_column(String(200), nullable=True)

    prep_notes: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    outcome: Mapped[str] = mapped_column(String(20), nullable=False, default="pending")
    feedback: Mapped[Optional[str]] = mapped_column(Text, nullable=True)

    created_at: Mapped[datetime.datetime] = mapped_column(
        DateTime,
        nullable=False,
        default=lambda: datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None),
    )
    updated_at: Mapped[datetime.datetime] = mapped_column(
        DateTime,
        nullable=False,
        default=lambda: datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None),
    )
