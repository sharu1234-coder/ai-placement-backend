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


class ReminderNotFoundError(JobApplicationError):
    pass


class InterviewNotFoundError(JobApplicationError):
    pass


class ReminderNotActiveError(JobApplicationError):
    """A lifecycle action that needs a pending or snoozed reminder reached a completed or
    cancelled one. Completed and cancelled are terminal: they are the reminder's history, and
    rescheduling one would resurrect an alarm the student already finished with."""


class TooManyActiveRemindersError(JobApplicationError):
    pass


class InvalidScheduleError(JobApplicationError):
    """A due/snooze/interview time outside the window this feature accepts. Raised as a 422,
    the same class of error as a malformed field, because it is one."""


class InvalidPeriodError(JobApplicationError):
    """An analytics period that is empty, reversed, or longer than the service accepts."""


class InterviewNotCancellableError(JobApplicationError):
    """Cancelling an interview whose outcome is already recorded (passed, failed, no_show)."""


class NextActionNotCurrentError(JobApplicationError):
    """A dismissal named a recommendation that is not being made right now, or whose inputs
    have changed since the client last saw it (the fingerprint no longer matches)."""


class DuplicateActiveApplicationError(JobApplicationError):
    """Raised when uq_job_application_active_per_listing (Phase 1 section 3) rejects a second
    concurrently active application against the same listing. existing_application_id lets the
    caller point the student at the application already in flight rather than just saying no."""

    def __init__(self, message: str, *, existing_application_id: int):
        super().__init__(message)
        self.existing_application_id = existing_application_id
