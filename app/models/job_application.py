import datetime
from typing import Optional

from sqlalchemy import DateTime, ForeignKey, Index, String, Text, text
from sqlalchemy.orm import Mapped, mapped_column

from app.database.base import Base

# The application pipeline, in order. "rejected" is always employer-ended and "withdrawn" is
# always candidate-ended -- that distinction is what the M4 analytics (mean response time,
# withdrawal-aware response rate) is actually built on, so the two must never be merged into
# one "closed" status the way saved_jobs' pipeline uses a single "closed".
JOB_APPLICATION_STATUSES = (
    "saved",
    "interested",
    "preparing",
    "applied",
    "assessment",
    "interview",
    "offer",
    "rejected",
    "withdrawn",
    "on_hold",
)

# Where the application record came from. "job_listing" means job_listing_id is set and the
# role/company fields were copied from that listing at creation time (never re-synced --
# the listing can change or disappear and this application's own record of what it applied to
# must not move under it). "manual" means the student typed the role/company themselves.
JOB_APPLICATION_SOURCES = ("job_listing", "manual")


class JobApplication(Base):
    """TALVIORA AI M4 -- the central Job Hunt OS entity: a student's own record of applying to
    one role, independent of SavedJob.

    Deliberately a new, additive entity rather than an extension of SavedJob (Phase 1 decision
    2, approved): SavedJob is Job Discovery's "I am interested in / tracking this listing"
    relationship and still owns that job, while JobApplication is "I formally applied", may
    exist with no SavedJob behind it at all (a role found through a referral, campus
    placement, or a direct company careers page), and carries fields -- company CRM links,
    ATS linkage, interviews, reminders -- that have no meaning for a job someone is merely
    saved on.

    job_listing_id, job_description_id, job_resume_analysis_id and resume_id are all optional
    and independently nullable (Phase 1 Revision 1 correction 5) -- an application can exist
    with any subset of these set, including none, because plenty of real applications never
    touch Job Discovery or the M3 ATS bridge at all.
      - job_listing_id: plain FK, no ondelete, mirroring saved_jobs.listing_id -- a listing
        disappearing is an existing, separately handled concern, not something this table adds
        new behaviour for.
      - job_description_id / job_resume_analysis_id / resume_id: ondelete="SET NULL", mirroring
        job_resume_analyses.jd_id/resume_id -- each is a detachable pointer into another
        feature's history, and this application's own record must survive that source row
        being deleted (an old resume replaced, a JD history-pruned) rather than disappearing
        or blocking the delete.

    Every one of those four ids, plus company_id, must be ownership-validated by the caller
    before being stored here (Phase 1 Revision 1 correction 6) -- see
    app/services/job_applications/ownership.py. This model enforces no ownership itself; a raw
    insert bypassing the service layer is not a supported path, the same as everywhere else in
    this codebase.

    Duplicate-application strategy (Phase 1 section 3): uq_job_application_active_per_listing
    is a partial unique index on (profile_id, job_listing_id), live only while status is
    neither 'rejected' nor 'withdrawn'. It blocks a second *concurrently active* application
    against the same listing while explicitly allowing a legitimate reapplication the instant
    the prior one resolves (Phase 1 decision 8) -- the old row is left exactly as it is, never
    overwritten or deleted. NULL job_listing_id (every manually entered application) is never
    constrained by this index: a unique index never treats two NULLs as equal, on either
    SQLite or PostgreSQL, so manual applications rely only on the soft, non-blocking duplicate
    check in the service layer.
    """

    __tablename__ = "job_applications"
    __table_args__ = (
        Index(
            "uq_job_application_active_per_listing",
            "profile_id",
            "job_listing_id",
            unique=True,
            sqlite_where=text("status NOT IN ('rejected', 'withdrawn')"),
            postgresql_where=text("status NOT IN ('rejected', 'withdrawn')"),
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    profile_id: Mapped[int] = mapped_column(ForeignKey("student_profiles.id"), nullable=False, index=True)

    job_listing_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("job_listings.id"), nullable=True, index=True
    )
    job_description_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("job_descriptions.id", ondelete="SET NULL"), nullable=True, index=True
    )
    job_resume_analysis_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("job_resume_analyses.id", ondelete="SET NULL"), nullable=True, index=True
    )
    resume_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("resumes.id", ondelete="SET NULL"), nullable=True, index=True
    )
    company_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("companies.id", ondelete="SET NULL"), nullable=True, index=True
    )

    # Denormalized even when job_listing_id/company_id are set, the same reasoning
    # job_alert_deliveries denormalizes profile_id: this application's own record of what it
    # applied to must read correctly even after the listing or company row it pointed at is
    # gone, and must never be re-synced from a source that has since changed.
    role_title: Mapped[str] = mapped_column(String(300), nullable=False)
    company_name: Mapped[str] = mapped_column(String(300), nullable=False)

    location: Mapped[Optional[str]] = mapped_column(String(300), nullable=True)
    work_mode: Mapped[Optional[str]] = mapped_column(String(20), nullable=True)
    # Validated with job_hunt.normalization.safe_external_url before being stored, the same
    # guard job_listings.url and saved search links already go through -- see
    # app/services/job_applications/service.py.
    job_url: Mapped[Optional[str]] = mapped_column(String(1000), nullable=True)

    status: Mapped[str] = mapped_column(String(20), nullable=False, default="saved")
    source: Mapped[str] = mapped_column(String(20), nullable=False, default="manual")

    # Set the first time status moves to "applied" and never rewritten afterwards -- mirrors
    # saved_jobs.applied_at exactly, including the reason: it is what the M4 analytics (mean
    # response time, the application-sent cohort) measures from, and must stay the true first
    # instant of applying even if the status later moves backward and forward again.
    applied_at: Mapped[Optional[datetime.datetime]] = mapped_column(DateTime, nullable=True)

    notes: Mapped[Optional[str]] = mapped_column(Text, nullable=True)

    created_at: Mapped[datetime.datetime] = mapped_column(
        DateTime,
        nullable=False,
        default=lambda: datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None),
        index=True,
    )
    updated_at: Mapped[datetime.datetime] = mapped_column(
        DateTime,
        nullable=False,
        default=lambda: datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None),
    )


class JobApplicationStatusEvent(Base):
    """One recorded status transition for a JobApplication. Append-only by construction (Phase
    1 decision 9): there is no UPDATE or DELETE route anywhere in this feature for this table,
    only INSERT from app/services/job_applications/transitions.py in the same transaction as
    the JobApplication.status write it records, and no other code path is permitted to write
    here.

    Named *_events to match this codebase's existing precedent for an append-only history
    table (app/models/notification_event.py's notification_events), not *_history -- Phase 1
    Revision 1 renamed it specifically to follow that convention rather than invent a second
    one.

    from_status is NULL only for the very first row of an application (the implicit
    transition into its initial status at creation). The M4 analytics formulas (Phase 1
    section 4 / Revision 2 section 4) read to_status and changed_at directly off this table --
    mean response time and the withdrawal-aware response rate are both defined entirely in
    terms of the first qualifying to_status and, where present, the 'withdrawn' to_status --
    so this table is the actual source of truth those formulas are computed from, not a
    convenience log kept alongside some other authoritative value.
    """

    __tablename__ = "job_application_status_events"

    id: Mapped[int] = mapped_column(primary_key=True)
    # ondelete is not declared here because deletion is handled explicitly in
    # account_service.py and in the JobApplication delete route, in an order chosen to satisfy
    # real foreign keys -- matching this codebase's existing convention (no FK anywhere in this
    # schema uses ondelete="CASCADE"; see account_service.py's own comments on that choice).
    job_application_id: Mapped[int] = mapped_column(
        ForeignKey("job_applications.id"), nullable=False, index=True
    )
    from_status: Mapped[Optional[str]] = mapped_column(String(20), nullable=True)
    to_status: Mapped[str] = mapped_column(String(20), nullable=False)
    note: Mapped[Optional[str]] = mapped_column(Text, nullable=True)

    changed_at: Mapped[datetime.datetime] = mapped_column(
        DateTime,
        nullable=False,
        default=lambda: datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None),
        index=True,
    )
