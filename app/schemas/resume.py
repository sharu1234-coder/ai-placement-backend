import datetime
from typing import List, Optional

from pydantic import BaseModel

from app.ai.schemas.resume import (
    ResumeCertification,
    ResumeEducation,
    ResumeExperience,
    ResumeProject,
)


class ResumeAnalysisRead(BaseModel):
    id: int
    resume_id: int
    skills: List[str]
    education: List[ResumeEducation]
    experience: List[ResumeExperience]
    projects: List[ResumeProject]
    certifications: List[ResumeCertification]
    ats_score: float
    weak_sections: List[str]
    extraction_confidence: float


class ResumeUploadResponse(BaseModel):
    id: int
    parse_status: str
    analysis: Optional[ResumeAnalysisRead] = None


class ResumeParseStatusRead(BaseModel):
    """GET /resumes/{id}/status -- what a client polls after an upload returns 202.

    `state` rather than `parse_status`, and one field rather than both, because this is the
    stored column *plus* the staleness the column cannot express: processing, completed,
    failed, or unconfirmed. See resume_service.parse_state_for for why "unconfirmed" is not
    reported as a failure.

    Deliberately no progress percentage. The work is a single model call; a number that rises
    on a timer rather than on progress is a lie told smoothly, and this app already refuses
    that trade everywhere else it measures something.
    """

    id: int
    state: str
    detail: str
    analysis: Optional[ResumeAnalysisRead] = None


class ResumeSummaryRead(BaseModel):
    """GET /resumes/me/latest -- lets Profile discover 'do I already have a resume'
    without the client having to remember a resume_id across sessions."""

    id: int
    filename: Optional[str]
    file_size_bytes: Optional[int]
    parse_status: str
    created_at: datetime.datetime
