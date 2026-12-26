"""TALVIORA AI M4 Phase 3 -- deterministic Next Actions and fingerprint-based dismissal.

Each rule in app/services/job_applications/next_actions.py is exercised through the API under
a pinned clock: when it fires, when it does not, its priority, its grounded explanation, and
its relevant_date. Dismissal is checked against the fingerprint contract: hidden while the
inputs are unchanged (however much time passes), back the moment an input changes, and never
dismissable from a stale screen. No AI is consulted, which the broken-provider test pins.
"""

import datetime

import pytest

from app.core.config import settings
from app.models.next_action_dismissal import NextActionDismissal
from tests.fixtures.job_hunt_os_helpers import (
    BASE_NOW,
    create_application,
    create_reminder,
    freeze,
    iso,
    move,
    session,
    signup,
)

D = datetime.timedelta(days=1)
H = datetime.timedelta(hours=1)


@pytest.fixture()
def frozen(monkeypatch):
    return freeze(monkeypatch)


@pytest.fixture()
def headers(client, frozen):
    return signup(client, "next-actions@example.com")


def _actions(client, headers, **params) -> dict:
    resp = client.get("/job-applications/next-actions", params=params, headers=headers)
    assert resp.status_code == 200, resp.text
    return resp.json()


def _by_type(body, action_type):
    return [a for a in body["actions"] if a["action_type"] == action_type]


def _one(body, action_type):
    found = _by_type(body, action_type)
    assert len(found) == 1, body
    return found[0]


def _dismiss(client, headers, action, **overrides):
    payload = {
        "action_type": action["action_type"],
        "subject_type": action["subject_type"],
        "subject_id": action["subject_id"],
        "fingerprint": action["fingerprint"],
    }
    payload.update(overrides)
    return client.post("/job-applications/next-actions/dismissals", json=payload, headers=headers)


def _applied_days_ago(client, headers, frozen, days, company="Umbrella"):
    frozen.now = BASE_NOW - days * D
    app = create_application(client, headers, role_title="Data Analyst", company_name=company, status="applied")
    frozen.now = BASE_NOW
    return app


class TestStartAndRevisitPipeline:
    def test_an_empty_profile_is_told_to_start(self, client, headers):
        body = _actions(client, headers)
        action = _one(body, "start_pipeline")
        assert action["priority"] == "low"
        assert action["subject_type"] == "profile"
        assert action["explanation_source"] == "rules"
        assert "aren't tracking any job applications" in action["explanation"]
        assert action["fingerprint"] == "v1|open=0|total=0"
        assert action["action_id"] == f"start_pipeline:profile:{action['subject_id']}"
        assert body["generated_at"] == iso(BASE_NOW)

    def test_a_pipeline_of_only_closed_applications_is_told_to_start_again(self, client, headers, frozen):
        for company in ("Acme", "Globex"):
            app = create_application(client, headers, company_name=company, status="applied")
            move(client, headers, app["id"], "rejected")
        action = _one(_actions(client, headers), "start_pipeline")
        assert action["explanation"].startswith("All 2 of your tracked applications are closed.")
        assert action["fingerprint"] == "v1|open=0|total=2"

    def test_an_idle_pipeline_is_flagged_after_fourteen_days(self, client, headers, frozen):
        frozen.now = BASE_NOW - 15 * D
        create_application(client, headers, company_name="Stark")  # saved: never a follow-up
        frozen.now = BASE_NOW
        action = _one(_actions(client, headers), "revisit_pipeline")
        assert action["priority"] == "low"
        assert action["relevant_date"] == iso(BASE_NOW - 15 * D)
        assert action["explanation"] == (
            "None of your applications has had any activity for 15 days. You have 1 open application: "
            "update where each one stands, or add new ones."
        )

    def test_a_pipeline_with_recent_activity_is_left_alone(self, client, headers, frozen):
        frozen.now = BASE_NOW - 13 * D
        create_application(client, headers, company_name="Wayne")
        frozen.now = BASE_NOW
        body = _actions(client, headers)
        assert _by_type(body, "revisit_pipeline") == [] and _by_type(body, "start_pipeline") == []


class TestOverdueReminders:
    def test_an_overdue_reminder_is_a_high_priority_action(self, client, headers, frozen):
        app = create_application(client, headers, role_title="QA Engineer", company_name="Hooli")
        reminder = create_reminder(client, headers, app["id"], frozen.aware(hours=1), title="Send portfolio").json()
        assert _by_type(_actions(client, headers), "complete_overdue_reminder") == []

        frozen.advance(hours=3)
        action = _one(_actions(client, headers), "complete_overdue_reminder")
        assert action["priority"] == "high"
        assert action["title"] == "Finish your reminder: Send portfolio"
        assert action["explanation"] == (
            "This reminder for QA Engineer at Hooli was due 2 hours ago and is still open. "
            "Complete it, or snooze it to a better time."
        )
        assert action["subject_type"] == "application_reminder" and action["subject_id"] == reminder["id"]
        assert action["reminder_id"] == reminder["id"] and action["job_application_id"] == app["id"]
        assert action["relevant_date"] == reminder["due_at"]
        assert action["fingerprint"] == f"v1|pending|{reminder['due_at']}"

    def test_completing_or_snoozing_the_reminder_clears_the_action(self, client, headers, frozen):
        app = create_application(client, headers)
        first = create_reminder(client, headers, app["id"], frozen.aware(minutes=10)).json()
        second = create_reminder(client, headers, app["id"], frozen.aware(minutes=10)).json()
        frozen.advance(hours=1)
        assert len(_by_type(_actions(client, headers), "complete_overdue_reminder")) == 2
        client.post(f"/job-applications/reminders/{first['id']}/complete", headers=headers)
        client.post(f"/job-applications/reminders/{second['id']}/snooze", json={"snooze_minutes": 60}, headers=headers)
        assert _by_type(_actions(client, headers), "complete_overdue_reminder") == []


class TestInterviews:
    def _interview(self, client, headers, app, **body):
        resp = client.post(f"/job-applications/{app['id']}/interviews", json=body, headers=headers)
        assert resp.status_code == 201, resp.text
        return resp.json()

    def test_an_interview_within_two_days_is_high_priority(self, client, headers, frozen):
        app = create_application(client, headers, role_title="ML Engineer", company_name="Initech")
        interview = self._interview(client, headers, app, interview_type="technical", scheduled_at=frozen.aware(hours=30))
        action = _one(_actions(client, headers), "prepare_for_interview")
        assert action["priority"] == "high"
        assert action["title"] == "Prepare for your technical interview at Initech"
        assert action["explanation"] == (
            "Round 1 for ML Engineer at Initech starts in 30 hours. You haven't added any preparation notes for it yet."
        )
        assert action["interview_id"] == interview["id"] and action["subject_type"] == "application_interview"
        assert action["relevant_date"] == interview["scheduled_at"]

    def test_an_interview_later_in_the_week_is_medium_and_prep_notes_change_the_wording(self, client, headers, frozen):
        app = create_application(client, headers, company_name="Initech")
        self._interview(client, headers, app, scheduled_at=frozen.aware(days=4), prep_notes="Behavioural stories")
        action = _one(_actions(client, headers), "prepare_for_interview")
        assert action["priority"] == "medium"
        assert action["title"] == "Prepare for your interview at Initech"
        assert "preparation notes" not in action["explanation"]
        assert "starts in 4 days" in action["explanation"]

    def test_interviews_outside_the_window_or_no_longer_pending_are_ignored(self, client, headers, frozen):
        app = create_application(client, headers)
        self._interview(client, headers, app, scheduled_at=frozen.aware(days=8))
        self._interview(client, headers, app, scheduled_at=frozen.aware(days=-1), outcome="passed")
        self._interview(client, headers, app)  # unscheduled
        cancelled = self._interview(client, headers, app, scheduled_at=frozen.aware(days=1))
        client.post(f"/job-applications/interviews/{cancelled['id']}/cancel", headers=headers)
        assert _by_type(_actions(client, headers), "prepare_for_interview") == []

    def test_an_interview_on_a_closed_application_is_ignored(self, client, headers, frozen):
        app = create_application(client, headers, status="applied")
        self._interview(client, headers, app, scheduled_at=frozen.aware(days=1))
        move(client, headers, app["id"], "withdrawn")
        assert _by_type(_actions(client, headers), "prepare_for_interview") == []


class TestOffers:
    def test_an_offer_waiting_for_a_decision_is_high_priority(self, client, headers, frozen):
        app = _applied_days_ago(client, headers, frozen, 10, company="Cyberdyne")
        frozen.now = BASE_NOW - 3 * D
        move(client, headers, app["id"], "offer")
        frozen.now = BASE_NOW
        action = _one(_actions(client, headers), "review_offer")
        assert action["priority"] == "high"
        assert action["title"] == "Decide on your offer from Cyberdyne"
        assert action["explanation"] == (
            "You recorded an offer for Data Analyst at Cyberdyne 3 days ago. "
            "Review it, then record your decision on the application."
        )
        assert action["relevant_date"] == iso(BASE_NOW - 3 * D)
        move(client, headers, app["id"], "rejected")
        assert _by_type(_actions(client, headers), "review_offer") == []


class TestStaleApplications:
    def test_an_application_idle_for_a_week_needs_a_follow_up(self, client, headers, frozen):
        app = _applied_days_ago(client, headers, frozen, 8)
        action = _one(_actions(client, headers), "follow_up_application")
        assert action["priority"] == "medium"
        assert action["title"] == "Follow up on Data Analyst at Umbrella"
        assert action["explanation"].startswith(
            "Nothing has happened on this application for 8 days, and it is still at the applied stage."
        )
        assert action["job_application_id"] == app["id"]
        assert action["relevant_date"] == iso(BASE_NOW - 8 * D)

    def test_six_idle_days_or_a_non_follow_up_status_are_not_stale(self, client, headers, frozen):
        _applied_days_ago(client, headers, frozen, 6, company="Recent")
        frozen.now = BASE_NOW - 30 * D
        create_application(client, headers, company_name="Just Saved")
        frozen.now = BASE_NOW
        assert _by_type(_actions(client, headers), "follow_up_application") == []

    def test_an_active_reminder_or_an_upcoming_interview_already_covers_it(self, client, headers, frozen):
        with_reminder = _applied_days_ago(client, headers, frozen, 9, company="Reminded")
        with_interview = _applied_days_ago(client, headers, frozen, 9, company="Interviewing")
        create_reminder(client, headers, with_reminder["id"], frozen.aware(days=2))
        client.post(
            f"/job-applications/{with_interview['id']}/interviews",
            json={"scheduled_at": frozen.aware(days=10)},
            headers=headers,
        )
        assert _by_type(_actions(client, headers), "follow_up_application") == []

    def test_a_completed_reminder_counts_as_activity(self, client, headers, frozen):
        app = _applied_days_ago(client, headers, frozen, 10)
        frozen.now = BASE_NOW - 2 * D
        reminder = create_reminder(client, headers, app["id"], frozen.aware(hours=1)).json()
        client.post(f"/job-applications/reminders/{reminder['id']}/complete", headers=headers)
        frozen.now = BASE_NOW
        assert _by_type(_actions(client, headers), "follow_up_application") == []


class TestOrderingAndLimit:
    def test_actions_are_ordered_by_priority_then_date(self, client, headers, frozen):
        stale = _applied_days_ago(client, headers, frozen, 9, company="Stale")
        offer_app = _applied_days_ago(client, headers, frozen, 12, company="Offer")
        frozen.now = BASE_NOW - 1 * D
        move(client, headers, offer_app["id"], "offer")
        frozen.now = BASE_NOW
        reminder_app = create_application(client, headers, company_name="Reminder")
        create_reminder(client, headers, reminder_app["id"], frozen.aware(minutes=1))
        frozen.advance(hours=1)

        body = _actions(client, headers)
        assert [(a["priority"], a["action_type"]) for a in body["actions"]] == [
            ("high", "review_offer"),  # relevant_date one day back
            ("high", "complete_overdue_reminder"),  # due 59 minutes back
            ("medium", "follow_up_application"),
        ]
        assert body["actions"][2]["job_application_id"] == stale["id"]
        assert body["total_available"] == 3 and body["dismissed_count"] == 0

        limited = _actions(client, headers, limit=1)
        assert len(limited["actions"]) == 1 and limited["total_available"] == 3

    @pytest.mark.parametrize("limit", [0, 101])
    def test_an_out_of_range_limit_is_refused(self, client, headers, limit):
        resp = client.get("/job-applications/next-actions", params={"limit": limit}, headers=headers)
        assert resp.status_code == 422


class TestDismissal:
    def _overdue(self, client, headers, frozen):
        app = create_application(client, headers)
        reminder = create_reminder(client, headers, app["id"], frozen.aware(minutes=10)).json()
        frozen.advance(hours=1)
        return reminder, _one(_actions(client, headers), "complete_overdue_reminder")

    def test_a_dismissed_action_stays_hidden_while_its_inputs_are_unchanged(self, client, headers, frozen):
        _, action = self._overdue(client, headers, frozen)
        assert _dismiss(client, headers, action).status_code == 204
        body = _actions(client, headers)
        assert _by_type(body, "complete_overdue_reminder") == []
        assert body["dismissed_count"] == 1
        frozen.advance(days=3)  # time alone never resurfaces it
        assert _by_type(_actions(client, headers), "complete_overdue_reminder") == []

    def test_a_changed_input_brings_the_action_back(self, client, headers, frozen):
        reminder, action = self._overdue(client, headers, frozen)
        _dismiss(client, headers, action)
        client.post(f"/job-applications/reminders/{reminder['id']}/snooze", json={"snooze_minutes": 30}, headers=headers)
        frozen.advance(hours=1)
        back = _one(_actions(client, headers), "complete_overdue_reminder")
        assert back["fingerprint"] != action["fingerprint"]
        assert back["fingerprint"].startswith("v1|snoozed|")
        # ...and it can be dismissed again; the one dismissal row is updated, not duplicated.
        assert _dismiss(client, headers, back).status_code == 204
        assert session().query(NextActionDismissal).count() == 1
        assert _by_type(_actions(client, headers), "complete_overdue_reminder") == []

    def test_dismissing_twice_is_harmless(self, client, headers, frozen):
        _, action = self._overdue(client, headers, frozen)
        assert _dismiss(client, headers, action).status_code == 204
        assert _dismiss(client, headers, action).status_code == 204
        assert session().query(NextActionDismissal).count() == 1

    def test_a_stale_or_unknown_recommendation_cannot_be_dismissed(self, client, headers, frozen):
        _, action = self._overdue(client, headers, frozen)
        assert _dismiss(client, headers, action, fingerprint="v1|pending|2020-01-01T00:00:00").status_code == 409
        assert _dismiss(client, headers, action, subject_id=999_999).status_code == 409
        assert _dismiss(client, headers, action, action_type="review_offer").status_code == 409
        assert session().query(NextActionDismissal).count() == 0

    def test_an_unknown_action_type_is_refused(self, client, headers, frozen):
        _, action = self._overdue(client, headers, frozen)
        assert _dismiss(client, headers, action, action_type="do_everything").status_code == 422

    def test_another_student_cannot_dismiss_this_students_action(self, client, headers, frozen):
        _, action = self._overdue(client, headers, frozen)
        other = signup(client, "next-actions-other@example.com")
        assert _dismiss(client, other, action).status_code == 409
        assert _one(_actions(client, headers), "complete_overdue_reminder")["action_id"] == action["action_id"]

    def test_dismissing_the_start_prompt_hides_it_until_the_pipeline_changes(self, client, headers, frozen):
        action = _one(_actions(client, headers), "start_pipeline")
        _dismiss(client, headers, action)
        assert _by_type(_actions(client, headers), "start_pipeline") == []
        app = create_application(client, headers, status="applied")
        move(client, headers, app["id"], "withdrawn")
        back = _one(_actions(client, headers), "start_pipeline")
        assert back["fingerprint"] == "v1|open=0|total=1"


class TestIndependence:
    def test_next_actions_never_depend_on_the_ai_provider(self, client, headers, frozen, monkeypatch):
        monkeypatch.setattr(settings, "ai_provider", "deliberately-broken")
        app = _applied_days_ago(client, headers, frozen, 8)
        action = _one(_actions(client, headers), "follow_up_application")
        assert action["explanation_source"] == "rules"
        assert _dismiss(client, headers, action).status_code == 204
        assert app["id"] == action["job_application_id"]

    def test_actions_are_per_profile(self, client, headers, frozen):
        _applied_days_ago(client, headers, frozen, 8)
        other = signup(client, "next-actions-third@example.com")
        assert [a["action_type"] for a in _actions(client, other)["actions"]] == ["start_pipeline"]
