"""Shared setup for the TALVIORA AI M4 Phase 3 tests (reminders, interviews, analytics, Next
Actions).

Time is pinned, never slept through. `freeze(monkeypatch)` replaces both clocks M4 reads --
app.services.job_applications.clock.utcnow (Phase 3) and service._utcnow (the Phase 2
application and status-history writes) -- with one controllable instant, so an application's
created_at, its status events and every Phase 3 rule agree on what "now" is. Both are looked up
through their module at call time, which is what makes patching them effective.
"""

import datetime
from typing import Optional

from app.api.deps import get_db
from app.main import app
from app.services.job_applications import clock, service

UTC = datetime.timezone.utc

# A fixed Monday in the future relative to when these tests were written, so nothing depends on
# the real calendar. Naive UTC, like every M4 column.
BASE_NOW = datetime.datetime(2027, 1, 4, 12, 0, 0)


class FrozenClock:
    def __init__(self, now: datetime.datetime):
        self.now = now

    def __call__(self) -> datetime.datetime:
        return self.now

    def advance(self, **delta) -> datetime.datetime:
        self.now = self.now + datetime.timedelta(**delta)
        return self.now

    def at(self, **delta) -> datetime.datetime:
        """Naive UTC, offset from now."""
        return self.now + datetime.timedelta(**delta)

    def aware(self, **delta) -> str:
        """ISO-8601 with an explicit +00:00 offset, offset from now -- what a client sends."""
        return (self.now + datetime.timedelta(**delta)).replace(tzinfo=UTC).isoformat()


def freeze(monkeypatch, now: datetime.datetime = BASE_NOW) -> FrozenClock:
    frozen = FrozenClock(now)
    monkeypatch.setattr(clock, "utcnow", frozen)
    monkeypatch.setattr(service, "_utcnow", frozen)
    return frozen


def iso(value: datetime.datetime) -> str:
    """How a naive UTC datetime appears in a response body."""
    return value.isoformat()


def session():
    """A session on the test database, closed by the client fixture at teardown."""
    return next(app.dependency_overrides[get_db]())


def signup(client, email: str, password: str = "supersecret123") -> dict:
    client.post("/auth/signup", json={"email": email, "password": password})
    token = client.post("/auth/login", json={"email": email, "password": password}).json()["access_token"]
    return {"Authorization": f"Bearer {token}"}


def create_application(client, headers, **overrides) -> dict:
    payload = {"role_title": "Backend Engineer", "company_name": "Acme Corp"}
    payload.update(overrides)
    resp = client.post("/job-applications", json=payload, headers=headers)
    assert resp.status_code == 201, resp.text
    return resp.json()


def move(client, headers, application_id: int, to_status: str) -> dict:
    resp = client.post(f"/job-applications/{application_id}/status", json={"to_status": to_status}, headers=headers)
    assert resp.status_code == 200, resp.text
    return resp.json()


def create_reminder(client, headers, application_id: int, due_at: str, key: Optional[str] = None, **overrides):
    payload = {"title": "Email the recruiter", "kind": "follow_up", "due_at": due_at}
    payload.update(overrides)
    extra = {"Idempotency-Key": key} if key else {}
    return client.post(f"/job-applications/{application_id}/reminders", json=payload, headers={**headers, **extra})


def pending_events(client, headers, kind_prefix: str = "reminder_") -> list[dict]:
    """Undelivered feed events of one family, in insertion order. The endpoint orders by
    created_at, which is the real wall clock (not the frozen one) and can tie on a coarse
    Windows timer, so id order is the deterministic one to assert against."""
    resp = client.get("/notifications/pending", headers=headers)
    assert resp.status_code == 200, resp.text
    events = [event for event in resp.json() if event["kind"].startswith(kind_prefix)]
    return sorted(events, key=lambda event: event["id"])
