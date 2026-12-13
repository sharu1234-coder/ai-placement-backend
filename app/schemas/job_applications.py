"""Request/response shapes for TALVIORA AI M4 Job Hunt OS.

Literal types on every enumerated field for the same reason app/schemas/job_hunt.py gives:
FastAPI rejects an unknown status with a 422 before any handler runs, so the service layer
never has to re-validate what the schema already guarantees.
"""

import datetime
from typing import List, Literal, Optional

from pydantic import BaseModel, Field

JobApplicationStatus = Literal[
    "saved", "interested", "preparing", "applied", "assessment", "interview",
    "offer", "rejected", "withdrawn", "on_hold",
]
JobApplicationSource = Literal["job_listing", "manual"]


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
    to reach a device's AlarmManager."""

    deleted_reminder_ids: List[int]
