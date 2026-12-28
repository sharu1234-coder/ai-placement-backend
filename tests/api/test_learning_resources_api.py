"""M5.2 Batch 5 -- the learning-resource APIs.

The claims under test are authorization, account isolation and honest reporting. Every
endpoint requires a token; every endpoint that takes an id the client chose proves ownership
before answering; and nothing in a response says a link was checked unless a check was recorded.
"""

import datetime

import pytest

from app.api.deps import get_db
from app.main import app
from app.models.learning_resource import (
    VERIFICATION_CURATED,
    VERIFICATION_INACTIVE,
    VERIFICATION_LINK_CHECKED,
    VERIFICATION_SOURCE_MAINTAINER_CHECK,
    LearningResource,
)
from app.models.roadmap import Roadmap
from app.models.roadmap_task import RoadmapTask
from app.models.role_skill_weight_source import RoleSkillWeightSource
from app.models.skill_vocabulary import SkillAlias, SkillVocabulary


@pytest.fixture()
def db(client):
    """The session the app itself is using -- see conftest for why this is the safe handle."""
    return next(app.dependency_overrides[get_db]())


@pytest.fixture()
def auth_headers(client):
    client.post("/auth/signup", json={"email": "learner@example.com", "password": "supersecret123"})
    token = client.post(
        "/auth/login", json={"email": "learner@example.com", "password": "supersecret123"}
    ).json()["access_token"]
    return {"Authorization": f"Bearer {token}"}


@pytest.fixture()
def other_headers(client):
    client.post("/auth/signup", json={"email": "stranger@example.com", "password": "supersecret123"})
    token = client.post(
        "/auth/login", json={"email": "stranger@example.com", "password": "supersecret123"}
    ).json()["access_token"]
    return {"Authorization": f"Bearer {token}"}


def _resource(db, **overrides) -> LearningResource:
    defaults = dict(
        canonical_skill_id=None,
        skill_name="Python",
        skill_name_folded="python",
        title="The Python Tutorial",
        provider="Python",
        url="https://docs.python.org/3/tutorial/index.html",
        url_host="docs.python.org",
        resource_type="official_tutorial",
        difficulty="beginner",
        language="en",
        estimated_minutes=600,
        pricing="free",
        description="The language's own introductory tutorial.",
        verification_status=VERIFICATION_CURATED,
        verification_source="official_domain_allowlist",
        last_verified_at=None,
        provenance="seeded",
        is_active=True,
    )
    defaults.update(overrides)
    row = LearningResource(**defaults)
    db.add(row)
    db.commit()
    db.refresh(row)
    return row


def _task_for(client, db, headers, *, skill_tag="Python", task_type="learn") -> RoadmapTask:
    """A roadmap task owned by whoever `headers` authenticates, created directly.

    Built in the database rather than through /roadmap/generate so the test does not depend on
    an AI provider for a fixture.
    """
    profile_id = client.get("/users/me", headers=headers).json()["id"]
    roadmap = Roadmap(profile_id=profile_id, duration_days=30, status="active")
    db.add(roadmap)
    db.commit()
    db.refresh(roadmap)
    task = RoadmapTask(
        roadmap_id=roadmap.id,
        day_number=1,
        task_type=task_type,
        skill_tag=skill_tag,
        title="Learn Python basics",
        description="Work through the tutorial.",
        status="pending",
        due_date=datetime.date(2027, 1, 1),
    )
    db.add(task)
    db.commit()
    db.refresh(task)
    return task


# ------------------------------------------------------------------------ authentication


class TestAuthenticationIsRequired:
    @pytest.mark.parametrize(
        "method,path",
        [
            ("get", "/learning/resources?skill=Python"),
            ("get", "/learning/roles/1/resources"),
            ("get", "/learning/roles/1/plan"),
            ("get", "/learning/roadmap-tasks/1/resources"),
            ("get", "/learning/resources/1"),
            ("get", "/learning/activity"),
            ("put", "/learning/resources/1/progress"),
            ("post", "/learning/resources/1/open"),
        ],
    )
    def test_no_endpoint_answers_without_a_token(self, client, method, path):
        if method == "get":
            response = client.get(path)
        else:
            response = getattr(client, method)(path, json={})

        assert response.status_code in (401, 403), path


# --------------------------------------------------------------------------- skill lookup


class TestSkillResources:
    def test_it_returns_the_curated_resources_for_a_skill(self, client, db, auth_headers):
        resource = _resource(db)

        body = client.get("/learning/resources?skill=Python", headers=auth_headers).json()

        assert body["insufficient_data"] is False
        assert len(body["recommendations"]) == 1
        returned = body["recommendations"][0]["resource"]
        assert returned["id"] == resource.id
        assert returned["title"] == "The Python Tutorial"
        assert returned["provider"] == "Python"
        assert returned["estimated_minutes"] == 600

    def test_a_skill_with_nothing_curated_says_so_explicitly(self, client, auth_headers):
        """Carried as a field, so a client never has to infer the empty state from a list
        length -- the same discipline M5.1 applied with insufficient_data on role requirements."""
        body = client.get("/learning/resources?skill=Nothing Curated", headers=auth_headers).json()

        assert body["insufficient_data"] is True
        assert body["recommendations"] == []

    def test_an_unchecked_resource_is_never_reported_as_verified(self, client, db, auth_headers):
        """The response carries the status, not a boolean tick. 'verified' is not a value the
        schema can produce."""
        _resource(db)

        body = client.get("/learning/resources?skill=Python", headers=auth_headers).json()
        returned = body["recommendations"][0]["resource"]

        assert returned["verification_status"] == "curated"
        assert returned["last_verified_at"] is None
        assert "verified" not in returned

    def test_a_checked_resource_reports_when_it_was_checked(self, client, db, auth_headers):
        _resource(
            db,
            verification_status=VERIFICATION_LINK_CHECKED,
            verification_source=VERIFICATION_SOURCE_MAINTAINER_CHECK,
            last_verified_at=datetime.datetime(2026, 12, 20, 9, 30, tzinfo=datetime.timezone.utc),
        )

        returned = client.get("/learning/resources?skill=Python", headers=auth_headers).json()[
            "recommendations"
        ][0]["resource"]

        assert returned["verification_status"] == "link_checked"
        assert returned["last_verified_at"] is not None

    def test_official_documentation_is_flagged_as_a_provenance_claim(self, client, db, auth_headers):
        _resource(db)

        returned = client.get("/learning/resources?skill=Python", headers=auth_headers).json()[
            "recommendations"
        ][0]["resource"]

        assert returned["is_official_source"] is True

    def test_a_practice_platform_is_not_flagged_official(self, client, db, auth_headers):
        _resource(
            db, url="https://leetcode.com/studyplan/", url_host="leetcode.com",
            provider="LeetCode", resource_type="practice",
        )

        returned = client.get("/learning/resources?skill=Python", headers=auth_headers).json()[
            "recommendations"
        ][0]["resource"]

        assert returned["is_official_source"] is False

    def test_a_skill_only_request_reports_the_weakest_basis(self, client, db, auth_headers):
        _resource(db)

        recommendation = client.get("/learning/resources?skill=Python", headers=auth_headers).json()[
            "recommendations"
        ][0]

        assert recommendation["basis"] == "skill_only"
        assert recommendation["role_weight"] is None

    def test_reasons_are_returned_so_the_student_can_check_them(self, client, db, auth_headers):
        _resource(db)

        reasons = client.get("/learning/resources?skill=Python", headers=auth_headers).json()[
            "recommendations"
        ][0]["reasons"]

        assert any("has not been opened by TALVIORA AI" in reason for reason in reasons)

    def test_a_withdrawn_resource_is_not_listed(self, client, db, auth_headers):
        _resource(db, is_active=False)

        body = client.get("/learning/resources?skill=Python", headers=auth_headers).json()

        assert body["insufficient_data"] is True

    def test_the_difficulty_filter_is_applied(self, client, db, auth_headers):
        _resource(db, difficulty="beginner")
        _resource(db, difficulty="advanced", url="https://docs.python.org/3/deep.html", title="Deep")

        body = client.get(
            "/learning/resources?skill=Python&difficulty=advanced", headers=auth_headers
        ).json()

        assert [r["resource"]["title"] for r in body["recommendations"]] == ["Deep"]

    def test_a_custom_skill_name_is_served_like_any_other(self, client, db, auth_headers):
        """An AI-generated career path names skills the vocabulary has never seen."""
        _resource(db, skill_name="LangChain / LlamaIndex", skill_name_folded="langchain / llamaindex")

        body = client.get(
            "/learning/resources?skill=LangChain / LlamaIndex", headers=auth_headers
        ).json()

        assert body["insufficient_data"] is False
        assert body["canonical_name"] == "LangChain / LlamaIndex"

    def test_a_canonical_skill_whose_name_contains_a_slash_is_reachable(self, client, db, auth_headers):
        """HTML/CSS and CI/CD are real canonical skill names. They are the reason the skill
        arrives as a query parameter: a path segment cannot carry a slash, so these skills
        would have had no reachable endpoint at all."""
        _resource(
            db, skill_name="HTML/CSS", skill_name_folded="html/css", title="Learn web development",
            url="https://developer.mozilla.org/en-US/docs/Learn", url_host="developer.mozilla.org",
            provider="MDN", resource_type="course",
        )

        body = client.get("/learning/resources?skill=HTML/CSS", headers=auth_headers).json()

        assert body["skill_name"] == "HTML/CSS"
        assert [r["resource"]["title"] for r in body["recommendations"]] == ["Learn web development"]

    def test_an_alias_spelling_finds_the_canonical_skills_resources(self, client, db, auth_headers):
        canonical = SkillVocabulary(
            key="networking_api", canonical_name="Networking", assessment_type="technical",
            provenance="seeded", status="active",
        )
        db.add(canonical)
        db.commit()
        db.refresh(canonical)
        db.add(
            SkillAlias(
                canonical_skill_id=canonical.id, alias="Networks",
                alias_folded="networks", source="db_weight",
            )
        )
        db.commit()
        _resource(
            db, skill_name="Networking", skill_name_folded="networking",
            canonical_skill_id=canonical.id, title="Cloudflare Learning Center",
            url="https://www.cloudflare.com/learning/", url_host="www.cloudflare.com",
            provider="Cloudflare Learning Center", resource_type="documentation",
        )

        body = client.get("/learning/resources?skill=Networks", headers=auth_headers).json()

        assert [r["resource"]["title"] for r in body["recommendations"]] == ["Cloudflare Learning Center"]


# ----------------------------------------------------------------------------- role lookup


class TestRoleResources:
    def test_an_unknown_role_is_a_404(self, client, auth_headers):
        assert client.get("/learning/roles/999999/resources", headers=auth_headers).status_code == 404

    def test_a_role_with_no_curated_requirements_reports_insufficient_data(self, client, auth_headers):
        """The conftest seed gives Data Analyst no weights at all."""
        roles = client.get("/roles", headers=auth_headers).json()
        role_id = next(r["id"] for r in roles if r["name"] == "Data Analyst")

        body = client.get(f"/learning/roles/{role_id}/resources", headers=auth_headers).json()

        assert body["insufficient_data"] is True
        assert body["recommendations"] == []

    def test_requirements_without_resources_are_named_not_hidden(self, client, db, auth_headers):
        roles = client.get("/roles", headers=auth_headers).json()
        role_id = next(r["id"] for r in roles if r["name"] == "SDE")
        canonical = SkillVocabulary(
            key="dsa_api", canonical_name="DSA", assessment_type="coding",
            provenance="seeded", status="active",
        )
        db.add(canonical)
        db.commit()
        db.refresh(canonical)
        db.add(
            RoleSkillWeightSource(
                role_id=role_id, canonical_skill_id=canonical.id, skill_name="DSA",
                weight=1.0, assessment_type="coding", version=1, provenance="curated",
                confidence_band="medium", observed_at=datetime.date(2026, 12, 1),
            )
        )
        db.commit()

        body = client.get(f"/learning/roles/{role_id}/resources", headers=auth_headers).json()

        assert body["role_name"] == "SDE"
        assert body["unresourced_skills"] == ["DSA"]
        assert body["insufficient_data"] is True

    def test_a_role_requirement_match_quotes_the_curated_weight(self, client, db, auth_headers):
        roles = client.get("/roles", headers=auth_headers).json()
        role_id = next(r["id"] for r in roles if r["name"] == "SDE")
        canonical = SkillVocabulary(
            key="python_api", canonical_name="Python", assessment_type="coding",
            provenance="seeded", status="active",
        )
        db.add(canonical)
        db.commit()
        db.refresh(canonical)
        db.add(
            RoleSkillWeightSource(
                role_id=role_id, canonical_skill_id=canonical.id, skill_name="Python",
                weight=0.9, assessment_type="coding", version=1, provenance="curated",
                confidence_band="medium", observed_at=datetime.date(2026, 12, 1),
            )
        )
        db.commit()
        _resource(db, canonical_skill_id=canonical.id)

        body = client.get(f"/learning/roles/{role_id}/resources", headers=auth_headers).json()

        assert body["insufficient_data"] is False
        recommendation = body["recommendations"][0]
        assert recommendation["basis"] == "role_requirement"
        assert recommendation["role_weight"] == 0.9
        assert any("weight 0.9" in reason for reason in recommendation["reasons"])


# ------------------------------------------------------------- roadmap tasks and isolation


class TestRoadmapTaskResources:
    def test_the_owner_sees_resources_for_their_task(self, client, db, auth_headers):
        task = _task_for(client, db, auth_headers)
        _resource(db)

        body = client.get(f"/learning/roadmap-tasks/{task.id}/resources", headers=auth_headers).json()

        assert body["roadmap_task_id"] == task.id
        assert body["skill_tag"] == "Python"
        assert body["task_status"] == "pending"
        assert len(body["recommendations"]) == 1

    def test_another_students_task_is_reported_as_not_found(self, client, db, auth_headers, other_headers):
        """404, never 403 -- a 403 would confirm the task exists."""
        task = _task_for(client, db, auth_headers)
        _resource(db)

        response = client.get(f"/learning/roadmap-tasks/{task.id}/resources", headers=other_headers)

        assert response.status_code == 404

    def test_a_task_that_does_not_exist_is_reported_identically(self, client, auth_headers):
        assert (
            client.get("/learning/roadmap-tasks/999999/resources", headers=auth_headers).status_code == 404
        )

    def test_a_practice_task_prefers_practice_material(self, client, db, auth_headers):
        task = _task_for(client, db, auth_headers, task_type="practice")
        _resource(db, title="Docs", resource_type="documentation")
        _resource(
            db, title="Practice", resource_type="practice",
            url="https://leetcode.com/studyplan/", url_host="leetcode.com", provider="LeetCode",
        )

        body = client.get(f"/learning/roadmap-tasks/{task.id}/resources", headers=auth_headers).json()

        assert body["recommendations"][0]["resource"]["title"] == "Practice"


# ---------------------------------------------------------------------------- progress API


class TestProgress:
    def test_a_student_can_record_their_own_progress(self, client, db, auth_headers):
        resource = _resource(db)

        response = client.put(
            f"/learning/resources/{resource.id}/progress",
            json={"state": "IN_PROGRESS"},
            headers=auth_headers,
        )

        assert response.status_code == 200
        assert response.json()["state"] == "IN_PROGRESS"
        assert response.json()["completed_at"] is None

    def test_completing_records_when(self, client, db, auth_headers):
        resource = _resource(db)

        body = client.put(
            f"/learning/resources/{resource.id}/progress",
            json={"state": "COMPLETED"},
            headers=auth_headers,
        ).json()

        assert body["completed_at"] is not None

    def test_submitting_the_same_state_twice_is_idempotent(self, client, db, auth_headers):
        resource = _resource(db)
        for _ in range(2):
            client.put(
                f"/learning/resources/{resource.id}/progress",
                json={"state": "IN_PROGRESS"},
                headers=auth_headers,
            )

        assert client.get("/learning/activity", headers=auth_headers).json()["total"] == 1

    def test_an_unknown_state_is_rejected(self, client, db, auth_headers):
        resource = _resource(db)

        response = client.put(
            f"/learning/resources/{resource.id}/progress",
            json={"state": "ALMOST"},
            headers=auth_headers,
        )

        assert response.status_code == 422

    def test_progress_against_an_unknown_resource_is_a_404(self, client, auth_headers):
        response = client.put(
            "/learning/resources/999999/progress", json={"state": "IN_PROGRESS"}, headers=auth_headers
        )

        assert response.status_code == 404

    def test_progress_cannot_cite_another_students_roadmap_task(self, client, db, auth_headers, other_headers):
        """The id is re-derived from the authenticated profile; a foreign key alone would
        happily have accepted it."""
        task = _task_for(client, db, auth_headers)
        resource = _resource(db)

        response = client.put(
            f"/learning/resources/{resource.id}/progress",
            json={"state": "IN_PROGRESS", "roadmap_task_id": task.id},
            headers=other_headers,
        )

        assert response.status_code == 404

    def test_opening_a_resource_starts_it_without_completing_it(self, client, db, auth_headers):
        resource = _resource(db)

        body = client.post(
            f"/learning/resources/{resource.id}/open", json={}, headers=auth_headers
        ).json()

        assert body["state"] == "IN_PROGRESS"
        assert body["completed_at"] is None
        assert body["last_accessed_at"] is not None

    def test_opening_a_resource_never_completes_the_roadmap_task(self, client, db, auth_headers):
        """The explicit rule of M5.2-D, asserted through the API."""
        task = _task_for(client, db, auth_headers)
        resource = _resource(db)

        client.post(
            f"/learning/resources/{resource.id}/open",
            json={"roadmap_task_id": task.id},
            headers=auth_headers,
        )

        body = client.get(f"/learning/roadmap-tasks/{task.id}/resources", headers=auth_headers).json()
        assert body["task_status"] == "pending"


class TestActivityIsolation:
    def test_the_feed_returns_only_the_callers_own_activity(self, client, db, auth_headers, other_headers):
        resource = _resource(db)
        client.put(
            f"/learning/resources/{resource.id}/progress",
            json={"state": "COMPLETED"},
            headers=auth_headers,
        )

        mine = client.get("/learning/activity", headers=auth_headers).json()
        theirs = client.get("/learning/activity", headers=other_headers).json()

        assert mine["total"] == 1
        assert theirs == {"total": 0, "entries": []}

    def test_two_students_hold_independent_state_on_one_resource(self, client, db, auth_headers, other_headers):
        resource = _resource(db)
        client.put(
            f"/learning/resources/{resource.id}/progress",
            json={"state": "COMPLETED"}, headers=auth_headers,
        )
        client.put(
            f"/learning/resources/{resource.id}/progress",
            json={"state": "PAUSED"}, headers=other_headers,
        )

        assert client.get("/learning/activity", headers=auth_headers).json()["entries"][0]["progress"][
            "state"
        ] == "COMPLETED"
        assert client.get("/learning/activity", headers=other_headers).json()["entries"][0]["progress"][
            "state"
        ] == "PAUSED"

    def test_the_feed_can_be_filtered_by_state(self, client, db, auth_headers):
        first = _resource(db, title="A", url="https://docs.python.org/3/a.html")
        second = _resource(db, title="B", url="https://docs.python.org/3/b.html")
        client.put(
            f"/learning/resources/{first.id}/progress", json={"state": "COMPLETED"}, headers=auth_headers
        )
        client.put(
            f"/learning/resources/{second.id}/progress", json={"state": "PAUSED"}, headers=auth_headers
        )

        body = client.get("/learning/activity?state=COMPLETED", headers=auth_headers).json()

        assert body["total"] == 1
        assert body["entries"][0]["resource"]["title"] == "A"

    def test_an_unknown_filter_state_is_rejected(self, client, auth_headers):
        assert client.get("/learning/activity?state=NEARLY", headers=auth_headers).status_code == 422

    def test_the_detail_view_carries_the_callers_progress_only(
        self, client, db, auth_headers, other_headers
    ):
        resource = _resource(db)
        client.put(
            f"/learning/resources/{resource.id}/progress",
            json={"state": "COMPLETED"}, headers=auth_headers,
        )

        mine = client.get(f"/learning/resources/{resource.id}", headers=auth_headers).json()
        theirs = client.get(f"/learning/resources/{resource.id}", headers=other_headers).json()

        assert mine["progress"]["state"] == "COMPLETED"
        assert theirs["progress"] is None

    def test_a_withdrawn_resource_is_not_retrievable(self, client, db, auth_headers):
        resource = _resource(
            db,
            verification_status=VERIFICATION_INACTIVE,
            last_verified_at=datetime.datetime(2026, 12, 20, tzinfo=datetime.timezone.utc),
            is_active=False,
        )

        assert client.get(f"/learning/resources/{resource.id}", headers=auth_headers).status_code == 404


class TestNoCredentialLeakage:
    def test_a_response_never_carries_internal_verification_plumbing(self, client, db, auth_headers):
        """verification_source names an internal mechanism and has no meaning to a student, so
        it is not published. Nor is anything else that is not a field of this schema."""
        _resource(db)

        returned = client.get("/learning/resources?skill=Python", headers=auth_headers).json()[
            "recommendations"
        ][0]["resource"]

        assert set(returned) == {
            "id", "skill_name", "title", "provider", "url", "resource_type", "difficulty",
            "language", "estimated_minutes", "pricing", "description", "verification_status",
            "last_verified_at", "is_official_source",
        }


# ------------------------------------------------------------------- M5.3-C learning plan


class TestRoleLearningPlan:
    """The plan endpoint composes existing engines; these assert the HTTP contract around it."""

    def _curated_sde(self, client, db, auth_headers, *, skill="Python", weight=0.9, with_resource=True):
        roles = client.get("/roles", headers=auth_headers).json()
        role_id = next(r["id"] for r in roles if r["name"] == "SDE")
        canonical = SkillVocabulary(
            key=f"{skill.casefold()}_plan", canonical_name=skill, assessment_type="coding",
            provenance="seeded", status="active",
        )
        db.add(canonical)
        db.commit()
        db.refresh(canonical)
        db.add(SkillAlias(canonical_skill_id=canonical.id, alias=skill, alias_folded=skill.casefold()))
        db.add(
            RoleSkillWeightSource(
                role_id=role_id, canonical_skill_id=canonical.id, skill_name=skill,
                weight=weight, assessment_type="coding", version=1, provenance="curated",
                confidence_band="medium", observed_at=datetime.date(2026, 12, 1),
            )
        )
        db.commit()
        if with_resource:
            _resource(db, canonical_skill_id=canonical.id)
        return role_id

    def test_an_unknown_role_is_a_404(self, client, auth_headers):
        assert client.get("/learning/roles/999999/plan", headers=auth_headers).status_code == 404

    def test_a_role_nobody_has_curated_says_so_with_a_reason(self, client, auth_headers):
        """The conftest seed gives Data Analyst no weights -- the same honest state the 29 roles
        M5.3-B3 deliberately refused to curate are in."""
        roles = client.get("/roles", headers=auth_headers).json()
        role_id = next(r["id"] for r in roles if r["name"] == "Data Analyst")

        body = client.get(f"/learning/roles/{role_id}/plan", headers=auth_headers).json()

        assert body["insufficient_data"] is True
        assert body["requirements"] == []
        assert body["insufficient_data_reason"]
        assert "Data Analyst" in body["insufficient_data_reason"]
        assert body["next_action"]["kind"] == "none"

    def test_a_curated_role_returns_a_banded_plan_with_reasons(self, client, db, auth_headers):
        role_id = self._curated_sde(client, db, auth_headers)

        body = client.get(f"/learning/roles/{role_id}/plan", headers=auth_headers).json()

        assert body["insufficient_data"] is False
        requirement = body["requirements"][0]
        assert requirement["skill_name"] == "Python"
        assert requirement["weight"] == 0.9
        # A fresh account has demonstrated nothing, so a 0.9 requirement is the thing to do now.
        assert requirement["priority"] == "focus_now"
        assert requirement["evidence_state"] == "claimed"
        assert requirement["objective"]
        assert requirement["has_resources"] is True
        assert any("0.9" in reason for reason in requirement["reasons"])
        assert body["counts"]["focus_now"] == 1

    def test_the_next_action_names_a_resource_the_student_has_not_finished(self, client, db, auth_headers):
        role_id = self._curated_sde(client, db, auth_headers)

        body = client.get(f"/learning/roles/{role_id}/plan", headers=auth_headers).json()

        assert body["next_action"]["kind"] == "learn"
        assert body["next_action"]["skill_name"] == "Python"
        assert body["next_action"]["resource_id"] is not None
        assert body["next_action"]["reason"]

    def test_a_requirement_with_no_resource_is_named_not_hidden(self, client, db, auth_headers):
        role_id = self._curated_sde(client, db, auth_headers, skill="Aptitude", with_resource=False)

        body = client.get(f"/learning/roles/{role_id}/plan", headers=auth_headers).json()

        assert body["unresourced_skills"] == ["Aptitude"]
        assert body["requirements"][0]["has_resources"] is False
        assert body["requirements"][0]["resources"] == []
        # Nothing left to consume, so the honest next step is to produce evidence.
        assert body["next_action"]["kind"] == "prove"

    def test_completing_the_resource_does_not_mark_the_requirement_satisfied(self, client, db, auth_headers):
        """Finishing a tutorial is not evidence of the skill. If it were enough, a student could
        clear the whole plan without demonstrating anything."""
        role_id = self._curated_sde(client, db, auth_headers)
        plan = client.get(f"/learning/roles/{role_id}/plan", headers=auth_headers).json()
        resource_id = plan["next_action"]["resource_id"]

        client.put(
            f"/learning/resources/{resource_id}/progress",
            json={"state": "COMPLETED"},
            headers=auth_headers,
        )
        after = client.get(f"/learning/roles/{role_id}/plan", headers=auth_headers).json()

        assert after["requirements"][0]["priority"] == "focus_now"
        assert after["counts"]["satisfied"] == 0
        # The material is done, so the plan now asks for proof rather than more reading.
        assert after["next_action"]["kind"] == "prove"

    def test_opening_a_resource_does_not_complete_anything_in_the_plan(self, client, db, auth_headers):
        role_id = self._curated_sde(client, db, auth_headers)
        plan = client.get(f"/learning/roles/{role_id}/plan", headers=auth_headers).json()
        resource_id = plan["next_action"]["resource_id"]

        client.post(f"/learning/resources/{resource_id}/open", json={}, headers=auth_headers)
        after = client.get(f"/learning/roles/{role_id}/plan", headers=auth_headers).json()

        assert after["next_action"]["kind"] == "learn"
        assert after["requirements"][0]["resources"][0]["progress"]["state"] == "IN_PROGRESS"

    def test_one_students_progress_does_not_appear_in_anothers_plan(self, client, db, auth_headers, other_headers):
        role_id = self._curated_sde(client, db, auth_headers)
        plan = client.get(f"/learning/roles/{role_id}/plan", headers=auth_headers).json()
        resource_id = plan["next_action"]["resource_id"]
        client.put(
            f"/learning/resources/{resource_id}/progress",
            json={"state": "COMPLETED"},
            headers=auth_headers,
        )

        stranger = client.get(f"/learning/roles/{role_id}/plan", headers=other_headers).json()

        assert stranger["next_action"]["kind"] == "learn"
        assert stranger["requirements"][0]["resources"][0]["progress"] is None

    def test_the_payload_carries_no_percentage(self, client, db, auth_headers):
        """The product already has five meters. A sixth would read as the others being wrong."""
        role_id = self._curated_sde(client, db, auth_headers)

        body = client.get(f"/learning/roles/{role_id}/plan", headers=auth_headers).json()

        banned = ("percent", "percentage", "score", "readiness")
        for key in list(body) + list(body["requirements"][0]):
            assert not any(word in key.lower() for word in banned), key
