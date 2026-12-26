"""Request/response shapes for TALVIORA AI M4 Job Hunt OS.

Literal types on every enumerated field for the same reason app/schemas/job_hunt.py gives:
FastAPI rejects an unknown status with a 422 before any handler runs, so the service layer
never has to re-validate what the schema already guarantees.
"""

import datetime
from typing import Dict, List, Literal, Optional

from pydantic import AwareDatetime, BaseModel, Field, model_validator

JobApplicationStatus = Literal[
    "saved", "interested", "preparing", "applied", "assessment", "interview",
    "offer", "rejected", "withdrawn", "on_hold",
]
JobApplicationSource = Literal["job_listing", "manual"]

# M4 Phase 3. The value lists mirror app/models/application_reminder.py and
# app/models/application_interview.py exactly; a test pins each pair together.
ReminderKind = Literal["follow_up", "deadline", "custom"]
ReminderStatus = Literal["pending", "completed", "snoozed", "cancelled"]
InterviewType = Literal[
    "phone_screen", "technical", "hr", "managerial", "behavioral", "assessment", "panel", "final", "other",
]
InterviewMode = Literal["phone", "video", "onsite", "online_assessment"]
InterviewOutcome = Literal["pending", "passed", "failed", "cancelled", "no_show"]
NextActionType = Literal[
    "complete_overdue_reminder",
    "prepare_for_interview",
    "review_offer",
    "follow_up_application",
    "revisit_pipeline",
    "start_pipeline",
]
NextActionSubjectType = Literal["job_application", "application_interview", "application_reminder", "profile"]
NextActionPriority = Literal["high", "medium", "low"]

# Request models strip surrounding whitespace, so "   " fails min_length=1 instead of being
# stored as a blank title.
_REQUEST_CONFIG = {"str_strip_whitespace": True}


# -- Companies --------------------------------------------------------------------------------


class CompanyCreate(BaseModel):
    name: str = Field(min_length=1, max_length=300)
    website: Optional[str] = Field(default=None, max_length=1000)
    industry: Optional[str] = Field(default=None, max_length=200)
    notes: Optional[str] = None


class CompanyUpdate(BaseModel):
    name: Optional[str] = Field(default=None, min_length=1, max_length=300)
    website: Optional[str] = Field(default=None, max_length=1000)
    industry: Optional[str] = Field(default=None, max_length=200)
    notes: Optional[str] = None
    clear_website: bool = False
    clear_industry: bool = False
    clear_notes: bool = False


class CompanyRead(BaseModel):
    id: int
    name: str
    website: Optional[str] = None
    industry: Optional[str] = None
    notes: Optional[str] = None
    created_at: datetime.datetime
    updated_at: datetime.datetime

    model_config = {"from_attributes": True}


# -- Recruiter contacts -----------------------------------------------------------------------


class RecruiterContactCreate(BaseModel):
    name: str = Field(min_length=1, max_length=300)
    company_id: Optional[int] = None
    email: Optional[str] = Field(default=None, max_length=255)
    phone: Optional[str] = Field(default=None, max_length=50)
    role_title: Optional[str] = Field(default=None, max_length=200)
    linkedin_url: Optional[str] = Field(default=None, max_length=1000)
    notes: Optional[str] = None


class RecruiterContactUpdate(BaseModel):
    name: Optional[str] = Field(default=None, min_length=1, max_length=300)
    company_id: Optional[int] = None
    email: Optional[str] = Field(default=None, max_length=255)
    phone: Optional[str] = Field(default=None, max_length=50)
    role_title: Optional[str] = Field(default=None, max_length=200)
    linkedin_url: Optional[str] = Field(default=None, max_length=1000)
    notes: Optional[str] = None
    clear_company: bool = False
    clear_email: bool = False
    clear_phone: bool = False
    clear_role_title: bool = False
    clear_linkedin_url: bool = False
    clear_notes: bool = False


class RecruiterContactRead(BaseModel):
    id: int
    company_id: Optional[int] = None
    name: str
    email: Optional[str] = None
    phone: Optional[str] = None
    role_title: Optional[str] = None
    linkedin_url: Optional[str] = None
    notes: Optional[str] = None
    created_at: datetime.datetime
    updated_at: datetime.datetime

    model_config = {"from_attributes": True}


# -- Job applications ---------------------------------------------------------------------


class JobApplicationCreate(BaseModel):
    role_title: str = Field(min_length=1, max_length=300)
    company_name: str = Field(min_length=1, max_length=300)
    status: JobApplicationStatus = "saved"
    source: JobApplicationSource = "manual"
    job_listing_id: Optional[int] = None
    job_description_id: Optional[int] = None
    job_resume_analysis_id: Optional[int] = None
    resume_id: Optional[int] = None
    company_id: Optional[int] = None
    location: Optional[str] = Field(default=None, max_length=300)
    work_mode: Optional[str] = Field(default=None, max_length=20)
    job_url: Optional[str] = Field(default=None, max_length=1000)
    notes: Optional[str] = None


class JobApplicationUpdate(BaseModel):
    """Status is deliberately absent -- it only ever moves through POST .../status (Phase 1
    section 7), which is the one path that also writes an append-only history row."""

    notes: Optional[str] = None
    location: Optional[str] = Field(default=None, max_length=300)
    work_mode: Optional[str] = Field(default=None, max_length=20)
    job_url: Optional[str] = Field(default=None, max_length=1000)
    company_id: Optional[int] = None
    resume_id: Optional[int] = None
    clear_notes: bool = False
    clear_location: bool = False
    clear_work_mode: bool = False
    clear_job_url: bool = False
    clear_company: bool = False
    clear_resume: bool = False


class JobApplicationStatusUpdate(BaseModel):
    to_status: JobApplicationStatus
    note: Optional[str] = None


class JobApplicationRead(BaseModel):
    id: int
    job_listing_id: Optional[int] = None
    job_description_id: Optional[int] = None
    job_resume_analysis_id: Optional[int] = None
    resume_id: Optional[int] = None
    company_id: Optional[int] = None
    role_title: str
    company_name: str
    location: Optional[str] = None
    work_mode: Optional[str] = None
    job_url: Optional[str] = None
    status: JobApplicationStatus
    source: JobApplicationSource
    applied_at: Optional[datetime.datetime] = None
    notes: Optional[str] = None
    created_at: datetime.datetime
    updated_at: datetime.datetime

    model_config = {"from_attributes": True}


class JobApplicationStatusEventRead(BaseModel):
    id: int
    from_status: Optional[JobApplicationStatus] = None
    to_status: JobApplicationStatus
    note: Optional[str] = None
    changed_at: datetime.datetime

    model_config = {"from_attributes": True}


class JobApplicationDeleteResult(BaseModel):
    """Phase 1 Revision 1 correction 8: the ids of every reminder this delete cascaded away,
    so the Android client can cancel the matching local alarms -- a DB-level delete has no way
    to reach a device's AlarmManager. M4 Phase 3 adds the interview ids for the same reason:
    Android arms an alarm ahead of each upcoming interview too."""

    deleted_reminder_ids: List[int]
    deleted_interview_ids: List[int] = Field(default_factory=list)


class ApplicationSummary(BaseModel):
    """The parent application, embedded in reminder and interview reads so a client can label
    an alarm or a list row without a second request per item."""

    id: int
    role_title: str
    company_name: str
    status: JobApplicationStatus

    model_config = {"from_attributes": True}


# -- Reminders (M4 Phase 3) ---------------------------------------------------------------
#
# Timestamps: every request timestamp must carry a UTC offset (AwareDatetime). A naive value is
# a 422, because "09:30" with no offset is ambiguous across every timezone the app runs in, and
# guessing is exactly the bug class this feature cannot afford. Responses carry naive UTC (the
# established M4 wire format, see app/models/application_reminder.py).


class ReminderCreate(BaseModel):
    model_config = _REQUEST_CONFIG

    kind: ReminderKind = "custom"
    title: str = Field(min_length=1, max_length=300)
    notes: Optional[str] = Field(default=None, max_length=2000)
    due_at: AwareDatetime


class ReminderUpdate(BaseModel):
    """Edit or reschedule an active reminder. A new due_at is a reschedule: it also clears any
    snooze and returns the reminder to pending."""

    model_config = _REQUEST_CONFIG

    kind: Optional[ReminderKind] = None
    title: Optional[str] = Field(default=None, min_length=1, max_length=300)
    notes: Optional[str] = Field(default=None, max_length=2000)
    due_at: Optional[AwareDatetime] = None
    clear_notes: bool = False


class ReminderSnooze(BaseModel):
    """Exactly one of the two. snooze_minutes is elapsed time from the server's clock, not
    wall-clock time, so a snooze across a DST change still lasts exactly that long."""

    snooze_minutes: Optional[int] = Field(default=None, ge=5, le=43200)
    snoozed_until: Optional[AwareDatetime] = None

    @model_validator(mode="after")
    def _exactly_one(self) -> "ReminderSnooze":
        if (self.snooze_minutes is None) == (self.snoozed_until is None):
            raise ValueError("Send exactly one of snooze_minutes or snoozed_until.")
        return self


class ApplicationReminderRead(BaseModel):
    id: int
    job_application_id: int
    kind: ReminderKind
    title: str
    notes: Optional[str] = None
    due_at: datetime.datetime
    status: ReminderStatus
    snoozed_until: Optional[datetime.datetime] = None
    completed_at: Optional[datetime.datetime] = None
    # When the reminder should next alert: snoozed_until while snoozed, due_at while pending,
    # null once completed or cancelled. Android arms its alarm for exactly this instant.
    effective_due_at: Optional[datetime.datetime] = None
    is_active: bool
    # Derived at read time (effective_due_at < now) and never stored -- see the model.
    is_overdue: bool
    created_at: datetime.datetime
    updated_at: datetime.datetime
    application: ApplicationSummary


class ActiveRemindersResponse(BaseModel):
    """GET /job-applications/reminders/active -- the authoritative set every device reconciles
    its local alarms against. A reminder absent from this list must not alert."""

    generated_at: datetime.datetime
    reminders: List[ApplicationReminderRead]


class ReminderDeleteResult(BaseModel):
    """Same shape as JobApplicationDeleteResult's reminder list, so a client cancels local
    alarms from either delete with one code path."""

    deleted_reminder_ids: List[int]


# -- Interviews (M4 Phase 3) --------------------------------------------------------------


class InterviewCreate(BaseModel):
    model_config = _REQUEST_CONFIG

    # Omitted: the next round after the application's highest existing round.
    round: Optional[int] = Field(default=None, ge=1, le=20)
    interview_type: InterviewType = "other"
    mode: InterviewMode = "video"
    scheduled_at: Optional[AwareDatetime] = None
    duration_minutes: Optional[int] = Field(default=None, ge=5, le=1440)
    location_or_link: Optional[str] = Field(default=None, max_length=1000)
    interviewer_name: Optional[str] = Field(default=None, max_length=200)
    recruiter_contact_id: Optional[int] = None
    prep_notes: Optional[str] = Field(default=None, max_length=5000)
    outcome: InterviewOutcome = "pending"
    feedback: Optional[str] = Field(default=None, max_length=5000)


class InterviewUpdate(BaseModel):
    model_config = _REQUEST_CONFIG

    round: Optional[int] = Field(default=None, ge=1, le=20)
    interview_type: Optional[InterviewType] = None
    mode: Optional[InterviewMode] = None
    scheduled_at: Optional[AwareDatetime] = None
    duration_minutes: Optional[int] = Field(default=None, ge=5, le=1440)
    location_or_link: Optional[str] = Field(default=None, max_length=1000)
    interviewer_name: Optional[str] = Field(default=None, max_length=200)
    recruiter_contact_id: Optional[int] = None
    prep_notes: Optional[str] = Field(default=None, max_length=5000)
    outcome: Optional[InterviewOutcome] = None
    feedback: Optional[str] = Field(default=None, max_length=5000)
    clear_scheduled_at: bool = False
    clear_duration_minutes: bool = False
    clear_location_or_link: bool = False
    clear_interviewer_name: bool = False
    clear_recruiter_contact: bool = False
    clear_prep_notes: bool = False
    clear_feedback: bool = False


class ApplicationInterviewRead(BaseModel):
    id: int
    job_application_id: int
    round: int
    interview_type: InterviewType
    mode: InterviewMode
    scheduled_at: Optional[datetime.datetime] = None
    duration_minutes: Optional[int] = None
    # scheduled_at + duration_minutes; null unless both are known.
    ends_at: Optional[datetime.datetime] = None
    location_or_link: Optional[str] = None
    # Set only when location_or_link is a web link that passed the server's safe-URL check. A
    # client opens this, never location_or_link itself, which may be free text.
    meeting_url: Optional[str] = None
    interviewer_name: Optional[str] = None
    recruiter_contact_id: Optional[int] = None
    prep_notes: Optional[str] = None
    outcome: InterviewOutcome
    feedback: Optional[str] = None
    # outcome is pending and scheduled_at is later than the request's time.
    is_upcoming: bool
    created_at: datetime.datetime
    updated_at: datetime.datetime
    application: ApplicationSummary


class UpcomingInterviewsResponse(BaseModel):
    generated_at: datetime.datetime
    interviews: List[ApplicationInterviewRead]


# -- Analytics (M4 Phase 3) ---------------------------------------------------------------


class RateMetric(BaseModel):
    numerator: int
    denominator: int
    # numerator / denominator in [0, 1], rounded to 4 places; null when the denominator is 0.
    rate: Optional[float] = None


class MeanDurationMetric(BaseModel):
    mean_hours: Optional[float] = None
    sample_size: int


class SourcePerformance(BaseModel):
    source: JobApplicationSource
    applications_submitted: int
    eligible_applications: int
    response_rate: RateMetric
    interview_conversion: RateMetric
    offer_rate: RateMetric


class AnalyticsPeriod(BaseModel):
    """Half-open [start, end), both naive UTC."""

    start: datetime.datetime
    end: datetime.datetime


class HistoricalAnalytics(BaseModel):
    applications_submitted: int
    withdrawn_before_response: int
    eligible_applications: int
    response_rate: RateMetric
    interview_conversion: RateMetric
    offer_rate: RateMetric
    mean_time_to_first_response: MeanDurationMetric
    by_source: List[SourcePerformance]
    is_small_sample: bool
    sample_note: Optional[str] = None


class StatusCount(BaseModel):
    status: JobApplicationStatus
    count: int


class CurrentPipeline(BaseModel):
    total_applications: int
    active_applications: int
    status_distribution: List[StatusCount]


class ApplicationAnalyticsRead(BaseModel):
    generated_at: datetime.datetime
    period: AnalyticsPeriod
    historical: HistoricalAnalytics
    current_pipeline: CurrentPipeline
    definitions: Dict[str, str]


# -- Next Actions (M4 Phase 3) -------------------------------------------------------------


class NextActionRead(BaseModel):
    # Stable for as long as the recommendation exists: "<action_type>:<subject_type>:<id>".
    action_id: str
    action_type: NextActionType
    priority: NextActionPriority
    title: str
    explanation: str
    # Always "rules": every word of the explanation is assembled from facts the deterministic
    # rule already established. Reserved so a client can tell if that ever changes.
    explanation_source: Literal["rules"] = "rules"
    subject_type: NextActionSubjectType
    subject_id: int
    job_application_id: Optional[int] = None
    interview_id: Optional[int] = None
    reminder_id: Optional[int] = None
    relevant_date: Optional[datetime.datetime] = None
    fingerprint: str


class NextActionsResponse(BaseModel):
    generated_at: datetime.datetime
    actions: List[NextActionRead]
    # Recommendations that exist right now and are not dismissed, before `limit` was applied.
    total_available: int
    dismissed_count: int


class NextActionDismissRequest(BaseModel):
    action_type: NextActionType
    subject_type: NextActionSubjectType
    subject_id: int
    fingerprint: str = Field(min_length=1, max_length=300)
