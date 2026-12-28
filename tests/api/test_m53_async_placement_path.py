"""M5.3 -- POST /placement-path/generate as a handoff, and the status endpoint behind it.

What this file can and cannot assert, stated up front so nobody reads more into it than is here.
Starlette's TestClient runs background tasks before it returns from the request, so by the time
a response is in hand the deferred generation has already run. No test here observes the request
*returning early* in wall-clock terms -- that is a property of the ASGI server, not of this code,
and pretending to measure it with a stopwatch against an inline task would be theatre.

What is assertable, and is: the response is composed without the path, so nothing in it can be
derived from a generation that has not happened; validation that the student needs an answer to
stays on the request; a generation that started and never reported back reads as `unconfirmed`
and never as `failed`; and one student's status is never another's.

The concurrency half -- one generation per profile under a ten-way race, the claim reused rather
than accumulated, the one-active-path index -- lives in test_placement_path_concurrency.py, which
uses real threads and a real file database. This file deliberately does not duplicate it.
"""

import datetime

import pytest

from app.ai.provider import AIProvider, get_ai_provider
from app.ai.schemas.placement_path import (
    GeneratedPlacementPathExplanations,
    GeneratedTopicExplanation,
)
from app.api.deps import get_db
from app.main import app
from app.models.operation_claim import OperationClaim
from app.models.profile import StudentProfile
from app.models.resume import Resume
from app.models.resume_analysis import ResumeAnalysis
from app.models.user import User
from app.services import async_operations, idempotency, placement_path_service

PASSWORD = "supersecret123"


class CountingProvider(AIProvider):
    """Counts explanation generations, so a test can prove the model ran once -- or not at all."""

    def __init__(self):
        self.calls = 0

    def generate_structured(self, prompt, schema):
        if schema is GeneratedPlacementPathExplanations:
            self.calls += 1
            return GeneratedPlacementPathExplanations(
                explanations=[
                    GeneratedTopicExplanation(topic_key="sql_basics", why_it_matters="Core SQL skill.")
                ]
            )
        raise AssertionError(f"Unexpected schema requested: {schema}")

    def generate_text(self, prompt):
        return "fake text"


@pytest.fixture()
def provider():
    counting = CountingProvider()
    app.dependency_overrides[get_ai_provider] = lambda: counting
    yield counting
    app.dependency_overrides.pop(get_ai_provider, None)


def _db():
    return next(app.dependency_overrides[get_db]())


def _signup(client, email):
    client.post("/auth/signup", json={"email": email, "password": PASSWORD})
    token = client.post("/auth/login", json={"email": email, "password": PASSWORD}).json()["access_token"]
    return {"Authorization": f"Bearer {token}"}


def _profile_id(email):
    db = _db()
    try:
        user = db.query(User).filter(User.email == email).first()
        profile = db.query(StudentProfile).filter(StudentProfile.user_id == user.id).first()
        if profile is None:
            profile = StudentProfile(user_id=user.id)
            db.add(profile)
            db.commit()
            db.refresh(profile)
        return profile.id
    finally:
        db.close()


def _seed_resume(email, skills=("SQL", "Python", "Data Structures")):
    """A completed resume with placement-relevant skills, so generation is possible at all."""
    profile_id = _profile_id(email)
    db = _db()
    try:
        resume = Resume(profile_id=profile_id, file_path="x.pdf", raw_text="text", parse_status="completed")
        db.add(resume)
        db.commit()
        db.refresh(resume)
        db.add(
            ResumeAnalysis(
                resume_id=resume.id,
                extracted_skills=list(skills),
                extracted_education=[],
                extracted_experience=[],
                extracted_projects=[],
                extracted_certifications=[],
                ats_score=70.0,
                weak_sections=[],
                extraction_confidence=0.9,
            )
        )
        db.commit()
    finally:
        db.close()
    return profile_id


def _status(client, headers):
    resp = client.get("/placement-path/status", headers=headers)
    assert resp.status_code == 200, resp.text
    return resp.json()


# ============================================================================================
# The handoff
# ============================================================================================


class TestTheResponseIsComposedBeforeTheGeneration:
    def test_the_accepted_response_names_no_path(self, client, provider):
        headers = _signup(client, "accept@example.com")
        _seed_resume("accept@example.com")

        resp = client.post("/placement-path/generate", headers=headers)

        assert resp.status_code == 202
        assert resp.json()["state"] == async_operations.STATE_PROCESSING
        # Nothing in the body can be derived from the generation, because the body is composed
        # before it. A path_id here would have to be invented.
        assert resp.json()["path_id"] is None

    def test_the_handoff_carries_no_progress_percentage(self, client, provider):
        """The work is one batched model call. A number climbing on a timer would be the kind of
        fabrication with a progress bar around it that this milestone refuses to ship."""
        headers = _signup(client, "nopercent@example.com")
        _seed_resume("nopercent@example.com")

        body = client.post("/placement-path/generate", headers=headers).json()

        assert set(body) == {"state", "detail", "path_id"}
        assert not any(key in body for key in ("progress", "percent", "percentage", "eta"))

    def test_the_detail_is_a_sentence_a_student_can_read(self, client, provider):
        headers = _signup(client, "detail@example.com")
        _seed_resume("detail@example.com")

        body = client.post("/placement-path/generate", headers=headers).json()

        assert body["detail"].strip()
        assert body["detail"] != body["state"], "the detail is prose, not the state repeated"

    def test_the_generation_still_produces_the_path(self, client, provider):
        """The handoff is not an excuse. By the time the test client returns, the deferred work
        has run, and what it produced must be the real thing."""
        headers = _signup(client, "produced@example.com")
        _seed_resume("produced@example.com")

        client.post("/placement-path/generate", headers=headers)

        current = client.get("/placement-path/current", headers=headers).json()
        assert current is not None
        assert current["status"] == "active"
        assert current["total_topics"] > 0
        assert provider.calls == 1


# ============================================================================================
# What stayed on the request
# ============================================================================================


class TestValidationStaysSynchronous:
    def test_no_resume_is_still_refused_on_the_request(self, client, provider):
        headers = _signup(client, "noresume@example.com")

        resp = client.post("/placement-path/generate", headers=headers)

        assert resp.status_code == 422
        assert provider.calls == 0

    def test_a_resume_with_nothing_relevant_is_still_refused_on_the_request(self, client, provider):
        headers = _signup(client, "irrelevant@example.com")
        _seed_resume("irrelevant@example.com", skills=("Cooking", "Photography"))

        resp = client.post("/placement-path/generate", headers=headers)

        assert resp.status_code == 422
        assert provider.calls == 0

    def test_a_refusal_leaves_no_claim_and_no_pending_state(self, client, provider):
        """The route validates before claiming, so a student who uploads a resume a second later
        is not answered 409 for a request that never ran, and their status does not read
        `processing` for an attempt that never started."""
        headers = _signup(client, "noclaim@example.com")
        profile_id = _profile_id("noclaim@example.com")

        client.post("/placement-path/generate", headers=headers)

        db = _db()
        try:
            claims = (
                db.query(OperationClaim)
                .filter(OperationClaim.profile_id == profile_id)
                .all()
            )
            assert claims == []
        finally:
            db.close()
        assert _status(client, headers)["state"] == async_operations.STATE_NONE


# ============================================================================================
# Reading the outcome
# ============================================================================================


class TestStatusRetrieval:
    def test_before_anything_the_status_is_none_not_processing(self, client, provider):
        headers = _signup(client, "nothing@example.com")

        body = _status(client, headers)

        assert body["state"] == async_operations.STATE_NONE
        assert body["path_id"] is None

    def test_after_the_generation_the_status_names_the_path(self, client, provider):
        headers = _signup(client, "named@example.com")
        _seed_resume("named@example.com")

        client.post("/placement-path/generate", headers=headers)

        body = _status(client, headers)
        assert body["state"] == async_operations.STATE_COMPLETED
        assert body["path_id"] == client.get("/placement-path/current", headers=headers).json()["id"]

    def test_the_status_endpoint_needs_no_idempotency_key(self, client, provider):
        """A client that was restarted mid-generation knows which operation it started but may
        no longer hold the key it used. Requiring the key here would make restart recovery
        impossible for exactly the client that needs it."""
        headers = _signup(client, "restarted@example.com")
        _seed_resume("restarted@example.com")
        client.post("/placement-path/generate", headers={**headers, "Idempotency-Key": "a" * 20})

        body = _status(client, headers)

        assert body["state"] == async_operations.STATE_COMPLETED


class TestOwnership:
    def test_one_students_status_is_never_another_students(self, client, provider):
        owner = _signup(client, "owner@example.com")
        _seed_resume("owner@example.com")
        client.post("/placement-path/generate", headers=owner)
        owner_path = client.get("/placement-path/current", headers=owner).json()["id"]

        intruder = _signup(client, "intruder@example.com")

        intruder_status = _status(client, intruder)
        assert intruder_status["state"] == async_operations.STATE_NONE
        assert intruder_status["path_id"] is None
        assert intruder_status["path_id"] != owner_path

    def test_the_status_endpoint_requires_a_token(self, client):
        assert client.get("/placement-path/status").status_code == 401


# ============================================================================================
# A generation that did not finish
# ============================================================================================


class TestAGenerationThatDidNotFinish:
    """The case a durable queue would answer by resuming, and this design answers by saying so.

    FastAPI's BackgroundTasks runs in the web server's own process. If that process is killed
    mid-generation the task dies with it and nothing resumes it -- which is a real limitation,
    recorded in async_operations' module docstring rather than papered over. What must not
    happen is the student being told it failed (it may not have) or being left watching
    `processing` forever.
    """

    def _stale_claim(self, profile_id, *, age_minutes):
        db = _db()
        try:
            created = datetime.datetime.utcnow() - datetime.timedelta(minutes=age_minutes)
            db.add(
                OperationClaim(
                    profile_id=profile_id,
                    operation=placement_path_service.PLACEMENT_PATH_OPERATION,
                    idempotency_key="k" * 24,
                    # The fingerprint the route itself would write, not a placeholder: a wrong
                    # one here would make `claim` raise a conflict and the test would be
                    # measuring the fixture rather than the code.
                    request_fingerprint=idempotency.fingerprint(
                        placement_path_service.PLACEMENT_PATH_OPERATION, {}
                    ),
                    status="claimed",
                    created_at=created,
                    updated_at=created,
                )
            )
            db.commit()
        finally:
            db.close()

    def test_a_generation_past_the_timeout_reads_as_unconfirmed(self, client, provider):
        headers = _signup(client, "unconfirmed@example.com")
        profile_id = _profile_id("unconfirmed@example.com")
        self._stale_claim(profile_id, age_minutes=idempotency.CLAIM_TIMEOUT.total_seconds() / 60 + 5)

        body = _status(client, headers)

        assert body["state"] == async_operations.STATE_UNCONFIRMED

    def test_an_unconfirmed_generation_is_never_reported_as_a_failure(self, client, provider):
        """The distinction the whole state exists for. "It broke" and "we stopped being able to
        watch it" are different sentences, and only one of them is true here."""
        headers = _signup(client, "notfailed@example.com")
        profile_id = _profile_id("notfailed@example.com")
        self._stale_claim(profile_id, age_minutes=idempotency.CLAIM_TIMEOUT.total_seconds() / 60 + 5)

        body = _status(client, headers)

        assert body["state"] != async_operations.STATE_FAILED
        assert "fail" not in body["detail"].lower()

    def test_an_unconfirmed_generation_names_no_path(self, client, provider):
        """The single most misleading field this endpoint could carry. A claim that never
        settled has no result_id, and must not be handed one it cannot vouch for."""
        headers = _signup(client, "nopath@example.com")
        profile_id = _profile_id("nopath@example.com")
        self._stale_claim(profile_id, age_minutes=idempotency.CLAIM_TIMEOUT.total_seconds() / 60 + 5)

        assert _status(client, headers)["path_id"] is None

    def test_a_generation_inside_the_timeout_still_reads_as_processing(self, client, provider):
        """The other half: a generation that is merely slow must not be written off early.
        CLAIM_TIMEOUT is what separates the two, and it is the same constant the idempotency
        layer already uses to decide a worker died."""
        headers = _signup(client, "slow@example.com")
        profile_id = _profile_id("slow@example.com")
        self._stale_claim(profile_id, age_minutes=1)

        assert _status(client, headers)["state"] == async_operations.STATE_PROCESSING

    def test_an_unconfirmed_generation_can_be_retried(self, client, provider):
        """`unconfirmed` is not a dead end. The next attempt reclaims the stale row rather than
        being refused, which is what stops a killed process from locking a student out for
        fifteen minutes."""
        headers = _signup(client, "retry@example.com")
        profile_id = _seed_resume("retry@example.com")
        self._stale_claim(profile_id, age_minutes=idempotency.CLAIM_TIMEOUT.total_seconds() / 60 + 5)

        resp = client.post("/placement-path/generate", headers=headers)

        assert resp.status_code == 202, resp.text
        assert _status(client, headers)["state"] == async_operations.STATE_COMPLETED
        assert provider.calls == 1
