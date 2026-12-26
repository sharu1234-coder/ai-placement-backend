"""TALVIORA AI M4 Phase 3 -- ApplicationReminder lifecycle through the API.

Covers every lifecycle operation, idempotent retries, the reminder_* feed events and their
reference_id, read-time overdue derivation, timezone and DST normalisation, cross-profile
isolation, and the route ordering that keeps /job-applications/{application_id} from
swallowing the new fixed paths. Time is pinned (tests/fixtures/job_hunt_os_helpers.freeze),
never slept through.
"""

import datetime

import pytest

from app.models.application_reminder import ApplicationReminder
from app.models.notification_event import NotificationEvent
from app.services.job_applications import reminders as reminder_service
from tests.fixtures.job_hunt_os_helpers import (
    create_application,
    create_reminder,
    freeze,
    iso,
    pending_events,
    session,
    signup,
)


@pytest.fixture()
def frozen(monkeypatch):
    return freeze(monkeypatch)


@pytest.fixture()
def headers(client):
    return signup(client, "reminders@example.com")


@pytest.fixture()
def other_headers(client):
    return signup(client, "reminders-other@example.com")


@pytest.fixture()
def application(client, headers, frozen):
    return create_application(client, headers, role_title="Data Engineer", company_name="Globex")


def _reminder(client, headers, application, frozen, due_at=None, **overrides):
    resp = create_reminder(client, headers, application["id"], due_at or frozen.aware(days=2), **overrides)
    assert resp.status_code == 201, resp.text
    return resp.json()


class TestRouteOrdering:
    """The new fixed paths are registered before GET /job-applications/{application_id}; if
    that order ever flips, these answer 422 ("not a valid integer") instead of 200."""

    @pytest.mark.parametrize(
        "path",
        [
            "/job-applications/reminders/active",
            "/job-applications/interviews/upcoming",
            "/job-applications/analytics",
            "/job-applications/next-actions",
        ],
    )
    def test_fixed_paths_are_not_captured_by_the_application_id_route(self, client, headers, path):
        resp = client.get(path, headers=headers)
        assert resp.status_code == 200, resp.text

    def test_the_new_routes_require_authentication(self, client):
        assert client.get("/job-applications/reminders/active").status_code == 401
        assert client.post("/job-applications/reminders/1/complete").status_code == 401


class TestCreate:
    def test_create_returns_the_reminder_with_derived_fields_and_its_application(self, client, headers, application, frozen):
        resp = create_reminder(client, headers, application["id"], frozen.aware(days=2), notes="Ask about timeline")
        assert resp.status_code == 201, resp.text
        body = resp.json()
        assert body["job_application_id"] == application["id"]
        assert body["kind"] == "follow_up"
        assert body["title"] == "Email the recruiter"
        assert body["notes"] == "Ask about timeline"
        assert body["status"] == "pending"
        assert body["due_at"] == iso(frozen.at(days=2))
        assert body["effective_due_at"] == body["due_at"]
        assert body["is_active"] is True
        assert body["is_overdue"] is False
        assert body["snoozed_until"] is None and body["completed_at"] is None
        assert body["application"] == {
            "id": application["id"],
            "role_title": "Data Engineer",
            "company_name": "Globex",
            "status": "saved",
        }

    def test_create_emits_one_reminder_created_event_with_the_reminder_id(self, client, headers, application, frozen):
        reminder = _reminder(client, headers, application, frozen)
        events = pending_events(client, headers)
        assert [(e["kind"], e["reference_id"]) for e in events] == [("reminder_created", reminder["id"])]
        assert events[0]["title"] == "Reminder set"
        assert "Email the recruiter" in events[0]["body"] and "Globex" in events[0]["body"]

    def test_whitespace_is_trimmed_and_a_blank_title_is_refused(self, client, headers, application, frozen):
        resp = create_reminder(client, headers, application["id"], frozen.aware(days=1), title="  Call HR  ")
        assert resp.status_code == 201
        assert resp.json()["title"] == "Call HR"
        resp = create_reminder(client, headers, application["id"], frozen.aware(days=1), title="   ")
        assert resp.status_code == 422

    def test_an_unknown_kind_is_refused(self, client, headers, application, frozen):
        resp = create_reminder(client, headers, application["id"], frozen.aware(days=1), kind="nag")
        assert resp.status_code == 422

    def test_a_reminder_on_a_missing_application_is_a_404(self, client, headers, frozen):
        resp = create_reminder(client, headers, 999_999, frozen.aware(days=1))
        assert resp.status_code == 404

    def test_the_active_reminder_cap_is_enforced(self, client, headers, application, frozen, monkeypatch):
        monkeypatch.setattr(reminder_service, "MAX_ACTIVE_REMINDERS_PER_PROFILE", 2)
        _reminder(client, headers, application, frozen)
        second = _reminder(client, headers, application, frozen)
        resp = create_reminder(client, headers, application["id"], frozen.aware(days=3))
        assert resp.status_code == 409
        # A finished reminder frees its slot.
        client.post(f"/job-applications/reminders/{second['id']}/complete", headers=headers)
        assert create_reminder(client, headers, application["id"], frozen.aware(days=3)).status_code == 201


class TestTimestamps:
    def test_a_timestamp_without_an_offset_is_refused(self, client, headers, application, frozen):
        naive = frozen.at(days=1).isoformat()  # no offset
        resp = create_reminder(client, headers, application["id"], naive)
        assert resp.status_code == 422

    def test_an_offset_timestamp_is_stored_and_returned_as_naive_utc(self, client, headers, application, frozen):
        resp = create_reminder(client, headers, application["id"], "2027-01-10T09:30:00+05:30")
        assert resp.status_code == 201
        assert resp.json()["due_at"] == "2027-01-10T04:00:00"

    def test_the_same_local_wall_time_either_side_of_a_dst_change_maps_to_different_utc(
        self, client, headers, application, frozen
    ):
        # US clocks go forward on 2027-03-14. 09:00 in New York is 14:00 UTC the day before
        # (EST, -05:00) and 13:00 UTC the day after (EDT, -04:00). The client resolves the
        # offset with its own tz rules; the server must honour whichever offset it was sent.
        before = create_reminder(client, headers, application["id"], "2027-03-13T09:00:00-05:00").json()
        after = create_reminder(client, headers, application["id"], "2027-03-15T09:00:00-04:00").json()
        assert before["due_at"] == "2027-03-13T14:00:00"
        assert after["due_at"] == "2027-03-15T13:00:00"

    def test_a_snooze_in_minutes_is_elapsed_time_across_a_dst_change(self, client, headers, application, monkeypatch):
        # Pinned to 08:00 UTC on 2027-03-13 (03:00 in New York, EST). A 24-hour snooze lands at
        # exactly the same UTC time the next day -- which New York shows as 05:00 EDT, not
        # 04:00, because the wall clock jumped. The server deals only in elapsed time.
        frozen = freeze(monkeypatch, datetime.datetime(2027, 3, 13, 8, 0, 0))
        reminder = create_reminder(client, headers, application["id"], frozen.aware(hours=1)).json()
        resp = client.post(
            f"/job-applications/reminders/{reminder['id']}/snooze", json={"snooze_minutes": 1440}, headers=headers
        )
        assert resp.status_code == 200, resp.text
        assert resp.json()["snoozed_until"] == "2027-03-14T08:00:00"

    def test_a_due_time_well_in_the_past_is_refused_but_slight_clock_skew_is_not(
        self, client, headers, application, frozen
    ):
        assert create_reminder(client, headers, application["id"], frozen.aware(hours=-1)).status_code == 422
        assert create_reminder(client, headers, application["id"], frozen.aware(minutes=-2)).status_code == 201

    def test_a_due_time_more_than_three_years_ahead_is_refused(self, client, headers, application, frozen):
        assert create_reminder(client, headers, application["id"], frozen.aware(days=3 * 366 + 1)).status_code == 422


class TestIdempotentCreate:
    def test_a_retry_with_the_same_key_returns_the_same_reminder_and_writes_nothing(
        self, client, headers, application, frozen
    ):
        first = create_reminder(client, headers, application["id"], frozen.aware(days=1), key="and-create-0001")
        retry = create_reminder(client, headers, application["id"], frozen.aware(days=1), key="and-create-0001")
        assert first.status_code == 201 and retry.status_code == 201
        assert retry.json()["id"] == first.json()["id"]
        db = session()
        assert db.query(ApplicationReminder).count() == 1
        assert [e["kind"] for e in pending_events(client, headers)] == ["reminder_created"]

    def test_the_same_instant_with_a_different_offset_is_the_same_request(self, client, headers, application, frozen):
        first = create_reminder(client, headers, application["id"], "2027-01-10T09:30:00+05:30", key="and-create-0002")
        retry = create_reminder(client, headers, application["id"], "2027-01-10T04:00:00+00:00", key="and-create-0002")
        assert retry.status_code == 201
        assert retry.json()["id"] == first.json()["id"]

    def test_reusing_a_key_for_a_different_reminder_is_a_409(self, client, headers, application, frozen):
        create_reminder(client, headers, application["id"], frozen.aware(days=1), key="and-create-0003")
        resp = create_reminder(
            client, headers, application["id"], frozen.aware(days=1), key="and-create-0003", title="Something else"
        )
        assert resp.status_code == 409

    def test_a_malformed_key_is_a_400(self, client, headers, application, frozen):
        resp = create_reminder(client, headers, application["id"], frozen.aware(days=1), key="bad key!")
        assert resp.status_code == 400

    def test_a_key_does_not_cross_profiles(self, client, headers, other_headers, application, frozen):
        mine = create_reminder(client, headers, application["id"], frozen.aware(days=1), key="and-shared-0004")
        theirs_app = create_application(client, other_headers)
        theirs = create_reminder(client, other_headers, theirs_app["id"], frozen.aware(days=1), key="and-shared-0004")
        assert theirs.status_code == 201
        assert theirs.json()["id"] != mine.json()["id"]


class TestComplete:
    def test_complete_finishes_the_reminder_and_emits_one_event(self, client, headers, application, frozen):
        reminder = _reminder(client, headers, application, frozen)
        resp = client.post(f"/job-applications/reminders/{reminder['id']}/complete", headers=headers)
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert body["status"] == "completed"
        assert body["completed_at"] == iso(frozen.now)
        assert body["is_active"] is False and body["is_overdue"] is False
        assert body["effective_due_at"] is None
        events = pending_events(client, headers)
        assert [(e["kind"], e["reference_id"]) for e in events] == [
            ("reminder_created", reminder["id"]),
            ("reminder_completed", reminder["id"]),
        ]

    def test_completing_again_is_a_no_op_with_no_second_event(self, client, headers, application, frozen):
        reminder = _reminder(client, headers, application, frozen)
        client.post(f"/job-applications/reminders/{reminder['id']}/complete", headers=headers)
        frozen.advance(minutes=5)
        again = client.post(f"/job-applications/reminders/{reminder['id']}/complete", headers=headers)
        assert again.status_code == 200
        assert again.json()["completed_at"] == iso(frozen.at(minutes=-5))  # unchanged
        kinds = [e["kind"] for e in pending_events(client, headers)]
        assert kinds.count("reminder_completed") == 1

    def test_a_snoozed_reminder_can_be_completed_and_its_snooze_is_cleared(self, client, headers, application, frozen):
        reminder = _reminder(client, headers, application, frozen)
        client.post(f"/job-applications/reminders/{reminder['id']}/snooze", json={"snooze_minutes": 60}, headers=headers)
        body = client.post(f"/job-applications/reminders/{reminder['id']}/complete", headers=headers).json()
        assert body["status"] == "completed"
        assert body["snoozed_until"] is None

    def test_a_cancelled_reminder_cannot_be_completed(self, client, headers, application, frozen):
        reminder = _reminder(client, headers, application, frozen)
        client.post(f"/job-applications/reminders/{reminder['id']}/cancel", headers=headers)
        resp = client.post(f"/job-applications/reminders/{reminder['id']}/complete", headers=headers)
        assert resp.status_code == 409


class TestCancel:
    def test_cancel_emits_reminder_cancelled_once(self, client, headers, application, frozen):
        reminder = _reminder(client, headers, application, frozen)
        first = client.post(f"/job-applications/reminders/{reminder['id']}/cancel", headers=headers)
        second = client.post(f"/job-applications/reminders/{reminder['id']}/cancel", headers=headers)
        assert first.status_code == 200 and second.status_code == 200
        assert first.json()["status"] == "cancelled"
        assert first.json()["completed_at"] is None
        kinds = [(e["kind"], e["reference_id"]) for e in pending_events(client, headers)]
        assert kinds.count(("reminder_cancelled", reminder["id"])) == 1

    def test_a_completed_reminder_cannot_be_cancelled(self, client, headers, application, frozen):
        reminder = _reminder(client, headers, application, frozen)
        client.post(f"/job-applications/reminders/{reminder['id']}/complete", headers=headers)
        assert client.post(f"/job-applications/reminders/{reminder['id']}/cancel", headers=headers).status_code == 409


class TestSnooze:
    def test_snooze_by_minutes_sets_the_next_alert_and_emits_nothing(self, client, headers, application, frozen):
        reminder = _reminder(client, headers, application, frozen)
        resp = client.post(
            f"/job-applications/reminders/{reminder['id']}/snooze", json={"snooze_minutes": 90}, headers=headers
        )
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert body["status"] == "snoozed"
        assert body["snoozed_until"] == iso(frozen.at(minutes=90))
        assert body["effective_due_at"] == body["snoozed_until"]
        assert body["due_at"] == reminder["due_at"]  # the original due time is history, kept
        assert [e["kind"] for e in pending_events(client, headers)] == ["reminder_created"]

    def test_snooze_until_an_absolute_time(self, client, headers, application, frozen):
        reminder = _reminder(client, headers, application, frozen)
        resp = client.post(
            f"/job-applications/reminders/{reminder['id']}/snooze",
            json={"snoozed_until": "2027-01-05T09:00:00+05:30"},
            headers=headers,
        )
        assert resp.status_code == 200
        assert resp.json()["snoozed_until"] == "2027-01-05T03:30:00"

    @pytest.mark.parametrize(
        "body",
        [
            {},
            {"snooze_minutes": 30, "snoozed_until": "2027-01-05T09:00:00+00:00"},
            {"snooze_minutes": 2},
            {"snooze_minutes": 43201},
            {"snoozed_until": "2027-01-05T09:00:00"},
        ],
    )
    def test_invalid_snooze_requests_are_refused(self, client, headers, application, frozen, body):
        reminder = _reminder(client, headers, application, frozen)
        resp = client.post(f"/job-applications/reminders/{reminder['id']}/snooze", json=body, headers=headers)
        assert resp.status_code == 422

    def test_snoozing_into_the_past_or_beyond_thirty_days_is_refused(self, client, headers, application, frozen):
        reminder = _reminder(client, headers, application, frozen)
        url = f"/job-applications/reminders/{reminder['id']}/snooze"
        assert client.post(url, json={"snoozed_until": frozen.aware(minutes=-10)}, headers=headers).status_code == 422
        assert client.post(url, json={"snoozed_until": frozen.aware(days=31)}, headers=headers).status_code == 422

    def test_a_finished_reminder_cannot_be_snoozed(self, client, headers, application, frozen):
        reminder = _reminder(client, headers, application, frozen)
        client.post(f"/job-applications/reminders/{reminder['id']}/complete", headers=headers)
        resp = client.post(
            f"/job-applications/reminders/{reminder['id']}/snooze", json={"snooze_minutes": 30}, headers=headers
        )
        assert resp.status_code == 409

    def test_a_retried_relative_snooze_does_not_push_the_alert_back_twice(self, client, headers, application, frozen):
        reminder = _reminder(client, headers, application, frozen)
        url = f"/job-applications/reminders/{reminder['id']}/snooze"
        first = client.post(url, json={"snooze_minutes": 60}, headers={**headers, "Idempotency-Key": "and-snooze-0001"})
        frozen.advance(minutes=3)  # the retry arrives later
        retry = client.post(url, json={"snooze_minutes": 60}, headers={**headers, "Idempotency-Key": "and-snooze-0001"})
        assert retry.status_code == 200
        assert retry.json()["snoozed_until"] == first.json()["snoozed_until"]


class TestReschedule:
    def test_a_new_due_time_reschedules_and_clears_a_snooze_without_an_event(self, client, headers, application, frozen):
        reminder = _reminder(client, headers, application, frozen)
        client.post(f"/job-applications/reminders/{reminder['id']}/snooze", json={"snooze_minutes": 60}, headers=headers)
        resp = client.patch(
            f"/job-applications/reminders/{reminder['id']}", json={"due_at": frozen.aware(days=5)}, headers=headers
        )
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert body["status"] == "pending"
        assert body["snoozed_until"] is None
        assert body["due_at"] == iso(frozen.at(days=5))
        assert body["effective_due_at"] == body["due_at"]
        assert [e["kind"] for e in pending_events(client, headers)] == ["reminder_created"]

    def test_editing_text_fields_and_clearing_notes(self, client, headers, application, frozen):
        reminder = _reminder(client, headers, application, frozen, notes="old notes")
        url = f"/job-applications/reminders/{reminder['id']}"
        body = client.patch(url, json={"title": "Send thank-you note", "kind": "custom"}, headers=headers).json()
        assert body["title"] == "Send thank-you note" and body["kind"] == "custom"
        assert body["notes"] == "old notes" and body["due_at"] == reminder["due_at"]
        assert client.patch(url, json={"clear_notes": True}, headers=headers).json()["notes"] is None

    def test_a_finished_reminder_cannot_be_edited(self, client, headers, application, frozen):
        reminder = _reminder(client, headers, application, frozen)
        client.post(f"/job-applications/reminders/{reminder['id']}/cancel", headers=headers)
        resp = client.patch(
            f"/job-applications/reminders/{reminder['id']}", json={"due_at": frozen.aware(days=5)}, headers=headers
        )
        assert resp.status_code == 409

    def test_rescheduling_into_the_past_is_refused(self, client, headers, application, frozen):
        reminder = _reminder(client, headers, application, frozen)
        resp = client.patch(
            f"/job-applications/reminders/{reminder['id']}", json={"due_at": frozen.aware(days=-1)}, headers=headers
        )
        assert resp.status_code == 422


class TestDelete:
    def test_delete_returns_the_id_for_alarm_cancellation_and_emits_nothing(self, client, headers, application, frozen):
        reminder = _reminder(client, headers, application, frozen)
        resp = client.delete(f"/job-applications/reminders/{reminder['id']}", headers=headers)
        assert resp.status_code == 200
        assert resp.json() == {"deleted_reminder_ids": [reminder["id"]]}
        assert client.get(f"/job-applications/reminders/{reminder['id']}", headers=headers).status_code == 404
        assert client.delete(f"/job-applications/reminders/{reminder['id']}", headers=headers).status_code == 404
        assert [e["kind"] for e in pending_events(client, headers)] == ["reminder_created"]

    def test_deleting_an_application_reports_its_reminder_and_interview_ids(self, client, headers, application, frozen):
        reminder = _reminder(client, headers, application, frozen)
        interview = client.post(
            f"/job-applications/{application['id']}/interviews",
            json={"interview_type": "hr", "scheduled_at": frozen.aware(days=3)},
            headers=headers,
        ).json()
        resp = client.delete(f"/job-applications/{application['id']}", headers=headers)
        assert resp.status_code == 200
        assert resp.json() == {"deleted_reminder_ids": [reminder["id"]], "deleted_interview_ids": [interview["id"]]}


class TestReadModels:
    def test_active_lists_only_pending_and_snoozed_soonest_first(self, client, headers, application, frozen):
        later = _reminder(client, headers, application, frozen, due_at=frozen.aware(days=5))
        sooner = _reminder(client, headers, application, frozen, due_at=frozen.aware(days=3))
        snoozed = _reminder(client, headers, application, frozen, due_at=frozen.aware(days=1))
        client.post(f"/job-applications/reminders/{snoozed['id']}/snooze", json={"snooze_minutes": 6000}, headers=headers)
        done = _reminder(client, headers, application, frozen)
        client.post(f"/job-applications/reminders/{done['id']}/complete", headers=headers)
        cancelled = _reminder(client, headers, application, frozen)
        client.post(f"/job-applications/reminders/{cancelled['id']}/cancel", headers=headers)

        body = client.get("/job-applications/reminders/active", headers=headers).json()
        assert body["generated_at"] == iso(frozen.now)
        # snoozed: effective time now + 6000 min (~4.2 days) sits between the two pending ones.
        assert [r["id"] for r in body["reminders"]] == [sooner["id"], snoozed["id"], later["id"]]

    def test_overdue_is_derived_at_read_time_and_never_stored(self, client, headers, application, frozen):
        reminder = _reminder(client, headers, application, frozen, due_at=frozen.aware(hours=1))
        frozen.advance(hours=2)
        body = client.get(f"/job-applications/reminders/{reminder['id']}", headers=headers).json()
        assert body["is_overdue"] is True
        assert body["status"] == "pending"  # still pending: overdue is not a status
        stored = session().query(ApplicationReminder).filter(ApplicationReminder.id == reminder["id"]).one()
        assert stored.status == "pending"
        active = client.get("/job-applications/reminders/active", headers=headers).json()["reminders"]
        assert active[0]["is_overdue"] is True

    def test_a_snoozed_reminder_is_overdue_only_once_its_snooze_passes(self, client, headers, application, frozen):
        reminder = _reminder(client, headers, application, frozen, due_at=frozen.aware(minutes=10))
        frozen.advance(minutes=20)
        client.post(f"/job-applications/reminders/{reminder['id']}/snooze", json={"snooze_minutes": 30}, headers=headers)
        assert client.get(f"/job-applications/reminders/{reminder['id']}", headers=headers).json()["is_overdue"] is False
        frozen.advance(minutes=31)
        assert client.get(f"/job-applications/reminders/{reminder['id']}", headers=headers).json()["is_overdue"] is True

    def test_the_application_history_includes_finished_reminders(self, client, headers, application, frozen):
        first = _reminder(client, headers, application, frozen, due_at=frozen.aware(days=1))
        second = _reminder(client, headers, application, frozen, due_at=frozen.aware(days=2))
        client.post(f"/job-applications/reminders/{first['id']}/complete", headers=headers)
        history = client.get(f"/job-applications/{application['id']}/reminders", headers=headers).json()
        assert [(r["id"], r["status"]) for r in history] == [(first["id"], "completed"), (second["id"], "pending")]


class TestNotificationFeed:
    def test_reference_id_is_null_for_events_from_other_features(self, client, headers, application, frozen):
        _reminder(client, headers, application, frozen)
        db = session()
        profile_id = db.query(ApplicationReminder.profile_id).scalar()
        db.add(NotificationEvent(profile_id=profile_id, kind="mission_completed", title="Done", body="A mission"))
        db.commit()
        events = client.get("/notifications/pending", headers=headers).json()
        by_kind = {e["kind"]: e for e in events}
        assert by_kind["mission_completed"]["reference_id"] is None
        assert by_kind["reminder_created"]["reference_id"] is not None

    def test_acknowledged_reminder_events_are_not_redelivered(self, client, headers, application, frozen):
        _reminder(client, headers, application, frozen)
        events = pending_events(client, headers)
        assert client.post("/notifications/ack", json={"ids": [e["id"] for e in events]}, headers=headers).status_code == 204
        assert pending_events(client, headers) == []


class TestOwnership:
    def test_another_students_reminder_is_a_404_for_every_operation(
        self, client, headers, other_headers, application, frozen
    ):
        reminder = _reminder(client, headers, application, frozen)
        base = f"/job-applications/reminders/{reminder['id']}"
        assert client.get(base, headers=other_headers).status_code == 404
        assert client.patch(base, json={"title": "Hijacked"}, headers=other_headers).status_code == 404
        assert client.post(f"{base}/complete", headers=other_headers).status_code == 404
        assert client.post(f"{base}/cancel", headers=other_headers).status_code == 404
        assert client.post(f"{base}/snooze", json={"snooze_minutes": 30}, headers=other_headers).status_code == 404
        assert client.delete(base, headers=other_headers).status_code == 404
        # ...and nothing about it changed.
        unchanged = client.get(base, headers=headers).json()
        assert unchanged["title"] == "Email the recruiter" and unchanged["status"] == "pending"

    def test_another_students_application_cannot_take_a_reminder_or_list_one(
        self, client, headers, other_headers, application, frozen
    ):
        resp = create_reminder(client, other_headers, application["id"], frozen.aware(days=1))
        assert resp.status_code == 404
        assert client.get(f"/job-applications/{application['id']}/reminders", headers=other_headers).status_code == 404

    def test_the_active_set_and_the_feed_are_per_profile(self, client, headers, other_headers, application, frozen):
        _reminder(client, headers, application, frozen)
        assert client.get("/job-applications/reminders/active", headers=other_headers).json()["reminders"] == []
        assert pending_events(client, other_headers) == []
