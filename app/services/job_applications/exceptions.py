"""Domain errors for TALVIORA AI M4 Job Hunt OS.

Every "not found" here, including the ones that really mean "exists but is not yours", is
deliberate -- matching app/services/job_hunt/service.py's ListingNotFoundError precedent (which
this package reuses directly for job_listing_id rather than redefining it). Answering "that
exists but is not yours" with a forbidden error would confirm another student's id by probing;
a 404 looks identical whether the row never existed or simply is not this profile's.
"""


class JobApplicationError(Exception):
    """Base for every error this package raises."""


class JobApplicationNotFoundError(JobApplicationError):
    pass


class CompanyNotFoundError(JobApplicationError):
    pass


class RecruiterContactNotFoundError(JobApplicationError):
    pass


class ResumeNotFoundError(JobApplicationError):
    pass


class JobDescriptionNotFoundError(JobApplicationError):
    pass


class JobResumeAnalysisNotFoundError(JobApplicationError):
    pass


class InvalidStatusTransitionError(JobApplicationError):
    pass


class InvalidUrlError(JobApplicationError):
    pass


class DuplicateActiveApplicationError(JobApplicationError):
    """Raised when uq_job_application_active_per_listing (Phase 1 section 3) rejects a second
    concurrently active application against the same listing. existing_application_id lets the
    caller point the student at the application already in flight rather than just saying no."""

    def __init__(self, message: str, *, existing_application_id: int):
        super().__init__(message)
        self.existing_application_id = existing_application_id
