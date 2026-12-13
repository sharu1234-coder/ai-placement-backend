import pytest

from app.services.recommendation_priority import assign_priority, requires_confirmation


def test_matched_has_no_priority():
    assert assign_priority("required", "MATCHED") is None
    assert assign_priority("preferred", "MATCHED") is None


@pytest.mark.parametrize(
    "importance,match_state,expected",
    [
        ("required", "NOT_FOUND", "CRITICAL"),
        ("required", "PARTIAL", "HIGH"),
        ("required", "NEEDS_REVIEW", "HIGH"),
        ("preferred", "NOT_FOUND", "MEDIUM"),
        ("preferred", "PARTIAL", "LOW"),
        ("preferred", "NEEDS_REVIEW", "LOW"),
    ],
)
def test_priority_table(importance, match_state, expected):
    assert assign_priority(importance, match_state) == expected


def test_required_always_at_least_as_urgent_as_preferred():
    for match_state in ["NOT_FOUND", "PARTIAL", "NEEDS_REVIEW"]:
        order = ["LOW", "MEDIUM", "HIGH", "CRITICAL"]
        required_priority = assign_priority("required", match_state)
        preferred_priority = assign_priority("preferred", match_state)
        assert order.index(required_priority) >= order.index(preferred_priority)


def test_unrecognized_importance_treated_as_preferred_not_escalated():
    assert assign_priority("nice_to_have", "NOT_FOUND") == "MEDIUM"
    assert assign_priority("nice_to_have", "NOT_FOUND") != "CRITICAL"


def test_confirmation_required_for_every_non_matched_state():
    for state in ["NOT_FOUND", "PARTIAL", "NEEDS_REVIEW"]:
        assert requires_confirmation(state) is True


def test_confirmation_not_required_for_matched():
    assert requires_confirmation("MATCHED") is False
