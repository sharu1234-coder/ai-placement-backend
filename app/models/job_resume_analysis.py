import datetime
from typing import Optional

from sqlalchemy import JSON, DateTime, Float, ForeignKey, Integer, String
from sqlalchemy.orm import Mapped, mapped_column

from app.database.base import Base


class JobResumeAnalysis(Base):
    """TALVIORA AI M3 -- a job-specific ATS Intelligence analysis, immutable once created.

    Unlike JobMatch (profile_id + always "whatever latest_resume_skills() returns right
    now"), every row here pins the exact resume version it was run against via resume_id, so
    a before/after comparison (Feature H) always compares the resumes it says it compares --
    never a resume that has since changed underneath it.

    jd_id and resume_id use ondelete="SET NULL" rather than the hard-cascade-delete pattern
    jd_service.delete_job_description / resume_service.delete_resume use for every other
    dependent table (JobMatch, SkillGap, ResumeAtsCheck, ...): those tables are live,
    re-derivable views that should disappear with their source. A JobResumeAnalysis is a
    historical record -- Feature E requires it to "remain immutable" and stay interpretable
    even after the candidate deletes the old resume they analyzed (routine, since
    resume_max_per_profile is a small cap and replacing a resume often means deleting the old
    one first). jd_snapshot/resume_snapshot below are what make detachment survivable: they
    hold everything the row reports, copied at analysis time, so a NULL jd_id/resume_id after
    the source row is gone changes nothing about what this row can still show.

    scoring_version lets a future scoring-methodology change tell its own rows apart from
    rows scored under the old rules, so a comparison across that boundary can say so rather
    than silently misrepresenting the delta.

    Not idempotent per (jd_id, resume_id), unlike JobPreparationPlan's one-per-JD design --
    Feature H's "run a new analysis after updating your resume" must always be allowed to
    produce a new row. Request-level double-submit protection goes through the ordinary
    Idempotency-Key header at the API layer instead (request identity, not resource
    identity).
    """

    __tablename__ = "job_resume_analyses"

    id: Mapped[int] = mapped_column(primary_key=True)
    jd_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("job_descriptions.id", ondelete="SET NULL"), nullable=True, index=True
    )
    resume_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("resumes.id", ondelete="SET NULL"), nullable=True, index=True
    )
    profile_id: Mapped[int] = mapped_column(
        ForeignKey("student_profiles.id"), nullable=False, index=True
    )

    resume_label: Mapped[str] = mapped_column(String(255), nullable=False)
    scoring_version: Mapped[str] = mapped_column(String(20), nullable=False)

    # Immutable copies of the resume/JD facts this analysis was run against -- see the class
    # docstring. Never re-derived from the live Resume/JobDescription rows after creation.
    resume_snapshot: Mapped[dict] = mapped_column(JSON, nullable=False)
    jd_snapshot: Mapped[dict] = mapped_column(JSON, nullable=False)

    # Both scores kept independently accessible per the approved Section A design -- never
    # blended into one number. Nullable because a resume with no completed ResumeAnalysis
    # (job_match_score) or no scoreable text (resume_quality_score) legitimately has none.
    job_match_score: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    job_match_matching_skills: Mapped[list] = mapped_column(JSON, nullable=False)
    job_match_missing_skills: Mapped[list] = mapped_column(JSON, nullable=False)

    resume_quality_score: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    resume_quality_category_scores: Mapped[Optional[dict]] = mapped_column(JSON, nullable=True)
    resume_quality_issues: Mapped[Optional[list]] = mapped_column(JSON, nullable=True)
    resume_quality_section_analysis: Mapped[Optional[list]] = mapped_column(JSON, nullable=True)

    requirement_matches: Mapped[list] = mapped_column(JSON, nullable=False)
    date_intelligence: Mapped[list] = mapped_column(JSON, nullable=False)
    date_overlaps: Mapped[list] = mapped_column(JSON, nullable=False)
    recommendations: Mapped[list] = mapped_column(JSON, nullable=False)

    created_at: Mapped[datetime.datetime] = mapped_column(
        DateTime, nullable=False, default=lambda: datetime.datetime.now(datetime.timezone.utc), index=True
    )
