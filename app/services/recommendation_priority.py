"""Deterministic recommendation priority and confirmation-requirement assignment --
TALVIORA AI M3 Feature D.

Priority is a pure function of (requirement importance, match state) -- rule-based, not
AI-assigned, per the M3 brief's Section 6 split ("deterministic backend owns ...
recommendation priorities where rule-based"; "AI must never ... override requirement match
states"). The AI explanation layer may word a recommendation, but never decides how urgent
it is.
"""

from __future__ import annotations

from typing import Dict, Literal, Optional, Tuple

from app.services.requirement_matching import MatchState

RecommendationPriority = Literal["CRITICAL", "HIGH", "MEDIUM", "LOW"]

_PRIORITY_TABLE: Dict[Tuple[str, MatchState], RecommendationPriority] = {
    ("required", "NOT_FOUND"): "CRITICAL",
    ("required", "PARTIAL"): "HIGH",
    ("required", "NEEDS_REVIEW"): "HIGH",
    ("preferred", "NOT_FOUND"): "MEDIUM",
    ("preferred", "PARTIAL"): "LOW",
    ("preferred", "NEEDS_REVIEW"): "LOW",
}


def assign_priority(importance: str, match_state: MatchState) -> Optional[RecommendationPriority]:
    """None for MATCHED -- a fully matched requirement has nothing to recommend. Any
    importance value other than "required" is treated as "preferred" (the same default
    Requirement.importance itself uses), never silently escalated to CRITICAL by an
    unrecognized value."""
    if match_state == "MATCHED":
        return None
    key_importance = "required" if importance == "required" else "preferred"
    return _PRIORITY_TABLE[(key_importance, match_state)]


def requires_confirmation(match_state: MatchState) -> bool:
    """Every state other than MATCHED reflects an inference, not a verified fact -- the
    candidate must confirm before anything is treated as settled. Mirrors the brief's own
    Docker example: a NOT_FOUND requirement is never auto-added as a resume skill."""
    return match_state != "MATCHED"
