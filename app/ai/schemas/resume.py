from typing import List, Optional

from pydantic import BaseModel, Field

# M3 Feature C (date intelligence): the AI only ever copies this text verbatim from the
# resume -- it never splits, normalizes, or infers a date itself. All interpretation of
# dates_text happens deterministically in app/services/date_intelligence.py. Optional and
# additive to both schemas below, so a row written before this field existed still
# deserializes (it simply reads back as None, which date_intelligence.py reports as
# "missing", never as an invented date).
_DATES_TEXT_DESCRIPTION = (
    "The date range exactly as written in the resume (e.g. 'Jan 2022 - Present', "
    "'2021-2023'). Copy the text verbatim -- never summarize, normalize, or compute it. "
    "Use null if no date information is given for this entry."
)


class ResumeEducation(BaseModel):
    institution: str
    degree: Optional[str] = None
    field_of_study: Optional[str] = None
    start_year: Optional[int] = None
    end_year: Optional[int] = None
    dates_text: Optional[str] = Field(default=None, description=_DATES_TEXT_DESCRIPTION)


class ResumeExperience(BaseModel):
    company: str
    title: Optional[str] = None
    description: Optional[str] = None
    dates_text: Optional[str] = Field(default=None, description=_DATES_TEXT_DESCRIPTION)


class ResumeProject(BaseModel):
    title: str
    description: Optional[str] = None
    tech_stack: Optional[str] = None


class ResumeCertification(BaseModel):
    name: str
    issuer: Optional[str] = None


class ParsedResume(BaseModel):
    skills: List[str]
    education: List[ResumeEducation]
    experience: List[ResumeExperience]
    projects: List[ResumeProject]
    certifications: List[ResumeCertification]
    ats_score: float
    weak_sections: List[str]
    extraction_confidence: float
    # every field must trace to resume text -- nothing fabricated (see prompt + AI rules)
