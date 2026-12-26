"""TALVIORA AI M4 -- core Company, RecruiterContact and JobApplication service.

Additive and separate from app/services/job_hunt (Phase 1 decision 1): nothing here touches
SavedJob, job search, matching, alerts, or the M3 ATS scoring logic. Every ownership check a
create/update call needs goes through app.services.job_applications.ownership rather than an
inline query here, so the rule lives in exactly one place.
"""

import datetime
from typing import NamedTuple, Optional

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.models.application_interview import ApplicationInterview
from app.models.application_reminder import ApplicationReminder
from app.models.company import Company
from app.models.job_application import JobApplication, JobApplicationStatusEvent
from app.models.recruiter_contact import RecruiterContact
from app.services.job_applications import ownership
from app.services.job_applications.exceptions import (
    DuplicateActiveApplicationError,
    InvalidUrlError,
    JobApplicationNotFoundError,
)
from app.services.job_applications.transitions import assert_valid_transition
from app.services.job_hunt import normalization

_MAX_URL_LENGTH = 1000


def _utcnow() -> datetime.datetime:
    """Naive UTC -- matches every M4 model's own column default. See app/models/saved_job.py's
    class docstring for why naive (not aware) is the corrected convention."""
    return datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None)


def _validated_url(url: Optional[str], *, field: str) -> Optional[str]:
    """None/blank stays None. A non-empty value must survive job_hunt.normalization
    .safe_external_url -- the same SSRF-hardened allowlist job_listings.url and every other
    externally-followed link in this codebase goes through. Every M4 URL field is always
    student-typed, never provider-ingested, so a bad one is reported back rather than dropped
    silently (the ingestion module's behaviour for a provider feed, not for a person)."""
    if url is None or not url.strip():
        return None
    safe_url = normalization.safe_external_url(url)
    if safe_url is None:
        raise InvalidUrlError(
            f"That {field} could not be saved. Enter a full http:// or https:// web address, "
            "or leave it empty."
        )
    if len(safe_url) > _MAX_URL_LENGTH:
        raise InvalidUrlError(f"That {field} is too long to save.")
    return safe_url


# --------------------------------------------------------------------------------- companies


def create_company(
    db: Session,
    profile_id: int,
    *,
    name: str,
    website: Optional[str] = None,
    industry: Optional[str] = None,
    notes: Optional[str] = None,
) -> Company:
    company = Company(
        profile_id=profile_id,
        name=name,
        website=_validated_url(website, field="website"),
        industry=industry,
        notes=notes,
    )
    db.add(company)
    db.commit()
    db.refresh(company)
    return company


def list_companies(db: Session, profile_id: int, *, limit: int = 20, offset: int = 0) -> list[Company]:
    return (
        db.query(Company)
        .filter(Company.profile_id == profile_id)
        .order_by(Company.name)
        .offset(offset)
        .limit(limit)
        .all()
    )


def get_company(db: Session, profile_id: int, company_id: int) -> Company:
    return ownership.assert_owned_company(db, profile_id, company_id)


def update_company(
    db: Session,
    profile_id: int,
    company_id: int,
    *,
    name: Optional[str] = None,
    website: Optional[str] = None,
    industry: Optional[str] = None,
    notes: Optional[str] = None,
    clear_website: bool = False,
    clear_industry: bool = False,
    clear_notes: bool = False,
) -> Company:
    company = ownership.assert_owned_company(db, profile_id, company_id)
    if name is not None:
        company.name = name
    if website is not None:
        company.website = _validated_url(website, field="website")
    elif clear_website:
        company.website = None
    if industry is not None:
        company.industry = industry
    elif clear_industry:
        company.industry = None
    if notes is not None:
        company.notes = notes
    elif clear_notes:
        company.notes = None
    company.updated_at = _utcnow()
    db.commit()
    db.refresh(company)
    return company


def delete_company(db: Session, profile_id: int, company_id: int) -> None:
    company = ownership.assert_owned_company(db, profile_id, company_id)
    # recruiter_contacts.company_id and job_applications.company_id are both SET NULL -- no
    # explicit detach is needed before this delete on either engine.
    db.delete(company)
    db.commit()


# --------------------------------------------------------------------------- recruiter contacts


def create_recruiter_contact(
    db: Session,
    profile_id: int,
    *,
    name: str,
    company_id: Optional[int] = None,
    email: Optional[str] = None,
    phone: Optional[str] = None,
    role_title: Optional[str] = None,
    linkedin_url: Optional[str] = None,
    notes: Optional[str] = None,
) -> RecruiterContact:
    if company_id is not None:
        ownership.assert_owned_company(db, profile_id, company_id)
    contact = RecruiterContact(
        profile_id=profile_id,
        company_id=company_id,
        name=name,
        email=email,
        phone=phone,
        role_title=role_title,
        linkedin_url=_validated_url(linkedin_url, field="LinkedIn link"),
        notes=notes,
    )
    db.add(contact)
    db.commit()
    db.refresh(contact)
    return contact


def list_recruiter_contacts(
    db: Session, profile_id: int, *, company_id: Optional[int] = None, limit: int = 20, offset: int = 0
) -> list[RecruiterContact]:
    query = db.query(RecruiterContact).filter(RecruiterContact.profile_id == profile_id)
    if company_id is not None:
        query = query.filter(RecruiterContact.company_id == company_id)
    return query.order_by(RecruiterContact.name).offset(offset).limit(limit).all()


def get_recruiter_contact(db: Session, profile_id: int, recruiter_contact_id: int) -> RecruiterContact:
    return ownership.assert_owned_recruiter(db, profile_id, recruiter_contact_id)


def update_recruiter_contact(
    db: Session,
    profile_id: int,
    recruiter_contact_id: int,
    *,
    name: Optional[str] = None,
    company_id: Optional[int] = None,
    email: Optional[str] = None,
    phone: Optional[str] = None,
    role_title: Optional[str] = None,
    linkedin_url: Optional[str] = None,
    notes: Optional[str] = None,
    clear_company: bool = False,
    clear_email: bool = False,
    clear_phone: bool = False,
    clear_role_title: bool = False,
    clear_linkedin_url: bool = False,
    clear_notes: bool = False,
) -> RecruiterContact:
    contact = ownership.assert_owned_recruiter(db, profile_id, recruiter_contact_id)
    if name is not None:
        contact.name = name
    if company_id is not None:
        ownership.assert_owned_company(db, profile_id, company_id)
        contact.company_id = company_id
    elif clear_company:
        contact.company_id = None
    if email is not None:
        contact.email = email
    elif clear_email:
        contact.email = None
    if phone is not None:
        contact.phone = phone
    elif clear_phone:
        contact.phone = None
    if role_title is not None:
        contact.role_title = role_title
    elif clear_role_title:
        contact.role_title = None
    if linkedin_url is not None:
        contact.linkedin_url = _validated_url(linkedin_url, field="LinkedIn link")
    elif clear_linkedin_url:
        contact.linkedin_url = None
    if notes is not None:
        contact.notes = notes
    elif clear_notes:
        contact.notes = None
    contact.updated_at = _utcnow()
    db.commit()
    db.refresh(contact)
    return contact


def delete_recruiter_contact(db: Session, profile_id: int, recruiter_contact_id: int) -> None:
    contact = ownership.assert_owned_recruiter(db, profile_id, recruiter_contact_id)
    # application_interviews.recruiter_contact_id is SET NULL -- no explicit detach needed.
    db.delete(contact)
    db.commit()


# --------------------------------------------------------------------------- job applications


def _assert_referenced_resources_owned(
    db: Session,
    profile_id: int,
    *,
    job_listing_id: Optional[int],
    job_description_id: Optional[int],
    job_resume_analysis_id: Optional[int],
    resume_id: Optional[int],
    company_id: Optional[int],
) -> None:
    """Phase 1 Revision 1 correction 6: every linked resource is ownership-validated before
    any of these ids is stored, not just the JobApplication route resource itself."""
    if job_listing_id is not None:
        ownership.assert_visible_listing(db, profile_id, job_listing_id)
    if job_description_id is not None:
        ownership.assert_owned_job_description(db, profile_id, job_description_id)
    if job_resume_analysis_id is not None:
        ownership.assert_owned_job_resume_analysis(db, profile_id, job_resume_analysis_id)
    if resume_id is not None:
        ownership.assert_owned_resume(db, profile_id, resume_id)
    if company_id is not None:
        ownership.assert_owned_company(db, profile_id, company_id)


def create_job_application(
    db: Session,
    profile_id: int,
    *,
    role_title: str,
    company_name: str,
    status: str = "saved",
    source: str = "manual",
    job_listing_id: Optional[int] = None,
    job_description_id: Optional[int] = None,
    job_resume_analysis_id: Optional[int] = None,
    resume_id: Optional[int] = None,
    company_id: Optional[int] = None,
    location: Optional[str] = None,
    work_mode: Optional[str] = None,
    job_url: Optional[str] = None,
    notes: Optional[str] = None,
) -> JobApplication:
    _assert_referenced_resources_owned(
        db,
        profile_id,
        job_listing_id=job_listing_id,
        job_description_id=job_description_id,
        job_resume_analysis_id=job_resume_analysis_id,
        resume_id=resume_id,
        company_id=company_id,
    )
    now = _utcnow()
    application = JobApplication(
        profile_id=profile_id,
        job_listing_id=job_listing_id,
        job_description_id=job_description_id,
        job_resume_analysis_id=job_resume_analysis_id,
        resume_id=resume_id,
        company_id=company_id,
        role_title=role_title,
        company_name=company_name,
        location=location,
        work_mode=work_mode,
        job_url=_validated_url(job_url, field="job link"),
        status=status,
        source=source,
        applied_at=now if status == "applied" else None,
        notes=notes,
        created_at=now,
        updated_at=now,
    )
    db.add(application)
    try:
        # The initial status event belongs in the same transaction as the row that makes it
        # true -- a crash between the two must never leave a JobApplication with no history
        # at all, which would make the append-only invariant a lie from the first row on.
        db.flush()
        db.add(JobApplicationStatusEvent(job_application_id=application.id, from_status=None, to_status=status, changed_at=now))
        db.commit()
    except IntegrityError:
        db.rollback()
        if job_listing_id is not None:
            existing = (
                db.query(JobApplication)
                .filter(
                    JobApplication.profile_id == profile_id,
                    JobApplication.job_listing_id == job_listing_id,
                    JobApplication.status.notin_(("rejected", "withdrawn")),
                )
                .first()
            )
            if existing is not None:
                raise DuplicateActiveApplicationError(
                    "You already have an active application for this listing.",
                    existing_application_id=existing.id,
                ) from None
        raise
    db.refresh(application)
    return application


def get_job_application(db: Session, profile_id: int, application_id: int) -> JobApplication:
    application = (
        db.query(JobApplication)
        .filter(JobApplication.id == application_id, JobApplication.profile_id == profile_id)
        .first()
    )
    if application is None:
        raise JobApplicationNotFoundError(f"Job application {application_id} not found")
    return application


def list_job_applications(
    db: Session, profile_id: int, *, status: Optional[str] = None, limit: int = 20, offset: int = 0
) -> list[JobApplication]:
    query = db.query(JobApplication).filter(JobApplication.profile_id == profile_id)
    if status is not None:
        query = query.filter(JobApplication.status == status)
    return query.order_by(JobApplication.updated_at.desc()).offset(offset).limit(limit).all()


def update_job_application(
    db: Session,
    profile_id: int,
    application_id: int,
    *,
    notes: Optional[str] = None,
    location: Optional[str] = None,
    work_mode: Optional[str] = None,
    job_url: Optional[str] = None,
    company_id: Optional[int] = None,
    resume_id: Optional[int] = None,
    clear_notes: bool = False,
    clear_location: bool = False,
    clear_work_mode: bool = False,
    clear_job_url: bool = False,
    clear_company: bool = False,
    clear_resume: bool = False,
) -> JobApplication:
    """Everything except status (Phase 1 section 7: status moves only through
    transition_job_application_status, which is the only path that writes a
    JobApplicationStatusEvent)."""
    application = get_job_application(db, profile_id, application_id)
    if company_id is not None:
        ownership.assert_owned_company(db, profile_id, company_id)
        application.company_id = company_id
    elif clear_company:
        application.company_id = None
    if resume_id is not None:
        ownership.assert_owned_resume(db, profile_id, resume_id)
        application.resume_id = resume_id
    elif clear_resume:
        application.resume_id = None
    if notes is not None:
        application.notes = notes
    elif clear_notes:
        application.notes = None
    if location is not None:
        application.location = location
    elif clear_location:
        application.location = None
    if work_mode is not None:
        application.work_mode = work_mode
    elif clear_work_mode:
        application.work_mode = None
    if job_url is not None:
        application.job_url = _validated_url(job_url, field="job link")
    elif clear_job_url:
        application.job_url = None
    application.updated_at = _utcnow()
    db.commit()
    db.refresh(application)
    return application


def transition_job_application_status(
    db: Session, profile_id: int, application_id: int, *, to_status: str, note: Optional[str] = None
) -> JobApplication:
    """The only path that ever changes JobApplication.status. Phase 1 section 2: an attempt to
    move to the status already in place is a no-op (no new event row); anything else must be a
    valid edge in app.services.job_applications.transitions.JOB_APPLICATION_TRANSITIONS."""
    application = get_job_application(db, profile_id, application_id)
    if to_status == application.status:
        return application
    assert_valid_transition(application.status, to_status)
    now = _utcnow()
    db.add(
        JobApplicationStatusEvent(
            job_application_id=application.id,
            from_status=application.status,
            to_status=to_status,
            note=note,
            changed_at=now,
        )
    )
    application.status = to_status
    if to_status == "applied" and application.applied_at is None:
        application.applied_at = now
    application.updated_at = now
    db.commit()
    db.refresh(application)
    return application


def get_status_history(db: Session, profile_id: int, application_id: int) -> list[JobApplicationStatusEvent]:
    get_job_application(db, profile_id, application_id)  # 404s if not owned
    return (
        db.query(JobApplicationStatusEvent)
        .filter(JobApplicationStatusEvent.job_application_id == application_id)
        .order_by(JobApplicationStatusEvent.changed_at)
        .all()
    )


class DeletedApplicationChildren(NamedTuple):
    reminder_ids: list[int]
    interview_ids: list[int]


def delete_job_application(db: Session, profile_id: int, application_id: int) -> DeletedApplicationChildren:
    """Delete an application and everything nested under it, in an explicit, FK-safe order --
    matching this codebase's convention of never relying on ondelete="CASCADE" (see
    app/models/job_application.py).

    Returns the ids of every reminder and interview that was deleted, so the API layer can hand
    them back to the client: Phase 1 Revision 1 correction 8 / Revision 2 section 5.3.2 -- a
    DB-level delete has no way to reach into an Android device's AlarmManager, so the client
    needs an authoritative list of which local alarms to cancel (M4 Phase 3 arms one ahead of
    each upcoming interview as well as for each reminder).
    """
    application = get_job_application(db, profile_id, application_id)
    reminder_ids = [
        row.id
        for row in db.query(ApplicationReminder.id)
        .filter(ApplicationReminder.job_application_id == application.id)
        .all()
    ]
    interview_ids = [
        row.id
        for row in db.query(ApplicationInterview.id)
        .filter(ApplicationInterview.job_application_id == application.id)
        .all()
    ]
    db.query(ApplicationInterview).filter(ApplicationInterview.job_application_id == application.id).delete(
        synchronize_session=False
    )
    db.query(ApplicationReminder).filter(ApplicationReminder.job_application_id == application.id).delete(
        synchronize_session=False
    )
    db.query(JobApplicationStatusEvent).filter(
        JobApplicationStatusEvent.job_application_id == application.id
    ).delete(synchronize_session=False)
    db.delete(application)
    db.commit()
    return DeletedApplicationChildren(reminder_ids=reminder_ids, interview_ids=interview_ids)
