import datetime

import pytest
from pydantic import ValidationError

from app.schemas.ats_intelligence import (
    AtsIntelligenceAnalysisRead,
    ComponentScoresRead,
    DateIntelligenceEntryRead,
    RecommendationItemV2Read,
    RequirementMatchRead,
)


def _requirement_match(**overrides):
    base = dict(
        requirement_id=1, category="skill", value="Docker", is_explicit=True,
        importance="required", match_state="NOT_FOUND", resume_evidence=[],
        explanation="x", recommended_action="x",
    )
    base.update(overrides)
    return RequirementMatchRead(**base)


def test_requirement_match_accepts_all_four_states():
    for state in ["MATCHED", "PARTIAL", "NOT_FOUND", "NEEDS_REVIEW"]:
        assert _requirement_match(match_state=state).match_state == state


def test_requirement_match_rejects_invalid_state():
    with pytest.raises(ValidationError):
        _requirement_match(match_state="SORT_OF_MATCHED")


def _recommendation(**overrides):
    base = dict(
        id="r1", title="x", explanation="x", priority="CRITICAL",
        supporting_resume_evidence=[], relevant_jd_evidence="x", suggested_action="x",
        requires_confirmation=True, is_actionable=True, missing_vs_unclear="missing",
    )
    base.update(overrides)
    return RecommendationItemV2Read(**base)


def test_recommendation_accepts_all_four_priorities():
    for priority in ["CRITICAL", "HIGH", "MEDIUM", "LOW"]:
        assert _recommendation(priority=priority).priority == priority


def test_recommendation_rejects_invalid_priority():
    with pytest.raises(ValidationError):
        _recommendation(priority="URGENT")


def test_recommendation_rejects_invalid_missing_vs_unclear():
    with pytest.raises(ValidationError):
        _recommendation(missing_vs_unclear="both")


def test_component_scores_allows_missing_job_match_score():
    scores = ComponentScoresRead(
        job_match_score=None, job_match_matching_skills=[], job_match_missing_skills=[],
        resume_quality_score=72, resume_quality_category_scores={"skills": 70},
    )
    assert scores.job_match_score is None
    assert scores.resume_quality_score == 72


def test_full_analysis_snapshot_round_trips_through_json():
    analysis = AtsIntelligenceAnalysisRead(
        id=1, jd_id=10, resume_id=20, resume_label="resume_v1.pdf",
        scoring_version="m3.v1", created_at=datetime.datetime.now(datetime.timezone.utc),
        scores=ComponentScoresRead(
            job_match_score=66.7, job_match_matching_skills=["Python"],
            job_match_missing_skills=["Docker"], resume_quality_score=80,
            resume_quality_category_scores={"skills": 75},
        ),
        requirement_matches=[_requirement_match()],
        date_intelligence=[
            DateIntelligenceEntryRead(
                entry_index=0, source_type="experience", label="Intern at Acme Corp",
                raw_text="Jan 2022 - Present", normalized_start="2022-01",
                normalized_end=None, is_current=True, status="ok", notes="",
            )
        ],
        date_overlaps=[],
        recommendations=[_recommendation()],
    )
    payload = analysis.model_dump_json()
    restored = AtsIntelligenceAnalysisRead.model_validate_json(payload)
    assert restored == analysis
