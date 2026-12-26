"""M4 Phase 3: deleting an account after using every Job Hunt OS feature.

app/services/account_service.py deletes the M4 tables explicitly (no ON DELETE CASCADE
shortcut). This drives each Phase 3 feature through the API first -- reminders in every state
with their feed events, interviews, a Next Action dismissal, status history -- so the delete
runs against the rows real use leaves behind, and then proves another student's rows survive.
"""

import datetime

import pytest

from app.models.application_interview import ApplicationInterview
from app.models.application_reminder import ApplicationReminder
from app.models.job_application import JobApplication, JobApplicationStatusEvent
from app.models.next_action_dismissal import NextActionDismissal
from app.models.notification_event import NotificationEvent
from app.models.operation_claim import OperationClaim
from tests.fixtures.job_hunt_os_helpers import BASE_NOW, create_application, create_reminder, freeze, session, signup


@pytest.fixture()
def frozen(monkeypatch):
    return freeze(monkeypatch)


def _use_everything(client, headers, frozen) -> int:
    """Leave a profile with M4 rows of every Phase 3 kind; return its profile id."""
    frozen.now = BASE_NOW - datetime.timedelta(days=9)
    stale = create_application(client, headers, company_name="Stale Co", status="applied")
    frozen.now = BASE_NOW
    app = create_application(client, headers, company_name="Busy Co", status="applied")
    done = create_reminder(client, headers, app["id"], frozen.aware(hours=1), key="and-del-create-1").json()
    client.post(f"/job-applications/reminders/{done['id']}/complete", headers=headers)
    cancelled = create_reminder(client, headers, app["id"], frozen.aware(hours=2)).json()
    client.post(f"/job-applications/reminders/{cancelled['id']}/cancel", headers=headers)
    snoozed = create_reminder(client, headers, app["id"], frozen.aware(hours=3)).json()
    client.post(f"/job-applications/reminders/{snoozed['id']}/snooze", json={"snooze_minutes": 30}, headers=headers)
    client.post(
        f"/job-applications/{app['id']}/interviews",
        json={"interview_type": "technical", "scheduled_at": frozen.aware(days=2)},
        headers={**headers, "Idempotency-Key": "and-del-interview-1"},
    )
    actions = client.get("/job-applications/next-actions", headers=headers).json()["actions"]
    follow_up = next(a for a in actions if a["action_type"] == "follow_up_application" and a["subject_id"] == stale["id"])
    resp = client.post(
        "/job-applications/next-actions/dismissals",
        json={k: follow_up[k] for k in ("action_type", "subject_type", "subject_id", "fingerprint")},
        headers=headers,
    )
    assert resp.status_code == 204
    return session().query(ApplicationReminder.profile_id).filter(ApplicationReminder.id == done["id"]).scalar()


def _counts(profile_id: int) -> dict:
    db = session()
    db.expire_all()
    application_ids = [row[0] for row in db.query(JobApplication.id).filter(JobApplication.profile_id == profile_id)]
    return {
        "applications": len(application_ids),
        "status_events": db.query(JobApplicationStatusEvent)
        .filter(JobApplicationStatusEvent.job_application_id.in_(application_ids or [-1]))
        .count(),
        "reminders": db.query(ApplicationReminder).filter(ApplicationReminder.profile_id == profile_id).count(),
        "interviews": db.query(ApplicationInterview).filter(ApplicationInterview.profile_id == profile_id).count(),
        "dismissals": db.query(NextActionDismissal).filter(NextActionDismissal.profile_id == profile_id).count(),
        "events": db.query(NotificationEvent).filter(NotificationEvent.profile_id == profile_id).count(),
        "idempotency_claims": db.query(OperationClaim).filter(OperationClaim.profile_id == profile_id).count(),
    }


def test_deleting_an_account_removes_every_phase_three_row_and_only_its_own(client, frozen):
    alice = signup(client, "m4-delete-alice@example.com")
    bob = signup(client, "m4-delete-bob@example.com")
    alice_profile = _use_everything(client, alice, frozen)
    bob_profile = _use_everything(client, bob, frozen)

    before = _counts(alice_profile)
    # The keyed reminder and interview creates left idempotency claims behind (un-keyed calls
    # may add server-minted ones too, so only their presence is asserted).
    assert before.pop("idempotency_claims") >= 2
    assert before == {
        "applications": 2,
        "status_events": 2,
        "reminders": 3,
        "interviews": 1,
        "dismissals": 1,
        "events": 5,  # created x3, completed, cancelled -- snooze writes none
    }
    bob_before = _counts(bob_profile)

    resp = client.request("DELETE", "/users/me", json={"password": "supersecret123"}, headers=alice)
    assert resp.status_code == 204

    assert _counts(alice_profile) == {key: 0 for key in [*before, "idempotency_claims"]}
    assert _counts(bob_profile) == bob_before
    # Bob's Job Hunt OS still works end to end.
    assert len(client.get("/job-applications/reminders/active", headers=bob).json()["reminders"]) == 1
    assert len(client.get("/job-applications/interviews/upcoming", headers=bob).json()["interviews"]) == 1
