"""TALVIORA AI M4 Job Hunt OS API -- companies, recruiter contacts, and job applications.

Same two boundaries app/api/job_hunt.py documents for itself: ownership is resolved
server-side (profile_id always comes from get_or_create_profile, never a request body), and a
row or reference belonging to another student answers 404, never 403, so an id cannot be
confirmed by probing. Three separate routers in one module -- /job-applications,
/companies, /recruiter-contacts -- because all three are this one feature's resources, the
same reasoning app/api/job_hunt.py groups listings, saved jobs, alerts and saved searches
under one file even though they are not all literally the same noun.
"""

from typing import List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy.orm import Session

from app.api.deps import get_current_user, get_db
from app.models.user import User
from app.schemas.job_applications import (
    CompanyCreate,
    CompanyRead,
    CompanyUpdate,
    JobApplicationCreate,
    JobApplicationDeleteResult,
    JobApplicationRead,
    JobApplicationStatusEventRead,
    JobApplicationStatusUpdate,
    JobApplicationUpdate,
    RecruiterContactCreate,
    RecruiterContactRead,
    RecruiterContactUpdate,
)
from app.services.job_applications import service
from app.services.job_applications.exceptions import (
    CompanyNotFoundError,
    DuplicateActiveApplicationError,
    InvalidStatusTransitionError,
    InvalidUrlError,
    JobApplicationNotFoundError,
    JobDescriptionNotFoundError,
    JobResumeAnalysisNotFoundError,
    RecruiterContactNotFoundError,
    ResumeNotFoundError,
)
from app.services.job_hunt.service import ListingNotFoundError
from app.services.profile_service import get_or_create_profile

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
        deleted_reminder_ids = service.delete_job_application(db, profile.id, application_id)
    except JobApplicationNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc))
    return JobApplicationDeleteResult(deleted_reminder_ids=deleted_reminder_ids)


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
