"""TALVIORA AI M3 -- job-specific ATS Intelligence analysis.

Orchestrates Phase 2's deterministic pieces (requirement_matching, date_intelligence,
recommendation_priority) together with the two existing deterministic engines
(matching_service's point-ratio scoring semantics and ats_scoring.score_resume) into one
immutable JobResumeAnalysis row per run. Mirrors ats_check_service.generate_ats_check's shape
(load -> score -> persist), extended to be JD-specific and resume-version-pinned.

Every field EXCEPT RecommendationItemV2Read.ai_insight is either copied verbatim from a
stored row or computed by a pure function from Phase 2 -- which is also why this analysis
stays fully usable with no AI provider involved at all, per Section 6 of the M3 brief. The
one AI call this module makes (Phase 5, see _generate_recommendation_insights below) only
ever attaches additive prose to a recommendation id that already exists; it can never create,
drop, or re-score a requirement match, and its complete failure degrades silently to every
ai_insight being None, never to a failed analysis.
"""

import logging
from pathlib import Path
from typing import Any, Dict, List, Optional

from sqlalchemy.orm import Session

from app.ai.input_guard import render_prompt
from app.ai.output_guard import leaking_field
from app.ai.provider import AIGenerationError, AIProvider
from app.ai.schemas.ats_intelligence_insight import GeneratedAtsIntelligenceInsights
from app.models.job_description import JobDescription
from app.models.job_resume_analysis import JobResumeAnalysis
from app.models.requirement import Requirement
from app.models.resume import Resume
from app.models.resume_analysis import ResumeAnalysis
from app.schemas.ats_intelligence import (
    AtsIntelligenceAnalysisRead,
    AtsIntelligenceComparisonRead,
    AtsIntelligenceListItemRead,
    ComponentScoresRead,
    DateIntelligenceEntryRead,
    DateOverlapRead,
    RecommendationItemV2Read,
    RequirementMatchRead,
)
from app.services import jd_grounding
from app.services.ai_boundary import outside_transaction
from app.services.ats_scoring.engine import score_resume
from app.services.date_intelligence import detect_overlaps, interpret_entry_dates
from app.services.recommendation_priority import assign_priority, requires_confirmation
from app.services.requirement_matching import evaluate_requirement
from app.services.resume_service import ResumeStorageUnconfirmed, confirm_destination
from app.storage.provider import StorageError, StorageProvider

logger = logging.getLogger(__name__)

_INSIGHT_PROMPT_PATH = (
    Path(__file__).resolve().parent.parent / "ai" / "prompts" / "ats_intelligence_insight_v1.txt"
)

SCORING_VERSION = "m3.v1"

# Mirrors matching_service._REQUIRED_POINTS / _PREFERRED_POINTS exactly -- the extension here
# is the per-state factor, not the underlying point scale, so a plain MATCHED/NOT_FOUND-only
# JD scores identically to the original binary engine.
_REQUIRED_POINTS = 2
_PREFERRED_POINTS = 1
# NEEDS_REVIEW gets full credit: by construction (see requirement_matching.evaluate_requirement)
# it only fires when the requirement's tokens are fully demonstrated in a project/experience
# description -- genuinely present, just not copied into the Skills section. PARTIAL gets half
# credit for indirect, incomplete evidence. NOT_FOUND gets none. Documented here because this
# is the one new scoring rule Phase 2/3 introduces; see tests/unit/test_ats_intelligence_service.py
# for the worked examples and bounds.
_STATE_POINT_FACTOR = {"MATCHED": 1.0, "NEEDS_REVIEW": 1.0, "PARTIAL": 0.5, "NOT_FOUND": 0.0}

_MAX_RECOMMENDATIONS = 15
_PRIORITY_RANK = {"CRITICAL": 0, "HIGH": 1, "MEDIUM": 2, "LOW": 3}
# For comparing one analysis's match_state against another's, to say an evidence state
# genuinely improved, stayed the same, or regressed -- not for scoring (see
# _STATE_POINT_FACTOR above, which is deliberately a different, score-shaped value).
# PARTIAL and NEEDS_REVIEW tie: both are "some evidence, not a full match," and neither is
# reported as better than the other in a before/after comparison.
_STATE_RANK = {"NOT_FOUND": 0, "PARTIAL": 1, "NEEDS_REVIEW": 1, "MATCHED": 2}


class ResumeNotAnalyzedError(Exception):
    """The given resume_id has no completed ResumeAnalysis to analyse against. Distinct from
    skill_matching.NoResumeAnalysisError, which looks up "the latest resume for a profile" --
    this endpoint always takes an explicit resume_id, so the message names that resume."""


def _evidence_texts(extracted_projects: List[Dict[str, Any]], extracted_experience: List[Dict[str, Any]]) -> List[str]:
    texts: List[str] = []
    for project in extracted_projects:
        parts = [project.get("title"), project.get("tech_stack"), project.get("description")]
        texts.append(" ".join(p for p in parts if p))
    for exp in extracted_experience:
        parts = [exp.get("title"), exp.get("description")]
        texts.append(" ".join(p for p in parts if p))
    return [t for t in texts if t.strip()]


def _requirement_matches(
    requirements: List[Requirement], resume_skills: List[str], evidence_texts: List[str]
) -> List[RequirementMatchRead]:
    results = []
    for req in requirements:
        evidence = evaluate_requirement(
            requirement_id=req.id,
            category=req.category,
            value=req.value,
            is_explicit=req.is_explicit,
            importance=req.importance,
            resume_skills=resume_skills,
            evidence_texts=evidence_texts,
        )
        results.append(
            RequirementMatchRead(
                requirement_id=evidence.requirement_id,
                category=evidence.category,
                value=evidence.value,
                is_explicit=evidence.is_explicit,
                importance=evidence.importance,
                match_state=evidence.match_state,
                resume_evidence=evidence.resume_evidence,
                explanation=evidence.explanation,
                recommended_action=evidence.recommended_action,
            )
        )
    return results


def _job_match_score(requirement_matches: List[RequirementMatchRead]) -> tuple:
    """Required/preferred point-ratio score over skill/tool requirements only, extended from
    matching_service's binary version to all four match states (see _STATE_POINT_FACTOR).
    Returns (score_or_None, matching_skill_values, missing_skill_values). None, not 0.0, when
    there are no skill/tool requirements to score at all -- an absent score is reported as
    absent, never as a worst-possible one."""
    skill_tool = [m for m in requirement_matches if m.category in ("skill", "tool")]
    if not skill_tool:
        return None, [], []

    earned = 0.0
    max_points = 0
    matching: List[str] = []
    missing: List[str] = []
    for m in skill_tool:
        points = _REQUIRED_POINTS if m.importance == "required" else _PREFERRED_POINTS
        max_points += points
        earned += points * _STATE_POINT_FACTOR[m.match_state]
        if m.match_state in ("MATCHED", "NEEDS_REVIEW"):
            matching.append(m.value)
        else:
            missing.append(m.value)

    score = round((earned / max_points) * 100, 1) if max_points > 0 else None
    return score, matching, missing


def _resume_label(resume: Resume) -> str:
    if resume.original_filename:
        return resume.original_filename
    return f"Resume #{resume.id}"


def _date_intelligence(
    extracted_experience: List[Dict[str, Any]], extracted_education: List[Dict[str, Any]]
) -> tuple:
    entries: List[DateIntelligenceEntryRead] = []
    interpretations = []

    for i, exp in enumerate(extracted_experience):
        interp = interpret_entry_dates(i, exp.get("dates_text"))
        interpretations.append(interp)
        label = " at ".join(p for p in [exp.get("title"), exp.get("company")] if p) or "Experience entry"
        entries.append(
            DateIntelligenceEntryRead(
                entry_index=interp.entry_index, source_type="experience", label=label,
                raw_text=interp.raw_text, normalized_start=interp.normalized_start,
                normalized_end=interp.normalized_end, is_current=interp.is_current,
                status=interp.status, notes=interp.notes,
            )
        )

    offset = len(extracted_experience)
    for j, edu in enumerate(extracted_education):
        entry_index = offset + j
        interp = interpret_entry_dates(entry_index, edu.get("dates_text"))
        interpretations.append(interp)
        label = ", ".join(p for p in [edu.get("degree"), edu.get("institution")] if p) or "Education entry"
        entries.append(
            DateIntelligenceEntryRead(
                entry_index=interp.entry_index, source_type="education", label=label,
                raw_text=interp.raw_text, normalized_start=interp.normalized_start,
                normalized_end=interp.normalized_end, is_current=interp.is_current,
                status=interp.status, notes=interp.notes,
            )
        )

    overlaps = [
        DateOverlapRead(
            first_entry_index=o.first_entry_index, second_entry_index=o.second_entry_index, note=o.note,
        )
        for o in detect_overlaps(interpretations)
    ]
    return entries, overlaps


def _recommendation_candidates(requirement_matches: List[RequirementMatchRead]) -> List[RequirementMatchRead]:
    """The same non-MATCHED, prioritized, capped selection _recommendations below renders --
    split out so the AI insight step (which needs this exact set, before any prose is
    attached) and _recommendations can never drift apart into two different selections."""
    candidates = [m for m in requirement_matches if m.match_state != "MATCHED"]
    candidates.sort(key=lambda m: (_PRIORITY_RANK[assign_priority(m.importance, m.match_state)], m.value))
    return candidates[:_MAX_RECOMMENDATIONS]


def _recommendation_id(m: RequirementMatchRead) -> str:
    return f"req-{m.requirement_id}"


def _recommendations(
    candidates: List[RequirementMatchRead], insights: Optional[Dict[str, str]] = None
) -> List[RecommendationItemV2Read]:
    insights = insights or {}
    items = []
    for m in candidates:
        priority = assign_priority(m.importance, m.match_state)
        rec_id = _recommendation_id(m)
        items.append(
            RecommendationItemV2Read(
                id=rec_id,
                title=f'Address "{m.value}"',
                explanation=m.explanation,
                priority=priority,
                supporting_resume_evidence=m.resume_evidence,
                relevant_jd_evidence=m.value,
                suggested_action=m.recommended_action,
                requires_confirmation=requires_confirmation(m.match_state),
                is_actionable=True,
                missing_vs_unclear="missing" if m.match_state == "NOT_FOUND" else "unclear",
                ai_insight=insights.get(rec_id),
            )
        )
    return items


def _build_insight_prompt(
    role_title: str, facts: jd_grounding.ResumeFacts, recommendations: List[jd_grounding.GroundedRecommendation]
) -> str:
    template = _INSIGHT_PROMPT_PATH.read_text(encoding="utf-8")
    return render_prompt(
        template,
        role_title=role_title or "this role",
        resume_facts=jd_grounding.render_resume_facts(facts),
        recommendation_context=jd_grounding.render_recommendation_context(recommendations),
        max_count=len(recommendations),
    )


def _generate_recommendation_insights(
    db: Session,
    ai_provider: AIProvider,
    profile_id: int,
    role_title: Optional[str],
    candidates: List[RequirementMatchRead],
) -> Dict[str, str]:
    """Phase 5. Best-effort: any failure here (no provider, a provider error, leaked prompt
    scaffolding) is caught and logged, and the caller proceeds with an empty dict -- every
    ai_insight simply stays None, which is a fully valid, already-complete analysis per this
    module's own docstring. Never called with an empty `candidates` list by its one caller
    below, since there would be nothing for the AI to write about.
    """
    try:
        facts = jd_grounding.collect_resume_facts(db, profile_id)
        grounded = [
            jd_grounding.GroundedRecommendation(
                id=_recommendation_id(m),
                requirement_value=m.value,
                category=m.category,
                importance=m.importance,
                match_state=m.match_state,
                resume_evidence=m.resume_evidence,
            )
            for m in candidates
        ]
        prompt = _build_insight_prompt(role_title, facts, grounded)
        # Outside any transaction (same discipline as jd_service._build_prep_plan_prompt's
        # caller): everything the prompt needed has already been read above.
        with outside_transaction(db):
            candidate = ai_provider.generate_structured(prompt, GeneratedAtsIntelligenceInsights)
        leaked = leaking_field(candidate)
        if leaked is not None:
            raise AIGenerationError(f"ATS insight output leaked prompt scaffolding in field {leaked}")
        return jd_grounding.ground_recommendation_insights(facts, grounded, candidate.insights)
    except AIGenerationError as exc:
        logger.warning("AI ATS-insight generation failed for profile_id=%s, continuing without it: %s",
                        profile_id, exc)
        return {}


def _load_pdf_bytes(resume: Resume, storage: StorageProvider) -> Optional[bytes]:
    if Path(resume.file_path).suffix.lower() != ".pdf":
        return None
    try:
        confirm_destination(resume, storage, action="score")
        return storage.load(resume.file_path)
    except ResumeStorageUnconfirmed as exc:
        logger.warning("ATS intelligence scoring resume_id=%s without its PDF: storage not confirmed (%s)",
                        resume.id, exc.code)
    except StorageError as exc:
        logger.warning("Could not load stored PDF for resume_id=%s: %s", resume.id, exc)
    return None


def create_job_resume_analysis(
    db: Session,
    *,
    profile_id: int,
    jd_id: int,
    resume_id: int,
    storage: StorageProvider,
    ai_provider: AIProvider,
) -> Optional[AtsIntelligenceAnalysisRead]:
    jd = db.get(JobDescription, jd_id)
    if jd is None or jd.profile_id != profile_id:
        return None

    resume = db.get(Resume, resume_id)
    if resume is None or resume.profile_id != profile_id:
        return None

    resume_analysis = db.query(ResumeAnalysis).filter(ResumeAnalysis.resume_id == resume_id).first()
    if resume_analysis is None:
        raise ResumeNotAnalyzedError(f"Resume #{resume_id} has not completed analysis yet")

    requirements = db.query(Requirement).filter(Requirement.jd_id == jd_id).all()
    resume_skills = [s.lower() for s in resume_analysis.extracted_skills]
    evidence_texts = _evidence_texts(resume_analysis.extracted_projects, resume_analysis.extracted_experience)

    requirement_matches = _requirement_matches(requirements, resume_skills, evidence_texts)
    job_match_score, matching_skills, missing_skills = _job_match_score(requirement_matches)

    pdf_bytes = _load_pdf_bytes(resume, storage)
    scoring = score_resume(
        raw_text=resume.raw_text,
        pdf_bytes=pdf_bytes,
        extracted_skills=resume_analysis.extracted_skills,
        extracted_education=resume_analysis.extracted_education,
        extracted_experience=resume_analysis.extracted_experience,
        extracted_projects=resume_analysis.extracted_projects,
        extracted_certifications=resume_analysis.extracted_certifications,
    )

    date_entries, date_overlaps = _date_intelligence(
        resume_analysis.extracted_experience, resume_analysis.extracted_education
    )

    recommendation_candidates = _recommendation_candidates(requirement_matches)
    insights: Dict[str, str] = {}
    if recommendation_candidates:
        insights = _generate_recommendation_insights(
            db, ai_provider, profile_id, jd.role_title, recommendation_candidates
        )
    recommendations = _recommendations(recommendation_candidates, insights)

    row = JobResumeAnalysis(
        jd_id=jd_id,
        resume_id=resume_id,
        profile_id=profile_id,
        resume_label=_resume_label(resume),
        scoring_version=SCORING_VERSION,
        resume_snapshot={
            "skills": resume_analysis.extracted_skills,
            "education": resume_analysis.extracted_education,
            "experience": resume_analysis.extracted_experience,
            "projects": resume_analysis.extracted_projects,
            "certifications": resume_analysis.extracted_certifications,
        },
        jd_snapshot={
            "role_title": jd.role_title,
            "requirements": [
                {"category": r.category, "value": r.value, "is_explicit": r.is_explicit, "importance": r.importance}
                for r in requirements
            ],
        },
        job_match_score=job_match_score,
        job_match_matching_skills=matching_skills,
        job_match_missing_skills=missing_skills,
        resume_quality_score=scoring.overall_score,
        resume_quality_category_scores=scoring.category_scores,
        resume_quality_issues=scoring.issues,
        resume_quality_section_analysis=scoring.section_analysis,
        requirement_matches=[m.model_dump() for m in requirement_matches],
        date_intelligence=[d.model_dump() for d in date_entries],
        date_overlaps=[o.model_dump() for o in date_overlaps],
        recommendations=[r.model_dump() for r in recommendations],
    )
    db.add(row)
    db.commit()
    db.refresh(row)

    return _to_read(row)


def _to_read(row: JobResumeAnalysis) -> AtsIntelligenceAnalysisRead:
    return AtsIntelligenceAnalysisRead(
        id=row.id,
        jd_id=row.jd_id,
        resume_id=row.resume_id,
        resume_label=row.resume_label,
        scoring_version=row.scoring_version,
        created_at=row.created_at,
        scores=ComponentScoresRead(
            job_match_score=row.job_match_score,
            job_match_matching_skills=row.job_match_matching_skills,
            job_match_missing_skills=row.job_match_missing_skills,
            resume_quality_score=row.resume_quality_score,
            resume_quality_category_scores=row.resume_quality_category_scores,
        ),
        requirement_matches=[RequirementMatchRead(**m) for m in row.requirement_matches],
        date_intelligence=[DateIntelligenceEntryRead(**d) for d in row.date_intelligence],
        date_overlaps=[DateOverlapRead(**o) for o in row.date_overlaps],
        recommendations=[RecommendationItemV2Read(**r) for r in row.recommendations],
    )


def get_job_resume_analysis(db: Session, analysis_id: int, profile_id: int) -> Optional[AtsIntelligenceAnalysisRead]:
    row = db.get(JobResumeAnalysis, analysis_id)
    if row is None or row.profile_id != profile_id:
        return None
    return _to_read(row)


# Safety cap, not a product pagination feature -- mirrors ats_check_service._MAX_HISTORY_ROWS.
_MAX_HISTORY_ROWS = 200


def list_job_resume_analyses(db: Session, jd_id: int, profile_id: int) -> Optional[List[AtsIntelligenceListItemRead]]:
    jd = db.get(JobDescription, jd_id)
    if jd is None or jd.profile_id != profile_id:
        return None
    rows = (
        db.query(JobResumeAnalysis)
        .filter(JobResumeAnalysis.jd_id == jd_id, JobResumeAnalysis.profile_id == profile_id)
        .order_by(JobResumeAnalysis.id.desc())
        .limit(_MAX_HISTORY_ROWS)
        .all()
    )
    return [
        AtsIntelligenceListItemRead(
            id=row.id, resume_id=row.resume_id, resume_label=row.resume_label,
            created_at=row.created_at, job_match_score=row.job_match_score,
            resume_quality_score=row.resume_quality_score,
        )
        for row in rows
    ]


def compare_job_resume_analyses(
    db: Session, jd_id: int, profile_id: int, *, from_id: int, to_id: int
) -> Optional[AtsIntelligenceComparisonRead]:
    """Feature H. Computed entirely on read from two existing, immutable rows -- nothing is
    written here, so running the same comparison twice always gives the same answer. `from`
    is reported as the original, `to` as the updated, exactly as the caller named them; this
    never infers which is "earlier" from created_at, so a caller comparing two unrelated runs
    gets an honest (if unusual) diff rather than a silently reordered one.
    """
    from_row = db.get(JobResumeAnalysis, from_id)
    to_row = db.get(JobResumeAnalysis, to_id)
    if (
        from_row is None or to_row is None
        or from_row.profile_id != profile_id or to_row.profile_id != profile_id
        or from_row.jd_id != jd_id or to_row.jd_id != jd_id
    ):
        return None

    from_states = {m["requirement_id"]: m["match_state"] for m in from_row.requirement_matches}
    to_by_id = {m["requirement_id"]: m for m in to_row.requirement_matches}

    newly_matched: List[str] = []
    improved_partial_matches: List[str] = []
    still_missing: List[str] = []
    for req_id, to_match in to_by_id.items():
        from_state = from_states.get(req_id)
        if from_state is None:
            continue  # requirement set changed (JD requirements were re-parsed) -- not comparable
        from_rank, to_rank = _STATE_RANK[from_state], _STATE_RANK[to_match["match_state"]]
        if to_rank > from_rank and to_match["match_state"] == "MATCHED":
            newly_matched.append(to_match["value"])
        elif to_rank > from_rank:
            improved_partial_matches.append(to_match["value"])
        elif from_state == "NOT_FOUND" and to_match["match_state"] == "NOT_FOUND":
            still_missing.append(to_match["value"])

    def _issue_key(issue: dict) -> str:
        return f"{issue['category']}::{issue['title']}"

    from_issue_keys = {_issue_key(i) for i in (from_row.resume_quality_issues or [])}
    newly_introduced_issues = [
        i["title"] for i in (to_row.resume_quality_issues or []) if _issue_key(i) not in from_issue_keys
    ]

    from_rec_ids = {r["id"] for r in from_row.recommendations}
    unresolved_recommendation_ids = [r["id"] for r in to_row.recommendations if r["id"] in from_rec_ids]

    job_match_score_delta = (
        round(to_row.job_match_score - from_row.job_match_score, 1)
        if to_row.job_match_score is not None and from_row.job_match_score is not None
        else None
    )
    resume_quality_score_delta = (
        to_row.resume_quality_score - from_row.resume_quality_score
        if to_row.resume_quality_score is not None and from_row.resume_quality_score is not None
        else None
    )

    return AtsIntelligenceComparisonRead(
        original=_to_read(from_row),
        updated=_to_read(to_row),
        job_match_score_delta=job_match_score_delta,
        resume_quality_score_delta=resume_quality_score_delta,
        newly_matched=newly_matched,
        improved_partial_matches=improved_partial_matches,
        still_missing=still_missing,
        newly_introduced_issues=newly_introduced_issues,
        unresolved_recommendation_ids=unresolved_recommendation_ids,
    )
