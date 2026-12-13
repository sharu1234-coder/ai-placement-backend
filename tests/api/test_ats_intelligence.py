import re

import pytest

from app.ai.provider import AIGenerationError, AIProvider, get_ai_provider
from app.ai.schemas.ats_intelligence_insight import GeneratedAtsInsight, GeneratedAtsIntelligenceInsights
from app.ai.schemas.jd import AIParsedJD, JDRequirementItem
from app.ai.schemas.resume import ParsedResume, ResumeExperience, ResumeProject
from app.api.deps import get_db
from app.core.config import settings
from app.main import app
from app.models.resume_analysis import ResumeAnalysis
from tests.fixtures.pdf_helpers import make_pdf_with_text

SAMPLE_PARSED_JD = AIParsedJD(
    role_title="Backend Engineer Intern",
    required_skills=[
        JDRequirementItem(value="Python", is_explicit=True),
        JDRequirementItem(value="Kubernetes", is_explicit=True),
    ],
    preferred_skills=[JDRequirementItem(value="AWS", is_explicit=True)],
    responsibilities=["Build APIs"],
    tools_technologies=["Docker"],
    experience_expectation="0-1 years",
    education_eligibility="Bachelor's degree",
    other_signals=[],
    parsing_confidence=0.9,
)

SAMPLE_PARSED_RESUME = ParsedResume(
    skills=["Python", "Docker"],
    education=[],
    experience=[ResumeExperience(company="Acme Corp", title="Intern", description="Built REST APIs")],
    projects=[ResumeProject(
        title="Cluster Orchestrator",
        description="Deployed microservices on Kubernetes clusters for a capstone project.",
        tech_stack="Python, Kubernetes",
    )],
    certifications=[],
    ats_score=70.0,
    weak_sections=[],
    extraction_confidence=0.9,
)


class FakeAIProvider(AIProvider):
    def __init__(self, jd=None, resume=None, insights=None):
        self._jd = jd
        self._resume = resume
        # Empty by default: most tests here are about matching/scoring, not Phase 5 wording,
        # and an empty list is exactly what a real provider with nothing safe to ground would
        # also return -- every ai_insight stays None, same as the no-AI-provider case.
        self._insights = insights if insights is not None else GeneratedAtsIntelligenceInsights(insights=[])

    def generate_structured(self, prompt, schema):
        if schema is AIParsedJD:
            return self._jd
        if schema is ParsedResume:
            return self._resume
        if schema is GeneratedAtsIntelligenceInsights:
            return self._insights
        raise AssertionError(f"Unexpected schema requested in test: {schema}")

    def generate_text(self, prompt):
        return "fake text"


@pytest.fixture()
def auth_headers(client):
    client.post("/auth/signup", json={"email": "ats-intel@example.com", "password": "supersecret123"})
    token = client.post(
        "/auth/login", json={"email": "ats-intel@example.com", "password": "supersecret123"}
    ).json()["access_token"]
    return {"Authorization": f"Bearer {token}"}


@pytest.fixture(autouse=True)
def isolated_upload_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "upload_dir", str(tmp_path))


@pytest.fixture()
def use_fake_ai():
    def _use(provider: AIProvider):
        app.dependency_overrides[get_ai_provider] = lambda: provider
        return provider

    yield _use
    app.dependency_overrides.pop(get_ai_provider, None)


def _setup_jd_and_resume(client, headers, use_fake_ai, jd=SAMPLE_PARSED_JD, resume=SAMPLE_PARSED_RESUME):
    use_fake_ai(FakeAIProvider(jd=jd, resume=resume))
    resume_resp = client.post(
        "/resumes",
        files={"file": ("resume.pdf", make_pdf_with_text("some resume text"), "application/pdf")},
        headers=headers,
    )
    jd_resp = client.post("/jobs", json={"raw_text": "We need a backend engineer."}, headers=headers)
    return jd_resp.json()["id"], resume_resp.json()["id"]


def test_create_analysis_success(client, auth_headers, use_fake_ai):
    jd_id, resume_id = _setup_jd_and_resume(client, auth_headers, use_fake_ai)

    resp = client.post(f"/jobs/{jd_id}/ats-intelligence", json={"resume_id": resume_id}, headers=auth_headers)
    assert resp.status_code == 201
    body = resp.json()

    assert body["resume_id"] == resume_id
    assert body["jd_id"] == jd_id
    assert body["scoring_version"] == "m3.v1"

    states = {m["value"]: m["match_state"] for m in body["requirement_matches"] if m["category"] == "skill"}
    assert states["Python"] == "MATCHED"
    assert states["AWS"] == "NOT_FOUND"
    # Kubernetes is in the project description but not the Skills list.
    assert states["Kubernetes"] == "NEEDS_REVIEW"

    assert body["scores"]["job_match_score"] is not None
    assert body["scores"]["resume_quality_score"] is not None
    assert "Python" in body["scores"]["job_match_matching_skills"]
    assert "AWS" in body["scores"]["job_match_missing_skills"]

    recommendation_titles = {r["title"] for r in body["recommendations"]}
    assert any("AWS" in t for t in recommendation_titles)
    for rec in body["recommendations"]:
        assert rec["requires_confirmation"] is True


def test_create_analysis_jd_not_found(client, auth_headers, use_fake_ai):
    _, resume_id = _setup_jd_and_resume(client, auth_headers, use_fake_ai)
    resp = client.post("/jobs/999999/ats-intelligence", json={"resume_id": resume_id}, headers=auth_headers)
    assert resp.status_code == 404


def test_create_analysis_resume_not_found(client, auth_headers, use_fake_ai):
    jd_id, _ = _setup_jd_and_resume(client, auth_headers, use_fake_ai)
    resp = client.post(f"/jobs/{jd_id}/ats-intelligence", json={"resume_id": 999999}, headers=auth_headers)
    assert resp.status_code == 404


def test_create_analysis_isolated_per_user(client, auth_headers, use_fake_ai):
    jd_id, resume_id = _setup_jd_and_resume(client, auth_headers, use_fake_ai)

    client.post("/auth/signup", json={"email": "other-ats-intel@example.com", "password": "supersecret123"})
    other_token = client.post(
        "/auth/login", json={"email": "other-ats-intel@example.com", "password": "supersecret123"}
    ).json()["access_token"]
    other_headers = {"Authorization": f"Bearer {other_token}"}

    resp = client.post(f"/jobs/{jd_id}/ats-intelligence", json={"resume_id": resume_id}, headers=other_headers)
    assert resp.status_code == 404


def test_create_analysis_requires_completed_resume_analysis(client, auth_headers, use_fake_ai):
    jd_id, resume_id = _setup_jd_and_resume(client, auth_headers, use_fake_ai)

    db = next(app.dependency_overrides[get_db]())
    db.query(ResumeAnalysis).filter(ResumeAnalysis.resume_id == resume_id).delete()
    db.commit()

    resp = client.post(f"/jobs/{jd_id}/ats-intelligence", json={"resume_id": resume_id}, headers=auth_headers)
    assert resp.status_code == 422


def test_create_analysis_not_collapsed_like_match_is(client, auth_headers, use_fake_ai):
    """Unlike POST /{jd_id}/match, two plain (no shared Idempotency-Key) requests must each
    produce their own analysis row -- Feature H depends on this."""
    jd_id, resume_id = _setup_jd_and_resume(client, auth_headers, use_fake_ai)

    first = client.post(f"/jobs/{jd_id}/ats-intelligence", json={"resume_id": resume_id}, headers=auth_headers)
    second = client.post(f"/jobs/{jd_id}/ats-intelligence", json={"resume_id": resume_id}, headers=auth_headers)
    assert first.json()["id"] != second.json()["id"]

    history = client.get(f"/jobs/{jd_id}/ats-intelligence", headers=auth_headers)
    assert len(history.json()) == 2


def test_create_analysis_idempotency_key_replay_returns_same_row(client, auth_headers, use_fake_ai):
    jd_id, resume_id = _setup_jd_and_resume(client, auth_headers, use_fake_ai)
    headers = {**auth_headers, "Idempotency-Key": "retry-key-001"}

    first = client.post(f"/jobs/{jd_id}/ats-intelligence", json={"resume_id": resume_id}, headers=headers)
    second = client.post(f"/jobs/{jd_id}/ats-intelligence", json={"resume_id": resume_id}, headers=headers)
    assert first.json()["id"] == second.json()["id"]

    history = client.get(f"/jobs/{jd_id}/ats-intelligence", headers=auth_headers)
    assert len(history.json()) == 1


def test_get_analysis_success_and_wrong_jd_mismatch(client, auth_headers, use_fake_ai):
    jd_id, resume_id = _setup_jd_and_resume(client, auth_headers, use_fake_ai)
    analysis_id = client.post(
        f"/jobs/{jd_id}/ats-intelligence", json={"resume_id": resume_id}, headers=auth_headers
    ).json()["id"]

    ok = client.get(f"/jobs/{jd_id}/ats-intelligence/{analysis_id}", headers=auth_headers)
    assert ok.status_code == 200

    other_jd_id, _ = _setup_jd_and_resume(
        client, auth_headers, use_fake_ai,
        jd=SAMPLE_PARSED_JD.model_copy(update={"role_title": "Other Role"}),
    )
    mismatch = client.get(f"/jobs/{other_jd_id}/ats-intelligence/{analysis_id}", headers=auth_headers)
    assert mismatch.status_code == 404


def test_list_analyses_not_found_for_unowned_jd(client, auth_headers, use_fake_ai):
    resp = client.get("/jobs/999999/ats-intelligence", headers=auth_headers)
    assert resp.status_code == 404


def test_compare_route_registered_ahead_of_analysis_id_route(client, auth_headers, use_fake_ai):
    """Regression guard: /compare must never be swallowed by /{analysis_id} and rejected as a
    non-numeric id."""
    jd_id, resume_id = _setup_jd_and_resume(client, auth_headers, use_fake_ai)
    first_id = client.post(
        f"/jobs/{jd_id}/ats-intelligence", json={"resume_id": resume_id}, headers=auth_headers
    ).json()["id"]

    resp = client.get(
        f"/jobs/{jd_id}/ats-intelligence/compare?from={first_id}&to={first_id}", headers=auth_headers
    )
    assert resp.status_code == 200


def test_compare_detects_newly_matched_and_resolved_gap(client, auth_headers, use_fake_ai):
    jd_id, resume_id = _setup_jd_and_resume(client, auth_headers, use_fake_ai)
    original_id = client.post(
        f"/jobs/{jd_id}/ats-intelligence", json={"resume_id": resume_id}, headers=auth_headers
    ).json()["id"]

    # Candidate updates their resume: AWS is added directly to the Skills section.
    updated_resume = SAMPLE_PARSED_RESUME.model_copy(update={"skills": ["Python", "Docker", "AWS"]})
    use_fake_ai(FakeAIProvider(jd=SAMPLE_PARSED_JD, resume=updated_resume))
    new_resume_resp = client.post(
        "/resumes",
        files={"file": ("resume_v2.pdf", make_pdf_with_text("updated resume text"), "application/pdf")},
        headers=auth_headers,
    )
    new_resume_id = new_resume_resp.json()["id"]

    updated_id = client.post(
        f"/jobs/{jd_id}/ats-intelligence", json={"resume_id": new_resume_id}, headers=auth_headers
    ).json()["id"]

    resp = client.get(
        f"/jobs/{jd_id}/ats-intelligence/compare?from={original_id}&to={updated_id}", headers=auth_headers
    )
    assert resp.status_code == 200
    body = resp.json()
    assert "AWS" in body["newly_matched"]
    assert body["original"]["id"] == original_id
    assert body["updated"]["id"] == updated_id


def test_compare_not_found_for_analysis_outside_this_jd(client, auth_headers, use_fake_ai):
    jd_id, resume_id = _setup_jd_and_resume(client, auth_headers, use_fake_ai)
    analysis_id = client.post(
        f"/jobs/{jd_id}/ats-intelligence", json={"resume_id": resume_id}, headers=auth_headers
    ).json()["id"]

    other_jd_id, _ = _setup_jd_and_resume(
        client, auth_headers, use_fake_ai,
        jd=SAMPLE_PARSED_JD.model_copy(update={"role_title": "Other Role"}),
    )
    resp = client.get(
        f"/jobs/{other_jd_id}/ats-intelligence/compare?from={analysis_id}&to={analysis_id}", headers=auth_headers
    )
    assert resp.status_code == 404


class RecommendationInsightAIProvider(AIProvider):
    """Phase 5 end-to-end fixture: returns one insight for every recommendation id it finds
    quoted in the prompt (e.g. "id req-7:") rather than a hardcoded id, since the test cannot
    predict which requirement_id the database assigns ahead of the real POST call."""

    def __init__(self, jd, resume, insight_text):
        self._jd = jd
        self._resume = resume
        self._insight_text = insight_text

    def generate_structured(self, prompt, schema):
        if schema is AIParsedJD:
            return self._jd
        if schema is ParsedResume:
            return self._resume
        if schema is GeneratedAtsIntelligenceInsights:
            ids = re.findall(r"id (req-\d+):", prompt)
            return GeneratedAtsIntelligenceInsights(
                insights=[GeneratedAtsInsight(id=i, insight=self._insight_text) for i in ids]
            )
        raise AssertionError(f"Unexpected schema requested in test: {schema}")

    def generate_text(self, prompt):
        return "fake text"


class FailingInsightAIProvider(AIProvider):
    """JD/resume parsing succeeds normally, but the Phase 5 insight call always fails --
    proving create_job_resume_analysis degrades silently rather than failing the analysis."""

    def __init__(self, jd, resume):
        self._jd = jd
        self._resume = resume

    def generate_structured(self, prompt, schema):
        if schema is AIParsedJD:
            return self._jd
        if schema is ParsedResume:
            return self._resume
        if schema is GeneratedAtsIntelligenceInsights:
            raise AIGenerationError("simulated provider outage")
        raise AssertionError(f"Unexpected schema requested in test: {schema}")

    def generate_text(self, prompt):
        return "fake text"


def _setup_jd_and_resume_with_provider(client, headers, use_fake_ai, provider):
    use_fake_ai(provider)
    resume_resp = client.post(
        "/resumes",
        files={"file": ("resume.pdf", make_pdf_with_text("some resume text"), "application/pdf")},
        headers=headers,
    )
    jd_resp = client.post("/jobs", json={"raw_text": "We need a backend engineer."}, headers=headers)
    return jd_resp.json()["id"], resume_resp.json()["id"]


def test_create_analysis_attaches_a_grounded_ai_insight_to_a_recommendation(client, auth_headers, use_fake_ai):
    insight_text = "Your Cluster Orchestrator project already uses Python, a good base to build from."
    provider = RecommendationInsightAIProvider(SAMPLE_PARSED_JD, SAMPLE_PARSED_RESUME, insight_text)
    jd_id, resume_id = _setup_jd_and_resume_with_provider(client, auth_headers, use_fake_ai, provider)

    resp = client.post(f"/jobs/{jd_id}/ats-intelligence", json={"resume_id": resume_id}, headers=auth_headers)
    assert resp.status_code == 201
    body = resp.json()

    insights = [r["ai_insight"] for r in body["recommendations"] if r["ai_insight"]]
    assert insight_text in insights


def test_create_analysis_drops_an_insight_that_claims_a_missing_skill_is_already_present(
    client, auth_headers, use_fake_ai
):
    """The AWS recommendation is NOT_FOUND -- an insight asserting the candidate already has
    it must never reach the student, even though it is otherwise grounded (it names the real
    Cluster Orchestrator project)."""
    insight_text = "You already have strong AWS experience through your Cluster Orchestrator project."
    provider = RecommendationInsightAIProvider(SAMPLE_PARSED_JD, SAMPLE_PARSED_RESUME, insight_text)
    jd_id, resume_id = _setup_jd_and_resume_with_provider(client, auth_headers, use_fake_ai, provider)

    resp = client.post(f"/jobs/{jd_id}/ats-intelligence", json={"resume_id": resume_id}, headers=auth_headers)
    assert resp.status_code == 201
    body = resp.json()

    assert body["recommendations"]
    assert all(r["ai_insight"] is None for r in body["recommendations"])


def test_create_analysis_succeeds_with_no_insights_when_the_ai_provider_fails(client, auth_headers, use_fake_ai):
    provider = FailingInsightAIProvider(SAMPLE_PARSED_JD, SAMPLE_PARSED_RESUME)
    jd_id, resume_id = _setup_jd_and_resume_with_provider(client, auth_headers, use_fake_ai, provider)

    resp = client.post(f"/jobs/{jd_id}/ats-intelligence", json={"resume_id": resume_id}, headers=auth_headers)
    assert resp.status_code == 201
    body = resp.json()

    assert body["recommendations"]
    assert all(r["ai_insight"] is None for r in body["recommendations"])
