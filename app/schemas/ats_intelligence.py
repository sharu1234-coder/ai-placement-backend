"""Read schemas for TALVIORA AI M3 ATS Intelligence.

These mirror the shape that Phase 3 will persist (a new, immutable job_resume_analyses row
per analysis run -- see the M3 technical design, Section B) and return from the API. Defining
them now, ahead of persistence, keeps the domain shape itself reviewable and testable in
isolation from any database or AI-provider wiring.

Per the approved Section A scoring design: job_match_score and resume_quality_score are
always shown independently, never combined into one number.
"""

import datetime
from typing import Dict, List, Literal, Optional

from pydantic import BaseModel

from app.services.recommendation_priority import RecommendationPriority
from app.services.requirement_matching import MatchState


class CreateAtsIntelligenceRequest(BaseModel):
    """resume_id is always explicit, never inferred as "the latest resume" -- the point of
    this endpoint is that every analysis names exactly the resume version it was run
    against, so a later before/after comparison is comparing what it says it is."""

    resume_id: int


class RequirementMatchRead(BaseModel):
    requirement_id: int
    category: str
    value: str
    is_explicit: bool
    importance: str
    match_state: MatchState
    resume_evidence: List[str]
    explanation: str
    recommended_action: str


class DateIntelligenceEntryRead(BaseModel):
    entry_index: int
    source_type: Literal["experience", "education"]
    label: str
    raw_text: Optional[str]
    normalized_start: Optional[str]
    normalized_end: Optional[str]
    is_current: bool
    status: Literal["ok", "missing", "incomplete", "ambiguous", "invalid"]
    notes: str


class DateOverlapRead(BaseModel):
    first_entry_index: int
    second_entry_index: int
    note: str


class RecommendationItemV2Read(BaseModel):
    """Feature D's richer recommendation shape. Distinct from, and does not replace, the
    existing ResumeRecommendationItemRead in app/schemas/job.py, which remains the Job Match
    Prep plan's own recommendation shape."""

    id: str
    title: str
    explanation: str
    priority: RecommendationPriority
    supporting_resume_evidence: List[str]
    relevant_jd_evidence: str
    suggested_action: str
    requires_confirmation: bool
    is_actionable: bool
    missing_vs_unclear: Literal["missing", "unclear"]
    # Phase 5 -- AI-worded elaboration on top of `explanation` above, never a replacement for
    # it. `explanation` is deterministic and always present; this is additive, evidence-
    # grounded prose (see app/services/jd_grounding.py's ground_recommendation_insights) that
    # may be absent -- no AI provider, an AI failure, or nothing the model could safely ground
    # all leave this None, and the recommendation is still fully complete without it.
    ai_insight: Optional[str] = None


class ComponentScoresRead(BaseModel):
    """Both scores are reported independently, per the approved Section A design -- never
    blended into one number."""

    job_match_score: Optional[float]
    job_match_matching_skills: List[str]
    job_match_missing_skills: List[str]
    resume_quality_score: Optional[int]
    resume_quality_category_scores: Optional[Dict[str, int]]


class AtsIntelligenceAnalysisRead(BaseModel):
    id: int
    jd_id: Optional[int]
    resume_id: Optional[int]
    resume_label: str
    scoring_version: str
    created_at: datetime.datetime
    scores: ComponentScoresRead
    requirement_matches: List[RequirementMatchRead]
    date_intelligence: List[DateIntelligenceEntryRead]
    date_overlaps: List[DateOverlapRead]
    recommendations: List[RecommendationItemV2Read]


class AtsIntelligenceListItemRead(BaseModel):
    id: int
    resume_id: Optional[int]
    resume_label: str
    created_at: datetime.datetime
    job_match_score: Optional[float]
    resume_quality_score: Optional[int]


class AtsIntelligenceComparisonRead(BaseModel):
    """Feature H -- computed on read from two existing, immutable analyses (see Technical
    Design Section B). Never persisted as its own row."""

    original: AtsIntelligenceAnalysisRead
    updated: AtsIntelligenceAnalysisRead
    job_match_score_delta: Optional[float]
    resume_quality_score_delta: Optional[int]
    newly_matched: List[str]
    improved_partial_matches: List[str]
    still_missing: List[str]
    newly_introduced_issues: List[str]
    unresolved_recommendation_ids: List[str]
