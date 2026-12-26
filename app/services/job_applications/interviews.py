"""TALVIORA AI M4 Phase 3 -- scheduled interview rounds nested under a JobApplication.

Entirely separate from the AI mock-interview feature (app/models/interview.py and
app/api/interviews.py): different table, different route prefix (/job-applications/...),
different taxonomy. Nothing here imports or touches that feature.

Ownership always goes through the parent application: a lookup by interview id also requires
the joined application to belong to the profile, and a create first resolves the parent with
service.get_job_application, which 404s for anyone else's.

Cancelling is the outcome "cancelled" (the model's own vocabulary) rather than a second status
column: an interview that was cancelled is still a round that was scheduled, and the
application's history should say so.
"""

import datetime
import re
from typing import Optional

from sqlalchemy import func
from sqlalchemy.orm import Session

from app.models.application_interview import ApplicationInterview
from app.models.job_application import JobApplication
from app.schemas.job_applications import ApplicationInterviewRead, ApplicationSummary, UpcomingInterviewsResponse
from app.services.job_applications import clock, ownership
from app.services.job_applications.exceptions import (
    InterviewNotCancellableError,
    InterviewNotFoundError,
    InvalidScheduleError,
    InvalidUrlError,
)
from app.services.job_applications.service import get_job_application
from app.services.job_hunt import normalization

SCHEDULED_AT_MAX_PAST = datetime.timedelta(days=5 * 366)  # logging an old round is legitimate
SCHEDULED_AT_MAX_AHEAD = datetime.timedelta(days=3 * 366)
_MAX_LOCATION_LENGTH = 1000

# A value is treated as a link when it starts like one. Everything else ("Floor 4, Tower B",
# "Phone call from the recruiter") is kept as plain text that a client must never linkify.
_LINK_LIKE = re.compile(r"^(?:[a-z][a-z0-9+.\-]*://|www\.)", re.IGNORECASE)
# Schemes that would execute or read local content if a client ever opened them. Refused
# outright even though they lack "://", rather than stored as text that looks like a link.
_UNSAFE_SCHEME = re.compile(r"^(?:javascript|data|vbscript|file|intent|content|blob|about):", re.IGNORECASE)

_TERMINAL_OUTCOMES = ("passed", "failed", "no_show")


def _normalised_location(raw: Optional[str]) -> Optional[str]:
    """What to store for location_or_link. A link must survive the same SSRF-hardened check
    every other student-typed URL in M4 goes through (normalization.safe_external_url), and is
    refused with a 422 otherwise; free text is stored as typed."""
    if raw is None:
        return None
    value = raw.strip()
    if not value:
        return None
    unsafe = "That meeting link could not be saved. Enter a full https:// link, or the address as text."
    if _UNSAFE_SCHEME.match(value):
        raise InvalidUrlError(unsafe)
    if _LINK_LIKE.match(value):
        candidate = value if "://" in value else f"https://{value}"
        safe = normalization.safe_external_url(candidate)
        if safe is None or len(safe) > _MAX_LOCATION_LENGTH:
            raise InvalidUrlError(unsafe)
        return safe
    return value


def meeting_url(stored: Optional[str]) -> Optional[str]:
    """The openable link for a stored location, or None when it is plain text."""
    if not stored or not _LINK_LIKE.match(stored):
        return None
    return normalization.safe_external_url(stored)


def _validated_scheduled_at(value: Optional[datetime.datetime], now: datetime.datetime) -> Optional[datetime.datetime]:
    if value is None:
        return None
    scheduled = clock.to_naive_utc(value)
    if scheduled < now - SCHEDULED_AT_MAX_PAST or scheduled > now + SCHEDULED_AT_MAX_AHEAD:
        raise InvalidScheduleError("Choose an interview time within the last 5 years or the next 3 years.")
    return scheduled


def ends_at(interview: ApplicationInterview) -> Optional[datetime.datetime]:
    if interview.scheduled_at is None or interview.duration_minutes is None:
        return None
    return interview.scheduled_at + datetime.timedelta(minutes=interview.duration_minutes)


def is_upcoming(interview: ApplicationInterview, now: datetime.datetime) -> bool:
    return interview.outcome == "pending" and interview.scheduled_at is not None and interview.scheduled_at > now


def to_read(interview: ApplicationInterview, application: JobApplication, now: datetime.datetime) -> ApplicationInterviewRead:
    return ApplicationInterviewRead(
        id=interview.id,
        job_application_id=interview.job_application_id,
        round=interview.round,
        interview_type=interview.interview_type,
        mode=interview.mode,
        scheduled_at=interview.scheduled_at,
        duration_minutes=interview.duration_minutes,
        ends_at=ends_at(interview),
        location_or_link=interview.location_or_link,
        meeting_url=meeting_url(interview.location_or_link),
        interviewer_name=interview.interviewer_name,
        recruiter_contact_id=interview.recruiter_contact_id,
        prep_notes=interview.prep_notes,
        outcome=interview.outcome,
        feedback=interview.feedback,
        is_upcoming=is_upcoming(interview, now),
        created_at=interview.created_at,
        updated_at=interview.updated_at,
        application=ApplicationSummary.model_validate(application),
    )


def get_with_application(
    db: Session, profile_id: int, interview_id: int
) -> tuple[ApplicationInterview, JobApplication]:
    row = (
        db.query(ApplicationInterview, JobApplication)
        .join(JobApplication, JobApplication.id == ApplicationInterview.job_application_id)
        .filter(
            ApplicationInterview.id == interview_id,
            ApplicationInterview.profile_id == profile_id,
            JobApplication.profile_id == profile_id,
        )
        .first()
    )
    if row is None:
        raise InterviewNotFoundError(f"Interview {interview_id} not found")
    return row[0], row[1]


def read_interview(db: Session, profile_id: int, interview_id: int) -> Optional[ApplicationInterviewRead]:
    """The current state of one interview, or None. Used as an idempotent replay's read-back."""
    try:
        interview, application = get_with_application(db, profile_id, interview_id)
    except InterviewNotFoundError:
        return None
    return to_read(interview, application, clock.utcnow())


def list_for_application(db: Session, profile_id: int, application_id: int) -> list[ApplicationInterviewRead]:
    """Every round on one application: scheduled ones in time order, then unscheduled ones."""
    application = get_job_application(db, profile_id, application_id)
    interviews = (
        db.query(ApplicationInterview)
        .filter(
            ApplicationInterview.job_application_id == application.id,
            ApplicationInterview.profile_id == profile_id,
        )
        .all()
    )
    interviews.sort(key=lambda i: (i.scheduled_at is None, i.scheduled_at or datetime.datetime.min, i.round, i.id))
    now = clock.utcnow()
    return [to_read(interview, application, now) for interview in interviews]


def list_upcoming(db: Session, profile_id: int) -> UpcomingInterviewsResponse:
    """Every pending-outcome interview scheduled after now, across all of the profile's
    applications, soonest first. This is the set a device arms interview alarms from."""
    now = clock.utcnow()
    rows = (
        db.query(ApplicationInterview, JobApplication)
        .join(JobApplication, JobApplication.id == ApplicationInterview.job_application_id)
        .filter(
            ApplicationInterview.profile_id == profile_id,
            JobApplication.profile_id == profile_id,
            ApplicationInterview.outcome == "pending",
            ApplicationInterview.scheduled_at.isnot(None),
            ApplicationInterview.scheduled_at > now,
        )
        .order_by(ApplicationInterview.scheduled_at, ApplicationInterview.id)
        .all()
    )
    return UpcomingInterviewsResponse(
        generated_at=now, interviews=[to_read(interview, application, now) for interview, application in rows]
    )


def create(
    db: Session,
    profile_id: int,
    application_id: int,
    *,
    round: Optional[int] = None,
    interview_type: str = "other",
    mode: str = "video",
    scheduled_at: Optional[datetime.datetime] = None,
    duration_minutes: Optional[int] = None,
    location_or_link: Optional[str] = None,
    interviewer_name: Optional[str] = None,
    recruiter_contact_id: Optional[int] = None,
    prep_notes: Optional[str] = None,
    outcome: str = "pending",
    feedback: Optional[str] = None,
) -> ApplicationInterviewRead:
    application = get_job_application(db, profile_id, application_id)
    if recruiter_contact_id is not None:
        ownership.assert_owned_recruiter(db, profile_id, recruiter_contact_id)
    now = clock.utcnow()
    scheduled = _validated_scheduled_at(scheduled_at, now)
    location = _normalised_location(location_or_link)
    if round is None:
        highest = (
            db.query(func.max(ApplicationInterview.round))
            .filter(ApplicationInterview.job_application_id == application.id)
            .scalar()
        )
        round = (highest or 0) + 1
    interview = ApplicationInterview(
        job_application_id=application.id,
        profile_id=profile_id,
        recruiter_contact_id=recruiter_contact_id,
        round=round,
        interview_type=interview_type,
        mode=mode,
        scheduled_at=scheduled,
        duration_minutes=duration_minutes,
        location_or_link=location,
        interviewer_name=interviewer_name or None,
        prep_notes=prep_notes or None,
        outcome=outcome,
        feedback=feedback or None,
        created_at=now,
        updated_at=now,
    )
    db.add(interview)
    db.commit()
    db.refresh(interview)
    return to_read(interview, application, clock.utcnow())


def update_interview(
    db: Session,
    profile_id: int,
    interview_id: int,
    *,
    round: Optional[int] = None,
    interview_type: Optional[str] = None,
    mode: Optional[str] = None,
    scheduled_at: Optional[datetime.datetime] = None,
    duration_minutes: Optional[int] = None,
    location_or_link: Optional[str] = None,
    interviewer_name: Optional[str] = None,
    recruiter_contact_id: Optional[int] = None,
    prep_notes: Optional[str] = None,
    outcome: Optional[str] = None,
    feedback: Optional[str] = None,
    clear_scheduled_at: bool = False,
    clear_duration_minutes: bool = False,
    clear_location_or_link: bool = False,
    clear_interviewer_name: bool = False,
    clear_recruiter_contact: bool = False,
    clear_prep_notes: bool = False,
    clear_feedback: bool = False,
) -> ApplicationInterviewRead:
    """Same set-or-clear convention as every other M4 update (a value replaces, clear_* empties,
    a value wins over its clear_* flag)."""
    interview, application = get_with_application(db, profile_id, interview_id)
    now = clock.utcnow()
    if round is not None:
        interview.round = round
    if interview_type is not None:
        interview.interview_type = interview_type
    if mode is not None:
        interview.mode = mode
    if scheduled_at is not None:
        interview.scheduled_at = _validated_scheduled_at(scheduled_at, now)
    elif clear_scheduled_at:
        interview.scheduled_at = None
    if duration_minutes is not None:
        interview.duration_minutes = duration_minutes
    elif clear_duration_minutes:
        interview.duration_minutes = None
    if location_or_link is not None:
        interview.location_or_link = _normalised_location(location_or_link)
    elif clear_location_or_link:
        interview.location_or_link = None
    if interviewer_name is not None:
        interview.interviewer_name = interviewer_name or None
    elif clear_interviewer_name:
        interview.interviewer_name = None
    if recruiter_contact_id is not None:
        ownership.assert_owned_recruiter(db, profile_id, recruiter_contact_id)
        interview.recruiter_contact_id = recruiter_contact_id
    elif clear_recruiter_contact:
        interview.recruiter_contact_id = None
    if prep_notes is not None:
        interview.prep_notes = prep_notes or None
    elif clear_prep_notes:
        interview.prep_notes = None
    if outcome is not None:
        interview.outcome = outcome
    if feedback is not None:
        interview.feedback = feedback or None
    elif clear_feedback:
        interview.feedback = None
    interview.updated_at = now
    db.commit()
    db.refresh(interview)
    return to_read(interview, application, clock.utcnow())


def cancel(db: Session, profile_id: int, interview_id: int) -> ApplicationInterviewRead:
    """pending -> cancelled. Already cancelled is a no-op success; a round whose outcome is
    recorded (passed / failed / no_show) happened, so it cannot be cancelled."""
    interview, application = get_with_application(db, profile_id, interview_id)
    if interview.outcome in _TERMINAL_OUTCOMES:
        raise InterviewNotCancellableError(
            f"This interview's outcome is already recorded as {interview.outcome.replace('_', ' ')}."
        )
    if interview.outcome != "cancelled":
        interview.outcome = "cancelled"
        interview.updated_at = clock.utcnow()
        db.commit()
        db.refresh(interview)
    return to_read(interview, application, clock.utcnow())


def delete(db: Session, profile_id: int, interview_id: int) -> int:
    interview, _ = get_with_application(db, profile_id, interview_id)
    db.delete(interview)
    db.commit()
    return interview_id
