"""TALVIORA AI M4 Phase 3 -- scheduled interview rounds (ApplicationInterview) through the API.

Create / list / detail / update / cancel / delete, the upcoming agenda a device arms its
interview alarms from, meeting-link safety, idempotent create, ownership through the parent
application, and independence from the AI mock-interview feature (/interviews).
"""

import pytest

from app.models.application_interview import ApplicationInterview
from tests.fixtures.job_hunt_os_helpers import create_application, freeze, iso, session, signup


@pytest.fixture()
def frozen(monkeypatch):
    return freeze(monkeypatch)


@pytest.fixture()
def headers(client):
    return signup(client, "interviews@example.com")


@pytest.fixture()
def other_headers(client):
    return signup(client, "interviews-other@example.com")


@pytest.fixture()
def application(client, headers, frozen):
    return create_application(client, headers, role_title="ML Engineer", company_name="Initech")


def _create(client, headers, application_id, key=None, **body):
    extra = {"Idempotency-Key": key} if key else {}
    return client.post(f"/job-applications/{application_id}/interviews", json=body, headers={**headers, **extra})


def _interview(client, headers, application, **body):
    resp = _create(client, headers, application["id"], **body)
    assert resp.status_code == 201, resp.text
    return resp.json()


class TestCreate:
    def test_create_returns_the_round_with_derived_end_time_and_link(self, client, headers, application, frozen):
        resp = _create(
            client,
            headers,
            application["id"],
            interview_type="technical",
            mode="video",
            scheduled_at="2027-01-08T10:00:00+05:30",
            duration_minutes=45,
            location_or_link="https://meet.example.com/abc-defg-hij",
            interviewer_name="Priya Raman",
            prep_notes="Revise system design",
        )
        assert resp.status_code == 201, resp.text
        body = resp.json()
        assert body["job_application_id"] == application["id"]
        assert body["round"] == 1
        assert body["interview_type"] == "technical" and body["mode"] == "video"
        assert body["scheduled_at"] == "2027-01-08T04:30:00"
        assert body["ends_at"] == "2027-01-08T05:15:00"
        assert body["location_or_link"] == "https://meet.example.com/abc-defg-hij"
        assert body["meeting_url"] == "https://meet.example.com/abc-defg-hij"
        assert body["interviewer_name"] == "Priya Raman"
        assert body["prep_notes"] == "Revise system design"
        assert body["outcome"] == "pending"
        assert body["is_upcoming"] is True
        assert body["application"] == {
            "id": application["id"],
            "role_title": "ML Engineer",
            "company_name": "Initech",
            "status": "saved",
        }

    @pytest.mark.parametrize("interview_type", ["technical", "hr", "managerial", "behavioral", "assessment", "other"])
    def test_every_specified_interview_type_is_accepted(self, client, headers, application, frozen, interview_type):
        body = _interview(client, headers, application, interview_type=interview_type, scheduled_at=frozen.aware(days=2))
        assert body["interview_type"] == interview_type

    @pytest.mark.parametrize("interview_type", ["phone_screen", "panel", "final"])
    def test_the_phase_two_types_remain_valid(self, client, headers, application, frozen, interview_type):
        assert _create(client, headers, application["id"], interview_type=interview_type).status_code == 201

    def test_an_unknown_type_or_mode_is_refused(self, client, headers, application, frozen):
        assert _create(client, headers, application["id"], interview_type="vibes").status_code == 422
        assert _create(client, headers, application["id"], mode="carrier_pigeon").status_code == 422

    def test_rounds_number_themselves_unless_given(self, client, headers, application, frozen):
        first = _interview(client, headers, application)
        second = _interview(client, headers, application)
        explicit = _interview(client, headers, application, round=7)
        after = _interview(client, headers, application)
        assert [first["round"], second["round"], explicit["round"], after["round"]] == [1, 2, 7, 8]

    def test_an_unscheduled_round_has_no_times_and_is_not_upcoming(self, client, headers, application, frozen):
        body = _interview(client, headers, application, interview_type="hr")
        assert body["scheduled_at"] is None and body["ends_at"] is None
        assert body["is_upcoming"] is False

    def test_a_past_round_can_be_logged_with_its_outcome(self, client, headers, application, frozen):
        body = _interview(
            client, headers, application, scheduled_at=frozen.aware(days=-10), outcome="passed", feedback="Strong"
        )
        assert body["outcome"] == "passed" and body["is_upcoming"] is False

    def test_a_timestamp_without_an_offset_is_refused(self, client, headers, application, frozen):
        resp = _create(client, headers, application["id"], scheduled_at=frozen.at(days=2).isoformat())
        assert resp.status_code == 422

    def test_a_schedule_outside_the_window_is_refused(self, client, headers, application, frozen):
        assert _create(client, headers, application["id"], scheduled_at=frozen.aware(days=3 * 366 + 1)).status_code == 422
        assert _create(client, headers, application["id"], scheduled_at=frozen.aware(days=-(5 * 366 + 1))).status_code == 422

    @pytest.mark.parametrize("duration", [0, 4, 1441])
    def test_an_implausible_duration_is_refused(self, client, headers, application, frozen, duration):
        assert _create(client, headers, application["id"], duration_minutes=duration).status_code == 422


class TestMeetingLinks:
    def test_plain_text_locations_are_kept_and_never_linkified(self, client, headers, application, frozen):
        body = _interview(client, headers, application, mode="onsite", location_or_link="  Tower B, Floor 4  ")
        assert body["location_or_link"] == "Tower B, Floor 4"
        assert body["meeting_url"] is None

    def test_a_bare_www_link_becomes_https(self, client, headers, application, frozen):
        body = _interview(client, headers, application, location_or_link="www.example.com/room/42")
        assert body["location_or_link"] == "https://www.example.com/room/42"
        assert body["meeting_url"] == "https://www.example.com/room/42"

    @pytest.mark.parametrize(
        "link",
        [
            "javascript:alert(document.cookie)",
            "JavaScript:alert(1)",
            "data:text/html;base64,PHNjcmlwdD4=",
            "intent://scan/#Intent;scheme=zxing;end",
            "file:///etc/passwd",
            "ftp://files.example.com/brief.pdf",
            "http://127.0.0.1:8000/admin",
            "http://localhost/",
            "http://169.254.169.254/latest/meta-data/",
            "http://[::1]/",
            "http://0x7f000001/",
        ],
    )
    def test_unsafe_links_are_refused(self, client, headers, application, frozen, link):
        resp = _create(client, headers, application["id"], location_or_link=link)
        assert resp.status_code == 422, link

    def test_an_unsafe_link_cannot_be_patched_in_either(self, client, headers, application, frozen):
        interview = _interview(client, headers, application, location_or_link="https://meet.example.com/x")
        resp = client.patch(
            f"/job-applications/interviews/{interview['id']}",
            json={"location_or_link": "javascript:alert(1)"},
            headers=headers,
        )
        assert resp.status_code == 422
        stored = client.get(f"/job-applications/interviews/{interview['id']}", headers=headers).json()
        assert stored["location_or_link"] == "https://meet.example.com/x"


class TestIdempotentCreate:
    def test_a_retry_with_the_same_key_returns_the_same_round(self, client, headers, application, frozen):
        # The retry spells the same instant with a different offset: still the same request.
        first = _create(
            client, headers, application["id"], key="and-interview-01", interview_type="hr",
            scheduled_at="2027-01-09T09:00:00+05:30",
        )  # fmt: skip
        retry = _create(
            client, headers, application["id"], key="and-interview-01", interview_type="hr",
            scheduled_at="2027-01-09T03:30:00+00:00",
        )  # fmt: skip
        assert first.status_code == 201 and retry.status_code == 201
        assert retry.json()["id"] == first.json()["id"]
        assert session().query(ApplicationInterview).count() == 1

    def test_reusing_a_key_for_a_different_round_is_a_409(self, client, headers, application, frozen):
        _create(client, headers, application["id"], key="and-interview-02", interview_type="hr")
        resp = _create(client, headers, application["id"], key="and-interview-02", interview_type="technical")
        assert resp.status_code == 409


class TestReadModels:
    def test_the_application_list_puts_scheduled_rounds_first_in_time_order(self, client, headers, application, frozen):
        unscheduled = _interview(client, headers, application, interview_type="hr")
        later = _interview(client, headers, application, scheduled_at=frozen.aware(days=9))
        earlier = _interview(client, headers, application, scheduled_at=frozen.aware(days=-3), outcome="passed")
        listed = client.get(f"/job-applications/{application['id']}/interviews", headers=headers).json()
        assert [i["id"] for i in listed] == [earlier["id"], later["id"], unscheduled["id"]]

    def test_upcoming_spans_applications_and_holds_only_future_pending_rounds(
        self, client, headers, application, frozen
    ):
        other_app = create_application(client, headers, role_title="SRE", company_name="Hooli")
        soon = _interview(client, headers, other_app, scheduled_at=frozen.aware(hours=20))
        later = _interview(client, headers, application, scheduled_at=frozen.aware(days=4))
        _interview(client, headers, application, scheduled_at=frozen.aware(days=-1))  # past
        _interview(client, headers, application)  # unscheduled
        cancelled = _interview(client, headers, application, scheduled_at=frozen.aware(days=2))
        client.post(f"/job-applications/interviews/{cancelled['id']}/cancel", headers=headers)

        body = client.get("/job-applications/interviews/upcoming", headers=headers).json()
        assert body["generated_at"] == iso(frozen.now)
        assert [i["id"] for i in body["interviews"]] == [soon["id"], later["id"]]
        assert body["interviews"][0]["application"]["company_name"] == "Hooli"

    def test_an_interview_stops_being_upcoming_once_its_time_passes(self, client, headers, application, frozen):
        interview = _interview(client, headers, application, scheduled_at=frozen.aware(hours=1))
        frozen.advance(hours=2)
        assert client.get("/job-applications/interviews/upcoming", headers=headers).json()["interviews"] == []
        detail = client.get(f"/job-applications/interviews/{interview['id']}", headers=headers).json()
        assert detail["is_upcoming"] is False and detail["outcome"] == "pending"


class TestUpdate:
    def test_reschedule_and_record_the_outcome(self, client, headers, application, frozen):
        interview = _interview(client, headers, application, scheduled_at=frozen.aware(days=2), duration_minutes=30)
        url = f"/job-applications/interviews/{interview['id']}"
        moved = client.patch(url, json={"scheduled_at": frozen.aware(days=3)}, headers=headers).json()
        assert moved["scheduled_at"] == iso(frozen.at(days=3))
        assert moved["ends_at"] == iso(frozen.at(days=3, minutes=30))
        frozen.advance(days=4)
        done = client.patch(url, json={"outcome": "passed", "feedback": "Moving to onsite"}, headers=headers).json()
        assert done["outcome"] == "passed" and done["feedback"] == "Moving to onsite"
        assert done["updated_at"] == iso(frozen.now)

    def test_fields_can_be_cleared(self, client, headers, application, frozen):
        interview = _interview(
            client,
            headers,
            application,
            scheduled_at=frozen.aware(days=2),
            duration_minutes=60,
            location_or_link="https://meet.example.com/x",
            interviewer_name="Sam",
            prep_notes="STAR stories",
        )
        cleared = client.patch(
            f"/job-applications/interviews/{interview['id']}",
            json={
                "clear_scheduled_at": True,
                "clear_duration_minutes": True,
                "clear_location_or_link": True,
                "clear_interviewer_name": True,
                "clear_prep_notes": True,
            },
            headers=headers,
        ).json()
        for field in ("scheduled_at", "duration_minutes", "ends_at", "location_or_link", "meeting_url",
                      "interviewer_name", "prep_notes"):
            assert cleared[field] is None, field

    def test_a_recruiter_contact_can_be_linked_only_if_it_is_yours(self, client, headers, other_headers, application, frozen):
        mine = client.post("/recruiter-contacts", json={"name": "Asha"}, headers=headers).json()
        theirs = client.post("/recruiter-contacts", json={"name": "Ravi"}, headers=other_headers).json()
        interview = _interview(client, headers, application)
        url = f"/job-applications/interviews/{interview['id']}"
        assert client.patch(url, json={"recruiter_contact_id": theirs["id"]}, headers=headers).status_code == 404
        assert _create(client, headers, application["id"], recruiter_contact_id=theirs["id"]).status_code == 404
        linked = client.patch(url, json={"recruiter_contact_id": mine["id"]}, headers=headers).json()
        assert linked["recruiter_contact_id"] == mine["id"]
        unlinked = client.patch(url, json={"clear_recruiter_contact": True}, headers=headers).json()
        assert unlinked["recruiter_contact_id"] is None


class TestCancelAndDelete:
    def test_cancel_is_an_outcome_and_repeating_it_is_harmless(self, client, headers, application, frozen):
        interview = _interview(client, headers, application, scheduled_at=frozen.aware(days=2))
        first = client.post(f"/job-applications/interviews/{interview['id']}/cancel", headers=headers)
        frozen.advance(minutes=5)
        again = client.post(f"/job-applications/interviews/{interview['id']}/cancel", headers=headers)
        assert first.status_code == 200 and again.status_code == 200
        assert first.json()["outcome"] == "cancelled" and first.json()["is_upcoming"] is False
        assert again.json()["updated_at"] == first.json()["updated_at"]

    @pytest.mark.parametrize("outcome", ["passed", "failed", "no_show"])
    def test_a_round_with_a_recorded_outcome_cannot_be_cancelled(self, client, headers, application, frozen, outcome):
        interview = _interview(client, headers, application, scheduled_at=frozen.aware(days=-2), outcome=outcome)
        resp = client.post(f"/job-applications/interviews/{interview['id']}/cancel", headers=headers)
        assert resp.status_code == 409

    def test_delete_removes_the_round(self, client, headers, application, frozen):
        interview = _interview(client, headers, application)
        assert client.delete(f"/job-applications/interviews/{interview['id']}", headers=headers).status_code == 204
        assert client.get(f"/job-applications/interviews/{interview['id']}", headers=headers).status_code == 404
        assert client.delete(f"/job-applications/interviews/{interview['id']}", headers=headers).status_code == 404


class TestIsolation:
    def test_another_students_interview_is_a_404_for_every_operation(
        self, client, headers, other_headers, application, frozen
    ):
        interview = _interview(client, headers, application, scheduled_at=frozen.aware(days=2))
        base = f"/job-applications/interviews/{interview['id']}"
        assert client.get(base, headers=other_headers).status_code == 404
        assert client.patch(base, json={"prep_notes": "x"}, headers=other_headers).status_code == 404
        assert client.post(f"{base}/cancel", headers=other_headers).status_code == 404
        assert client.delete(base, headers=other_headers).status_code == 404
        assert client.get(base, headers=headers).json()["outcome"] == "pending"

    def test_another_students_application_cannot_take_or_list_rounds(self, client, other_headers, application, frozen):
        assert _create(client, other_headers, application["id"], interview_type="hr").status_code == 404
        assert client.get(f"/job-applications/{application['id']}/interviews", headers=other_headers).status_code == 404

    def test_the_upcoming_agenda_is_per_profile(self, client, headers, other_headers, application, frozen):
        _interview(client, headers, application, scheduled_at=frozen.aware(days=1))
        body = client.get("/job-applications/interviews/upcoming", headers=other_headers).json()
        assert body["interviews"] == []

    def test_the_ai_mock_interview_feature_is_untouched(self, client, headers, application, frozen):
        _interview(client, headers, application, scheduled_at=frozen.aware(days=1))
        resp = client.get("/interviews", headers=headers)
        assert resp.status_code == 200
        assert resp.json() == []
