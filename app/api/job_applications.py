"""TALVIORA AI M4 Job Hunt OS API -- companies, recruiter contacts, and job applications.

Same two boundaries app/api/job_hunt.py documents for itself: ownership is resolved
server-side (profile_id always comes from get_or_create_profile, never a request body), and a
row or reference belonging to another student answers 404, never 403, so an id cannot be
confirmed by probing. Three separate routers in one module -- /job-applications,
/companies, /recruiter-contacts -- because all three are this one feature's resources, the
same reasoning app/api/job_hunt.py groups listings, saved jobs, alerts and saved searches
under one file even though they are not all literally the same noun.
"""

import logging
from typing import List, Optional

from fastapi import APIRouter, Depends, Header, HTTPException, Query, status
from pydantic import AwareDatetime
from sqlalchemy.orm import Session

from app.api.deps import get_current_user, get_db
from app.api.idempotency_errors import idempotency_http_error
from app.models.user import User
from app.schemas.job_applications import (
    ActiveRemindersResponse,
    ApplicationAnalyticsRead,
    ApplicationInterviewRead,
    ApplicationReminderRead,
    CompanyCreate,
    CompanyRead,
    CompanyUpdate,
    InterviewCreate,
    InterviewUpdate,
    JobApplicationCreate,
    JobApplicationDeleteResult,
    JobApplicationRead,
    JobApplicationStatusEventRead,
    JobApplicationStatusUpdate,
    JobApplicationUpdate,
    NextActionDismissRequest,
    NextActionsResponse,
    RecruiterContactCreate,
    RecruiterContactRead,
    RecruiterContactUpdate,
    ReminderCreate,
    ReminderDeleteResult,
    ReminderSnooze,
    ReminderUpdate,
    UpcomingInterviewsResponse,
)
from app.services import idempotency
from app.services.job_applications import analytics, clock, interviews, next_actions, reminders, service
from app.services.job_applications.exceptions import (
    CompanyNotFoundError,
    DuplicateActiveApplicationError,
    InterviewNotCancellableError,
    InterviewNotFoundError,
    InvalidPeriodError,
    InvalidScheduleError,
    InvalidStatusTransitionError,
    InvalidUrlError,
    JobApplicationError,
    JobApplicationNotFoundError,
    JobDescriptionNotFoundError,
    JobResumeAnalysisNotFoundError,
    NextActionNotCurrentError,
    RecruiterContactNotFoundError,
    ReminderNotActiveError,
    ReminderNotFoundError,
    ResumeNotFoundError,
    TooManyActiveRemindersError,
)
from app.services.job_hunt.service import ListingNotFoundError
from app.services.profile_service import get_or_create_profile

logger = logging.getLogger(__name__)

companies_router = APIRouter(prefix="/companies", tags=["job-applications"])
recruiter_contacts_router = APIRouter(prefix="/recruiter-contacts", tags=["job-applications"])
job_applications_router = APIRouter(prefix="/job-applications", tags=["job-applications"])

_REFERENCE_NOT_FOUND = (
    CompanyNotFoundError,
    RecruiterContactNotFoundError,
    ResumeNotFoundError,
    JobDescriptionNotFoundError,
    JobResumeAnalysisNotFoundError,
    ListingNotFoundError,
)


# -- Companies --------------------------------------------------------------------------------


@companies_router.post("", response_model=CompanyRead, status_code=status.HTTP_201_CREATED)
def create_company(
    payload: CompanyCreate,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> CompanyRead:
    profile = get_or_create_profile(db, current_user)
    try:
        company = service.create_company(db, profile.id, **payload.model_dump())
    except InvalidUrlError as exc:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc))
    return CompanyRead.model_validate(company)


@companies_router.get("", response_model=List[CompanyRead])
def list_companies(
    limit: int = Query(default=20, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> List[CompanyRead]:
    profile = get_or_create_profile(db, current_user)
    companies = service.list_companies(db, profile.id, limit=limit, offset=offset)
    return [CompanyRead.model_validate(c) for c in companies]


@companies_router.get("/{company_id}", response_model=CompanyRead)
def get_company(
    company_id: int,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> CompanyRead:
    profile = get_or_create_profile(db, current_user)
    try:
        company = service.get_company(db, profile.id, company_id)
    except CompanyNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc))
    return CompanyRead.model_validate(company)


@companies_router.patch("/{company_id}", response_model=CompanyRead)
def update_company(
    company_id: int,
    payload: CompanyUpdate,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> CompanyRead:
    profile = get_or_create_profile(db, current_user)
    try:
        company = service.update_company(db, profile.id, company_id, **payload.model_dump())
    except CompanyNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc))
    except InvalidUrlError as exc:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc))
    return CompanyRead.model_validate(company)


@companies_router.delete("/{company_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_company(
    company_id: int,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> None:
    profile = get_or_create_profile(db, current_user)
    try:
        service.delete_company(db, profile.id, company_id)
    except CompanyNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc))


# -- Recruiter contacts -----------------------------------------------------------------------


@recruiter_contacts_router.post("", response_model=RecruiterContactRead, status_code=status.HTTP_201_CREATED)
def create_recruiter_contact(
    payload: RecruiterContactCreate,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> RecruiterContactRead:
    profile = get_or_create_profile(db, current_user)
    try:
        contact = service.create_recruiter_contact(db, profile.id, **payload.model_dump())
    except CompanyNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc))
    except InvalidUrlError as exc:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc))
    return RecruiterContactRead.model_validate(contact)


@recruiter_contacts_router.get("", response_model=List[RecruiterContactRead])
def list_recruiter_contacts(
    company_id: Optional[int] = Query(default=None),
    limit: int = Query(default=20, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> List[RecruiterContactRead]:
    profile = get_or_create_profile(db, current_user)
    contacts = service.list_recruiter_contacts(db, profile.id, company_id=company_id, limit=limit, offset=offset)
    return [RecruiterContactRead.model_validate(c) for c in contacts]


@recruiter_contacts_router.get("/{recruiter_contact_id}", response_model=RecruiterContactRead)
def get_recruiter_contact(
    recruiter_contact_id: int,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> RecruiterContactRead:
    profile = get_or_create_profile(db, current_user)
    try:
        contact = service.get_recruiter_contact(db, profile.id, recruiter_contact_id)
    except RecruiterContactNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc))
    return RecruiterContactRead.model_validate(contact)


@recruiter_contacts_router.patch("/{recruiter_contact_id}", response_model=RecruiterContactRead)
def update_recruiter_contact(
    recruiter_contact_id: int,
    payload: RecruiterContactUpdate,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> RecruiterContactRead:
    profile = get_or_create_profile(db, current_user)
    try:
        contact = service.update_recruiter_contact(db, profile.id, recruiter_contact_id, **payload.model_dump())
    except (RecruiterContactNotFoundError, CompanyNotFoundError) as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc))
    except InvalidUrlError as exc:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc))
    return RecruiterContactRead.model_validate(contact)


@recruiter_contacts_router.delete("/{recruiter_contact_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_recruiter_contact(
    recruiter_contact_id: int,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> None:
    profile = get_or_create_profile(db, current_user)
    try:
        service.delete_recruiter_contact(db, profile.id, recruiter_contact_id)
    except RecruiterContactNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc))


# -- Reminders, interviews, analytics, Next Actions (M4 Phase 3) ---------------------------
#
# Registered on job_applications_router BEFORE the /{application_id} routes further down, and
# the order is load-bearing: FastAPI tries routes in registration order, and
# GET /{application_id} would otherwise claim GET /analytics and GET /next-actions and answer
# them with a 422 for a non-integer id. tests/api/test_job_application_reminders.py pins this.
#
# Every handler stays thin: the service modules own the rules, and _domain_http_error maps
# their exceptions to status codes in one place.

_NOT_FOUND_ERRORS = (
    JobApplicationNotFoundError,
    ReminderNotFoundError,
    InterviewNotFoundError,
    RecruiterContactNotFoundError,
)
_CONFLICT_ERRORS = (
    ReminderNotActiveError,
    TooManyActiveRemindersError,
    InterviewNotCancellableError,
    NextActionNotCurrentError,
)
_UNPROCESSABLE_ERRORS = (InvalidScheduleError, InvalidUrlError, InvalidPeriodError)


def _domain_http_error(exc: JobApplicationError) -> HTTPException:
    if isinstance(exc, _NOT_FOUND_ERRORS):
        return HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc))
    if isinstance(exc, _CONFLICT_ERRORS):
        return HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc))
    if isinstance(exc, _UNPROCESSABLE_ERRORS):
        # The current Starlette name; HTTP_422_UNPROCESSABLE_ENTITY (still used by the Phase 2
        # handlers above) is deprecated and warns on every use.
        return HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=str(exc))
    raise exc


@job_applications_router.get("/reminders/active", response_model=ActiveRemindersResponse)
def list_active_reminders(
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> ActiveRemindersResponse:
    """Every pending or snoozed reminder, soonest first: the authoritative set each device
    reconciles its local alarms against, and checks a firing alarm against."""
    profile = get_or_create_profile(db, current_user)
    return reminders.list_active(db, profile.id)


@job_applications_router.get("/reminders/{reminder_id}", response_model=ApplicationReminderRead)
def get_reminder(
    reminder_id: int,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> ApplicationReminderRead:
    profile = get_or_create_profile(db, current_user)
    read = reminders.read_reminder(db, profile.id, reminder_id)
    if read is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Reminder {reminder_id} not found")
    return read


@job_applications_router.patch("/reminders/{reminder_id}", response_model=ApplicationReminderRead)
def update_reminder(
    reminder_id: int,
    payload: ReminderUpdate,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> ApplicationReminderRead:
    """Edit or reschedule. Naturally idempotent (it sets values), so no Idempotency-Key."""
    profile = get_or_create_profile(db, current_user)
    try:
        return reminders.update_reminder(db, profile.id, reminder_id, **payload.model_dump())
    except JobApplicationError as exc:
        raise _domain_http_error(exc)


@job_applications_router.post("/reminders/{reminder_id}/complete", response_model=ApplicationReminderRead)
def complete_reminder(
    reminder_id: int,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> ApplicationReminderRead:
    """Idempotent by the state machine itself: repeating it on a completed reminder is a 200
    with no second reminder_completed event."""
    profile = get_or_create_profile(db, current_user)
    try:
        return reminders.complete(db, profile.id, reminder_id)
    except JobApplicationError as exc:
        raise _domain_http_error(exc)


@job_applications_router.post("/reminders/{reminder_id}/cancel", response_model=ApplicationReminderRead)
def cancel_reminder(
    reminder_id: int,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> ApplicationReminderRead:
    profile = get_or_create_profile(db, current_user)
    try:
        return reminders.cancel(db, profile.id, reminder_id)
    except JobApplicationError as exc:
        raise _domain_http_error(exc)


@job_applications_router.post("/reminders/{reminder_id}/snooze", response_model=ApplicationReminderRead)
def snooze_reminder(
    reminder_id: int,
    payload: ReminderSnooze,
    idempotency_key: Optional[str] = Header(default=None, alias="Idempotency-Key"),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> ApplicationReminderRead:
    """Keyed, because a relative snooze is not naturally idempotent: a retried "snooze 60
    minutes" would otherwise push the alarm back a second time."""
    profile = get_or_create_profile(db, current_user)

    def perform() -> tuple[ApplicationReminderRead, int]:
        snoozed = reminders.snooze(
            db, profile.id, reminder_id, snooze_minutes=payload.snooze_minutes, snoozed_until=payload.snoozed_until
        )
        return snoozed, snoozed.id

    try:
        return idempotency.run_once(
            db,
            profile.id,
            operation="job_application.reminder.snooze",
            idempotency_key=idempotency_key,
            params={
                "reminder_id": reminder_id,
                "snooze_minutes": payload.snooze_minutes,
                "snoozed_until": clock.to_naive_utc(payload.snoozed_until).isoformat() if payload.snoozed_until else None,
            },
            perform=perform,
            read_back=lambda rid: reminders.read_reminder(db, profile.id, rid),
            result_kind="application_reminder",
        )
    except idempotency.IdempotencyError as exc:
        raise idempotency_http_error(exc, logger, "job_application.reminder.snooze")
    except JobApplicationError as exc:
        raise _domain_http_error(exc)


@job_applications_router.delete("/reminders/{reminder_id}", response_model=ReminderDeleteResult)
def delete_reminder(
    reminder_id: int,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> ReminderDeleteResult:
    """No feed event: the deleting device cancels its alarm from this response, and every
    other device drops it at its next reconciliation. A retry after a lost response is a 404,
    which a client treats as "already gone"."""
    profile = get_or_create_profile(db, current_user)
    try:
        deleted_id = reminders.delete(db, profile.id, reminder_id)
    except JobApplicationError as exc:
        raise _domain_http_error(exc)
    return ReminderDeleteResult(deleted_reminder_ids=[deleted_id])


@job_applications_router.get("/interviews/upcoming", response_model=UpcomingInterviewsResponse)
def list_upcoming_interviews(
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> UpcomingInterviewsResponse:
    """Pending-outcome interviews scheduled after now, across every application: the agenda,
    and the set each device arms interview alarms from."""
    profile = get_or_create_profile(db, current_user)
    return interviews.list_upcoming(db, profile.id)


@job_applications_router.get("/interviews/{interview_id}", response_model=ApplicationInterviewRead)
def get_interview(
    interview_id: int,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> ApplicationInterviewRead:
    profile = get_or_create_profile(db, current_user)
    read = interviews.read_interview(db, profile.id, interview_id)
    if read is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Interview {interview_id} not found")
    return read


@job_applications_router.patch("/interviews/{interview_id}", response_model=ApplicationInterviewRead)
def update_interview(
    interview_id: int,
    payload: InterviewUpdate,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> ApplicationInterviewRead:
    profile = get_or_create_profile(db, current_user)
    try:
        return interviews.update_interview(db, profile.id, interview_id, **payload.model_dump())
    except JobApplicationError as exc:
        raise _domain_http_error(exc)


@job_applications_router.post("/interviews/{interview_id}/cancel", response_model=ApplicationInterviewRead)
def cancel_interview(
    interview_id: int,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> ApplicationInterviewRead:
    profile = get_or_create_profile(db, current_user)
    try:
        return interviews.cancel(db, profile.id, interview_id)
    except JobApplicationError as exc:
        raise _domain_http_error(exc)


@job_applications_router.delete("/interviews/{interview_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_interview(
    interview_id: int,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> None:
    profile = get_or_create_profile(db, current_user)
    try:
        interviews.delete(db, profile.id, interview_id)
    except JobApplicationError as exc:
        raise _domain_http_error(exc)


@job_applications_router.get("/analytics", response_model=ApplicationAnalyticsRead)
def get_application_analytics(
    start: Optional[AwareDatetime] = Query(default=None, description="Period start, with a UTC offset"),
    end: Optional[AwareDatetime] = Query(default=None, description="Period end (exclusive), with a UTC offset"),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> ApplicationAnalyticsRead:
    """Historical cohort metrics for [start, end) plus the current pipeline. Defaults to the
    90 days ending now. Computed at request time from status history; nothing is cached."""
    profile = get_or_create_profile(db, current_user)
    try:
        return analytics.compute(db, profile.id, start=start, end=end)
    except JobApplicationError as exc:
        raise _domain_http_error(exc)


@job_applications_router.get("/next-actions", response_model=NextActionsResponse)
def list_next_actions(
    limit: int = Query(default=20, ge=1, le=100),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> NextActionsResponse:
    """Deterministic recommendations, most urgent first, with live dismissals applied. No AI
    call is made on this path, so it can neither slow down nor fail because of a provider."""
    profile = get_or_create_profile(db, current_user)
    return next_actions.list_actions(db, profile.id, limit=limit)


@job_applications_router.post("/next-actions/dismissals", status_code=status.HTTP_204_NO_CONTENT)
def dismiss_next_action(
    payload: NextActionDismissRequest,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> None:
    """Hide a recommendation until its inputs change. 409 if it is no longer current or its
    fingerprint differs from the one sent (the client's screen is stale). Repeating the same
    dismissal is a 204."""
    profile = get_or_create_profile(db, current_user)
    try:
        next_actions.dismiss(db, profile.id, **payload.model_dump())
    except JobApplicationError as exc:
        raise _domain_http_error(exc)


@job_applications_router.post(
    "/{application_id}/reminders", response_model=ApplicationReminderRead, status_code=status.HTTP_201_CREATED
)
def create_reminder(
    application_id: int,
    payload: ReminderCreate,
    idempotency_key: Optional[str] = Header(default=None, alias="Idempotency-Key"),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> ApplicationReminderRead:
    """Creates the reminder and its reminder_created event in one transaction. A replay under
    the same Idempotency-Key returns the first attempt's reminder and writes nothing -- no
    second reminder, no second event."""
    profile = get_or_create_profile(db, current_user)

    def perform() -> tuple[ApplicationReminderRead, int]:
        created = reminders.create(db, profile.id, application_id, **payload.model_dump())
        return created, created.id

    try:
        return idempotency.run_once(
            db,
            profile.id,
            operation="job_application.reminder.create",
            idempotency_key=idempotency_key,
            params={
                "application_id": application_id,
                "kind": payload.kind,
                "title": payload.title,
                "notes": payload.notes,
                # Normalised, so the same instant written with two offsets is the same request.
                "due_at": clock.to_naive_utc(payload.due_at).isoformat(),
            },
            perform=perform,
            read_back=lambda rid: reminders.read_reminder(db, profile.id, rid),
            result_kind="application_reminder",
        )
    except idempotency.IdempotencyError as exc:
        raise idempotency_http_error(exc, logger, "job_application.reminder.create")
    except JobApplicationError as exc:
        raise _domain_http_error(exc)


@job_applications_router.get("/{application_id}/reminders", response_model=List[ApplicationReminderRead])
def list_application_reminders(
    application_id: int,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> List[ApplicationReminderRead]:
    """The application's whole reminder history, active and finished."""
    profile = get_or_create_profile(db, current_user)
    try:
        return reminders.list_for_application(db, profile.id, application_id)
    except JobApplicationError as exc:
        raise _domain_http_error(exc)


@job_applications_router.post(
    "/{application_id}/interviews", response_model=ApplicationInterviewRead, status_code=status.HTTP_201_CREATED
)
def create_interview(
    application_id: int,
    payload: InterviewCreate,
    idempotency_key: Optional[str] = Header(default=None, alias="Idempotency-Key"),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> ApplicationInterviewRead:
    profile = get_or_create_profile(db, current_user)

    def perform() -> tuple[ApplicationInterviewRead, int]:
        created = interviews.create(db, profile.id, application_id, **payload.model_dump())
        return created, created.id

    params = payload.model_dump()
    if payload.scheduled_at is not None:
        params["scheduled_at"] = clock.to_naive_utc(payload.scheduled_at).isoformat()
    params["application_id"] = application_id
    try:
        return idempotency.run_once(
            db,
            profile.id,
            operation="job_application.interview.create",
            idempotency_key=idempotency_key,
            params=params,
            perform=perform,
            read_back=lambda rid: interviews.read_interview(db, profile.id, rid),
            result_kind="application_interview",
        )
    except idempotency.IdempotencyError as exc:
        raise idempotency_http_error(exc, logger, "job_application.interview.create")
    except JobApplicationError as exc:
        raise _domain_http_error(exc)


@job_applications_router.get("/{application_id}/interviews", response_model=List[ApplicationInterviewRead])
def list_application_interviews(
    application_id: int,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> List[ApplicationInterviewRead]:
    profile = get_or_create_profile(db, current_user)
    try:
        return interviews.list_for_application(db, profile.id, application_id)
    except JobApplicationError as exc:
        raise _domain_http_error(exc)


# -- Job applications ---------------------------------------------------------------------


@job_applications_router.post("", response_model=JobApplicationRead, status_code=status.HTTP_201_CREATED)
def create_job_application(
    payload: JobApplicationCreate,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> JobApplicationRead:
    profile = get_or_create_profile(db, current_user)
    try:
        application = service.create_job_application(db, profile.id, **payload.model_dump())
    except _REFERENCE_NOT_FOUND as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc))
    except InvalidUrlError as exc:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc))
    except DuplicateActiveApplicationError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={"message": str(exc), "existing_application_id": exc.existing_application_id},
        )
    return JobApplicationRead.model_validate(application)


@job_applications_router.get("", response_model=List[JobApplicationRead])
def list_job_applications(
    status_filter: Optional[str] = Query(default=None, alias="status"),
    limit: int = Query(default=20, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> List[JobApplicationRead]:
    profile = get_or_create_profile(db, current_user)
    applications = service.list_job_applications(db, profile.id, status=status_filter, limit=limit, offset=offset)
    return [JobApplicationRead.model_validate(a) for a in applications]


@job_applications_router.get("/{application_id}", response_model=JobApplicationRead)
def get_job_application(
    application_id: int,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> JobApplicationRead:
    profile = get_or_create_profile(db, current_user)
    try:
        application = service.get_job_application(db, profile.id, application_id)
    except JobApplicationNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc))
    return JobApplicationRead.model_validate(application)


@job_applications_router.patch("/{application_id}", response_model=JobApplicationRead)
def update_job_application(
    application_id: int,
    payload: JobApplicationUpdate,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> JobApplicationRead:
    profile = get_or_create_profile(db, current_user)
    try:
        application = service.update_job_application(db, profile.id, application_id, **payload.model_dump())
    except (JobApplicationNotFoundError, CompanyNotFoundError, ResumeNotFoundError) as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc))
    except InvalidUrlError as exc:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc))
    return JobApplicationRead.model_validate(application)


@job_applications_router.delete("/{application_id}", response_model=JobApplicationDeleteResult)
def delete_job_application(
    application_id: int,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> JobApplicationDeleteResult:
    profile = get_or_create_profile(db, current_user)
    try:
        deleted = service.delete_job_application(db, profile.id, application_id)
    except JobApplicationNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc))
    return JobApplicationDeleteResult(
        deleted_reminder_ids=deleted.reminder_ids, deleted_interview_ids=deleted.interview_ids
    )


@job_applications_router.post("/{application_id}/status", response_model=JobApplicationRead)
def transition_job_application_status(
    application_id: int,
    payload: JobApplicationStatusUpdate,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> JobApplicationRead:
    profile = get_or_create_profile(db, current_user)
    try:
        application = service.transition_job_application_status(
            db, profile.id, application_id, to_status=payload.to_status, note=payload.note
        )
    except JobApplicationNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc))
    except InvalidStatusTransitionError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc))
    return JobApplicationRead.model_validate(application)


@job_applications_router.get("/{application_id}/status-history", response_model=List[JobApplicationStatusEventRead])
def get_job_application_status_history(
    application_id: int,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> List[JobApplicationStatusEventRead]:
    profile = get_or_create_profile(db, current_user)
    try:
        events = service.get_status_history(db, profile.id, application_id)
    except JobApplicationNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc))
    return [JobApplicationStatusEventRead.model_validate(e) for e in events]
