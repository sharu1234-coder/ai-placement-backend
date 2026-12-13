"""Four-state requirement matching -- TALVIORA AI M3 Feature B.

Extends (never replaces) app/services/matching_service.py's binary matching_skills/
missing_skills split with a richer, still fully deterministic per-requirement verdict:
MATCHED, PARTIAL, NOT_FOUND, or NEEDS_REVIEW. The AI layer never decides a match_state --
this module is the only place one is produced, per the Section 6 "deterministic backend
owns ... requirement match states" split in the M3 brief.

Absence of evidence is never treated as evidence of absence: NOT_FOUND's explanation says so
explicitly, and every non-MATCHED state is something the candidate must confirm, never
something the system asserts as settled fact (see app/services/recommendation_priority.py's
requires_confirmation).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable, List, Literal

from app.services.skill_matching import tokens

MatchState = Literal["MATCHED", "PARTIAL", "NOT_FOUND", "NEEDS_REVIEW"]


@dataclass(frozen=True)
class RequirementEvidence:
    requirement_id: int
    category: str
    value: str
    is_explicit: bool
    importance: str
    match_state: MatchState
    resume_evidence: List[str]
    explanation: str
    recommended_action: str


def _relation(req_tokens: set, candidate_tokens: set) -> Literal["subset", "overlap", "none"]:
    if not req_tokens or not candidate_tokens:
        return "none"
    if req_tokens <= candidate_tokens or candidate_tokens <= req_tokens:
        return "subset"
    if req_tokens & candidate_tokens:
        return "overlap"
    return "none"


def evaluate_requirement(
    *,
    requirement_id: int,
    category: str,
    value: str,
    is_explicit: bool,
    importance: str,
    resume_skills: Iterable[str],
    evidence_texts: Iterable[str],
) -> RequirementEvidence:
    """evidence_texts is any additional free-text resume content worth searching beyond the
    Skills list -- project descriptions in practice, but deliberately not hardcoded to that
    one source, since the same algorithm applies to skill/tool/experience/education/
    responsibility requirements alike; callers decide what counts as evidence for a category.
    """
    req_tokens = tokens(value)

    for skill in resume_skills:
        if _relation(req_tokens, tokens(skill)) == "subset":
            return RequirementEvidence(
                requirement_id, category, value, is_explicit, importance,
                match_state="MATCHED",
                resume_evidence=[skill],
                explanation=f'"{value}" is listed directly in your Skills section (as "{skill}").',
                recommended_action="No action needed -- already represented.",
            )

    subset_hits: List[str] = []
    overlap_hits: List[str] = []
    for text in evidence_texts:
        relation = _relation(req_tokens, tokens(text))
        if relation == "subset":
            subset_hits.append(text)
        elif relation == "overlap":
            overlap_hits.append(text)

    if subset_hits:
        return RequirementEvidence(
            requirement_id, category, value, is_explicit, importance,
            match_state="NEEDS_REVIEW",
            resume_evidence=subset_hits[:3],
            explanation=(
                f'"{value}" appears in your project or experience descriptions but is not '
                "listed in your Skills section -- this may be an oversight rather than a "
                "real gap."
            ),
            recommended_action="Add this to your Skills section if it genuinely reflects your experience.",
        )

    if overlap_hits:
        return RequirementEvidence(
            requirement_id, category, value, is_explicit, importance,
            match_state="PARTIAL",
            resume_evidence=overlap_hits[:3],
            explanation=f'Only partial, indirect evidence for "{value}" was found in your resume.',
            recommended_action="Clarify your depth of experience with this, with specifics if you have them.",
        )

    return RequirementEvidence(
        requirement_id, category, value, is_explicit, importance,
        match_state="NOT_FOUND",
        resume_evidence=[],
        explanation=(
            f'No evidence of "{value}" was found in your resume. This does not necessarily '
            "mean you lack this skill -- it may simply not be documented."
        ),
        recommended_action="Confirm whether you have relevant experience; if so, add it with specific evidence.",
    )
