"""M5.3 -- the resume upload, once the 98-183s parse stopped happening inside the request.

What these tests pin down:

  * The response is composed *before* the parse. That is the whole point, and it is observable:
    the 202 carries no analysis, while a read a moment later carries one. If the response ever
    started arriving with the analysis already in it, the parse would be back on the request
    path and nobody would notice from a green suite.
  * A retransmitted upload does not buy a second three-minute parse.
  * A parse that died leaves a state the client can act on, not a spinner. This is the one that
    matters most in the field: a student whose phone slept mid-upload must be told something
    true.
  * The resume outlives a failed parse (rule R1.4), because the file was accepted and storing it
    is a separate promise from reading it.
  * One student cannot read another's parse status.

A note on what cannot be asserted here. Starlette's TestClient runs background tasks before it
hands the response back, so no test in this file can observe the request *returning early* in
wall-clock terms -- by the time `resp` exists, the deferred parse has already run. What is
asserted instead is the thing that actually proves the split: the response body was decided
without the parse's result. A test that claimed to measure non-blocking here would be measuring
nothing.
"""

import datetime

import pytest

from app.ai.provider import AIGenerationError, AIProvider, get_ai_provider
from app.ai.schemas.resume import ParsedResume, ResumeEducation, ResumeExperience
from app.api.deps import get_db
from app.core.config import settings
from app.main import app
from app.models.resume import Resume
from app.services import async_operations, idempotency, resume_service
from tests.fixtures.pdf_helpers import make_pdf_with_text

PARSED = ParsedResume(
    skills=["Python", "SQL"],
    education=[ResumeEducation(institution="IIT Bombay", degree="B.Tech")],
    experience=[ResumeExperience(company="Acme Corp", title="Intern")],
    projects=[],
    certifications=[],
    ats_score=72.0,
    weak_sections=[],
    extraction_confidence=0.85,
)


class CountingAIProvider(AIProvider):
    """Records how many times the model was actually asked, which is what "did this upload buy
    a second parse" reduces to."""

    def __init__(self, should_fail: bool = False):
        self.calls = 0
        self._should_fail = should_fail

    def generate_structured(self, prompt, schema):
        self.calls += 1
        if self._should_fail:
            raise AIGenerationError("fake failure")
        return PARSED

    def generate_text(self, prompt):
        return "fake text"


@pytest.fixture(autouse=True)
def isolated_upload_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "upload_dir", str(tmp_path))


@pytest.fixture()
def ai():
    provider = CountingAIProvider()
    app.dependency_overrides[get_ai_provider] = lambda: provider
    yield provider
    app.dependency_overrides.pop(get_ai_provider, None)


@pytest.fixture()
def failing_ai():
    provider = CountingAIProvider(should_fail=True)
    app.dependency_overrides[get_ai_provider] = lambda: provider
    yield provider
    app.dependency_overrides.pop(get_ai_provider, None)


def _headers(client, email="async-resume@example.com"):
    client.post("/auth/signup", json={"email": email, "password": "supersecret123"})
    token = client.post(
        "/auth/login", json={"email": email, "password": "supersecret123"}
    ).json()["access_token"]
    return {"Authorization": f"Bearer {token}"}


def _upload(client, headers, *, key=None, text="Jane Doe - Python and SQL.", pdf=None):
    """One upload. `pdf` lets a caller send the *same bytes* twice.

    That distinction is the whole of the replay tests. `make_pdf_with_text` does not produce
    identical bytes for identical text, so generating a fresh PDF for the second call sends a
    genuinely different file -- which the idempotency layer correctly refuses as "same key,
    different request" (409), and which is a different behaviour already covered by
    test_idempotent_mutations.test_a_different_file_under_the_same_key_is_refused. A
    retransmission is the same bytes arriving twice, so a test of one has to send the same bytes.
    """
    extra = {"Idempotency-Key": key} if key else {}
    body = pdf if pdf is not None else make_pdf_with_text(text)
    return client.post(
        "/resumes",
        files={"file": ("resume.pdf", body, "application/pdf")},
        headers={**headers, **extra},
    )


def _session():
    return next(app.dependency_overrides[get_db]())


class TestTheResponseIsComposedBeforeTheParse:
    def test_the_upload_is_accepted_without_its_analysis(self, client, ai):
        headers = _headers(client)
        resp = _upload(client, headers)

        assert resp.status_code == 202
        body = resp.json()
        assert body["parse_status"] == "processing"
        # The proof. The parse has in fact already run by now (TestClient runs background tasks
        # inline), so an analysis exists -- and this response still does not carry it, because
        # it was built before the parse was scheduled.
        assert body["analysis"] is None
        assert body["id"] > 0

    def test_the_deferred_parse_really_ran(self, client, ai):
        headers = _headers(client)
        resume_id = _upload(client, headers).json()["id"]

        status = client.get(f"/resumes/{resume_id}/status", headers=headers).json()
        assert status["state"] == "completed"
        assert status["analysis"]["skills"] == ["Python", "SQL"]
        assert ai.calls == 1

    def test_the_status_carries_the_analysis_so_a_client_needs_no_second_round_trip(
        self, client, ai
    ):
        headers = _headers(client)
        resume_id = _upload(client, headers).json()["id"]

        status = client.get(f"/resumes/{resume_id}/status", headers=headers).json()
        assert status["analysis"]["ats_score"] == 72.0
        assert status["detail"].strip()


class TestDuplicateWorkIsPrevented:
    def test_a_replayed_upload_does_not_buy_a_second_parse(self, client, ai):
        """A retransmission -- a dead pooled connection, an activity recreated -- must cost
        nothing. Three minutes of model time is the most expensive thing this app can waste."""
        headers = _headers(client)
        pdf = make_pdf_with_text("Jane Doe - Python and SQL.")
        first = _upload(client, headers, key="dup-key-0001", pdf=pdf)
        replay = _upload(client, headers, key="dup-key-0001", pdf=pdf)

        assert first.status_code == 202
        assert replay.status_code == 202
        assert first.json()["id"] == replay.json()["id"]
        assert ai.calls == 1

    def test_the_replay_reports_the_live_parse_state_not_a_cached_one(self, client, ai):
        """The first response said "processing". By the time the replay arrives the parse has
        finished, and the replay re-reads the row rather than repeating what was said before."""
        headers = _headers(client)
        pdf = make_pdf_with_text("Jane Doe - Python and SQL.")
        _upload(client, headers, key="dup-key-0002", pdf=pdf)
        replay = _upload(client, headers, key="dup-key-0002", pdf=pdf)

        assert replay.json()["parse_status"] == "completed"

    def test_two_genuinely_different_uploads_are_both_parsed(self, client, ai):
        headers = _headers(client)
        _upload(client, headers, key="distinct-key-01", text="First resume, Python.")
        _upload(client, headers, key="distinct-key-02", text="Second resume, Kotlin.")
        assert ai.calls == 2


class TestAParseThatDidNotFinish:
    def test_a_failed_parse_says_failed(self, client, failing_ai):
        headers = _headers(client)
        resume_id = _upload(client, headers).json()["id"]

        status = client.get(f"/resumes/{resume_id}/status", headers=headers).json()
        assert status["state"] == "failed"
        assert status["analysis"] is None

    def test_the_resume_survives_a_failed_parse(self, client, failing_ai):
        """Rule R1.4. Accepting the file and reading it are separate promises; breaking the
        second must not silently break the first, or a student loses an upload to a model
        outage they had nothing to do with."""
        headers = _headers(client)
        resume_id = _upload(client, headers).json()["id"]

        latest = client.get("/resumes/me/latest", headers=headers).json()
        assert latest["id"] == resume_id

    def test_a_parse_still_inside_the_window_reads_as_processing(self, client, ai):
        headers = _headers(client)
        resume_id = _upload(client, headers).json()["id"]

        session = _session()
        resume = session.get(Resume, resume_id)
        resume.parse_status = "processing"
        resume.created_at = datetime.datetime.now(datetime.timezone.utc)
        session.commit()

        status = client.get(f"/resumes/{resume_id}/status", headers=headers).json()
        assert status["state"] == async_operations.STATE_PROCESSING

    def test_a_parse_that_outlived_the_timeout_reads_as_unconfirmed(self, client, ai):
        """The process running the parse was killed. The row still says "processing" and always
        will, because nothing is left to change it -- so the read is what has to be honest."""
        headers = _headers(client)
        resume_id = _upload(client, headers).json()["id"]

        session = _session()
        resume = session.get(Resume, resume_id)
        resume.parse_status = "processing"
        resume.created_at = (
            datetime.datetime.now(datetime.timezone.utc)
            - idempotency.CLAIM_TIMEOUT
            - datetime.timedelta(minutes=1)
        )
        session.commit()

        status = client.get(f"/resumes/{resume_id}/status", headers=headers).json()
        assert status["state"] == async_operations.STATE_UNCONFIRMED
        # Never reported as a failure: it may have parsed and died before recording it.
        assert status["state"] != async_operations.STATE_FAILED
        assert "can't confirm" in status["detail"]

    def test_a_resume_deleted_before_its_parse_ran_is_not_parsed(self, client, ai):
        """A window that did not exist while the parse ran inside the upload: the student can
        now delete between the 202 and the parse. Spending three minutes of model time on a
        resume that is already gone is work nobody will ever read."""
        session = _session()
        with pytest.raises(AIGenerationError):
            resume_service.parse_stored_resume(session, 999_999, ai)
        assert ai.calls == 0


class TestOwnership:
    def test_another_students_parse_status_is_404(self, client, ai):
        mine = _headers(client, "owner-async@example.com")
        resume_id = _upload(client, mine).json()["id"]

        theirs = _headers(client, "intruder-async@example.com")
        resp = client.get(f"/resumes/{resume_id}/status", headers=theirs)
        # 404 rather than 403, so the endpoint cannot be used to discover which ids exist.
        assert resp.status_code == 404

    def test_the_status_endpoint_requires_auth(self, client):
        assert client.get("/resumes/1/status").status_code in (401, 403)
