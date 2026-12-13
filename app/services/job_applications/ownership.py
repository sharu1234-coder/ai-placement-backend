"""Explicit ownership validation for every resource a JobApplication (or one of its nested
rows) can link to -- Phase 1 Revision 1 correction 6.

Every create/update call that accepts one of these ids in its request body must call the
matching function here before the id is stored, closing an IDOR-via-reference gap that is
distinct from ordinary route IDOR: the *route* resource (the JobApplication itself) was
already profile-scoped in its own query, but a foreign id supplied inside the request body is
not, unless something explicitly checks it.

Each function either returns the row or raises one of app.services.job_applications
.exceptions' *NotFoundError classes -- never a forbidden error, matching this codebase's
existing discipline (see job_hunt.service.assert_listing_visible's own docstring).
"""

from sqlalchemy.orm import Session

from app.models.company import Company
from app.models.job_description import JobDescription
from app.models.job_listing import JobListing
from app.models.job_resume_analysis import JobResumeAnalysis
from app.models.recruiter_contact import RecruiterContact
from app.models.resume import Resume
from app.services.job_applications.exceptions import (
    CompanyNotFoundError,
    JobDescriptionNotFoundError,
    JobResumeAnalysisNotFoundError,
    RecruiterContactNotFoundError,
    ResumeNotFoundError,
)
from app.services.job_hunt.service import ListingNotFoundError, assert_listing_visible


def assert_owned_company(db: Session, profile_id: int, company_id: int) -> Company:
    company = db.query(Company).filter(Company.id == company_id, Company.profile_id == profile_id).first()
    if company is None:
        raise CompanyNotFoundError(f"Company {company_id} not found")
    return company


def assert_owned_recruiter(db: Session, profile_id: int, recruiter_contact_id: int) -> RecruiterContact:
    contact = (
        db.query(RecruiterContact)
        .filter(RecruiterContact.id == recruiter_contact_id, RecruiterContact.profile_id == profile_id)
        .first()
    )
    if contact is None:
        raise RecruiterContactNotFoundError(f"Recruiter contact {recruiter_contact_id} not found")
    return contact


def assert_owned_resume(db: Session, profile_id: int, resume_id: int) -> Resume:
    """Same ownership filter job_hunt.service already uses for resume_id elsewhere in this
    codebase (Resume.id == resume_id, Resume.profile_id == profile_id) -- reused, not
    reinvented."""
    resume = db.query(Resume).filter(Resume.id == resume_id, Resume.profile_id == profile_id).first()
    if resume is None:
        raise ResumeNotFoundError(f"Resume {resume_id} not found")
    return resume


def assert_owned_job_description(db: Session, profile_id: int, jd_id: int) -> JobDescription:
    """job_descriptions.profile_id is nullable on the model (set only for a JD parsed on
    behalf of a signed-in student). A NULL-owner JD is nobody's to link, not everybody's, so
    the match below is strict equality -- it is never satisfied by NULL, on either side."""
    jd = db.query(JobDescription).filter(JobDescription.id == jd_id, JobDescription.profile_id == profile_id).first()
    if jd is None:
        raise JobDescriptionNotFoundError(f"Job description {jd_id} not found")
    return jd


def assert_owned_job_resume_analysis(db: Session, profile_id: int, analysis_id: int) -> JobResumeAnalysis:
    analysis = (
        db.query(JobResumeAnalysis)
        .filter(JobResumeAnalysis.id == analysis_id, JobResumeAnalysis.profile_id == profile_id)
        .first()
    )
    if analysis is None:
        raise JobResumeAnalysisNotFoundError(f"ATS analysis {analysis_id} not found")
    return analysis


def assert_visible_listing(db: Session, profile_id: int, listing_id: int) -> JobListing:
    """job_listings has mixed ownership (public provider rows readable by anyone; manually
    created rows readable only by their creator), so this reuses
    job_hunt.service.assert_listing_visible verbatim rather than re-deriving that rule --
    exactly the fetch-then-check idiom job_hunt.service.get_listing_for_profile already uses."""
    listing = db.get(JobListing, listing_id)
    if listing is None:
        raise ListingNotFoundError(f"Job listing {listing_id} not found")
    assert_listing_visible(listing, profile_id)
    return listing
