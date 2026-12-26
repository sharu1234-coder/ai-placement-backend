"""M4 Phase 3: the request/response vocabularies stay in lockstep with the models and services.

The API validates enums with Pydantic Literals while the models keep their own tuples (there
are no CHECK constraints in migration 6f21b3f26124). If the two drift, the API either refuses
a value the database already holds or accepts one the rest of the code does not understand.
Android mirrors these same strings, so a change here is an API change.
"""

import datetime
from typing import get_args

import pytest

from app.models.application_interview import (
    APPLICATION_INTERVIEW_MODES,
    APPLICATION_INTERVIEW_OUTCOMES,
    APPLICATION_INTERVIEW_TYPES,
)
from app.models.application_reminder import APPLICATION_REMINDER_KINDS, APPLICATION_REMINDER_STATUSES
from app.schemas import job_applications as schemas
from app.services import notification_service
from app.services.job_applications import clock, next_actions, reminders


def test_reminder_vocabularies_match_the_model():
    assert get_args(schemas.ReminderKind) == APPLICATION_REMINDER_KINDS
    assert get_args(schemas.ReminderStatus) == APPLICATION_REMINDER_STATUSES
    assert set(reminders.ACTIVE_STATUSES) < set(APPLICATION_REMINDER_STATUSES)


def test_interview_vocabularies_match_the_model():
    assert get_args(schemas.InterviewType) == APPLICATION_INTERVIEW_TYPES
    assert get_args(schemas.InterviewMode) == APPLICATION_INTERVIEW_MODES
    assert get_args(schemas.InterviewOutcome) == APPLICATION_INTERVIEW_OUTCOMES


def test_the_specified_interview_types_are_all_present():
    # M4 Phase 3: Technical / HR / Managerial / Behavioral / Assessment / Other, added to the
    # Phase 2 set rather than replacing it, so stored rows keep validating.
    assert {"technical", "hr", "managerial", "behavioral", "assessment", "other"} <= set(APPLICATION_INTERVIEW_TYPES)
    assert {"phone_screen", "panel", "final"} <= set(APPLICATION_INTERVIEW_TYPES)
    assert set(next_actions._INTERVIEW_TYPE_LABELS) == set(APPLICATION_INTERVIEW_TYPES)


def test_next_action_priorities_match_the_ranking():
    assert set(get_args(schemas.NextActionPriority)) == set(next_actions.PRIORITY_RANK)


def test_reminder_feed_kinds_fit_the_kind_column():
    assert notification_service.REMINDER_EVENT_KINDS == ("reminder_created", "reminder_completed", "reminder_cancelled")
    assert all(len(kind) <= 40 for kind in notification_service.REMINDER_EVENT_KINDS)


def test_feed_text_is_truncated_to_its_columns():
    long = "x" * 1000
    assert len(notification_service._fit(long, 200)) <= 200
    assert len(notification_service._fit(long, 500)) <= 500
    assert notification_service._fit("short", 200) == "short"


def test_offset_timestamps_normalise_to_naive_utc_and_naive_ones_are_refused():
    ist = datetime.timezone(datetime.timedelta(hours=5, minutes=30))
    assert clock.to_naive_utc(datetime.datetime(2027, 1, 10, 9, 30, tzinfo=ist)) == datetime.datetime(2027, 1, 10, 4, 0)
    with pytest.raises(ValueError):
        clock.to_naive_utc(datetime.datetime(2027, 1, 10, 9, 30))
    assert clock.utcnow().tzinfo is None


def test_fingerprints_are_versioned_and_render_none_explicitly():
    assert next_actions._fingerprint("pending", datetime.datetime(2027, 1, 4, 13, 0)) == "v1|pending|2027-01-04T13:00:00"
    assert next_actions._fingerprint("open=0", None) == "v1|open=0|none"


def test_elapsed_time_wording_never_names_a_date():
    assert next_actions._elapsed(datetime.timedelta(minutes=59)) == "less than an hour"
    assert next_actions._elapsed(datetime.timedelta(hours=1)) == "1 hour"
    assert next_actions._elapsed(datetime.timedelta(hours=47)) == "47 hours"
    assert next_actions._elapsed(datetime.timedelta(hours=49)) == "2 days"
