"""M5.1 Phase E: the role read APIs.

The central claim of this batch is backward compatibility, so most of these tests are about
what did NOT change. `GET /roles` with no query parameters is the contract the Android role
picker depends on (data/remote/UsersApi.kt calls it with none), so its default response must
stay byte-compatible: the same rows, the same order, and the original four fields unchanged.

The conftest seed gives SDE six legacy weights and Data Analyst none, which is exactly the
measurable / insufficient_data pair this endpoint has to tell apart.
"""

import datetime

import pytest

from app.api.deps import get_db
from app.main import app
from app.models.role import ROLE_STATUS_DEPRECATED, ROLE_STATUS_NOT_A_ROLE, Role
from app.models.role_skill_weight_source import RoleSkillWeightSource
from app.models.skill_vocabulary import SkillAlias, SkillVocabulary


@pytest.fixture()
def db(client):
    """The session the app itself is using -- see conftest for why this is the safe handle."""
    return next(app.dependency_overrides[get_db]())


def _role(db, name, **kwargs) -> Role:
    role = Role(name=name, category=kwargs.pop("category", "Engineering"), **kwargs)
    db.add(role)
    db.commit()
    db.refresh(role)
    return role


def _canonical(db, key, name, assessment_type="technical") -> SkillVocabulary:
    entry = SkillVocabulary(
        key=key, canonical_name=name, assessment_type=assessment_type, provenance="seeded", status="active"
    )
    db.add(entry)
    db.commit()
    db.refresh(entry)
    db.add(
        SkillAlias(canonical_skill_id=entry.id, alias=name, alias_folded=name.casefold(), source="db_weight")
    )
    db.commit()
    return entry


def _weight(db, role_id, canonical, weight, *, version=1, band="low", notes=None):
    db.add(
        RoleSkillWeightSource(
            role_id=role_id,
            canonical_skill_id=canonical.id,
            skill_name=canonical.canonical_name,
            assessment_type=canonical.assessment_type,
            weight=weight,
            version=version,
            provenance="curated",
            source_ref="test",
            observed_at=datetime.date(2026, 12, 27),
            evidence_notes=notes,
            confidence_band=band,
        )
    )
    db.commit()


# ------------------------------------------------------------------ backward compatibility


def test_the_default_response_keeps_the_original_contract(client):
    response = client.get("/roles")

    assert response.status_code == 200
    roles = response.json()
    assert [role["name"] for role in roles] == ["Data Analyst", "SDE"]  # still ordered by name
    for role in roles:
        for original in ("id", "name", "category", "description"):
            assert original in role


def test_the_default_response_hides_nothing(client, db):
    """Filters are opt-in. Hiding the mis-seeded category and industry rows from the role
    picker is user-visible, so it stays an explicit product decision rather than a side effect
    of this milestone."""
    _role(db, "Consulting", category="Business", status=ROLE_STATUS_NOT_A_ROLE)
    canonical = _role(db, "QA/Test Engineer")
    duplicate = _role(db, "QA Engineer", status=ROLE_STATUS_DEPRECATED)
    duplicate.canonical_role_id = canonical.id
    db.commit()

    names = {role["name"] for role in client.get("/roles").json()}

    assert "Consulting" in names
    assert "QA Engineer" in names


def test_the_new_fields_are_additive_and_populated(client):
    sde = next(role for role in client.get("/roles").json() if role["name"] == "SDE")

    assert sde["status"] == "active"
    assert sde["canonical_role_id"] is None
    assert sde["family_key"] is None
    # SDE carries the conftest's six legacy weights.
    assert sde["measurable"] is True
    assert sde["insufficient_data"] is False


def test_a_role_with_no_weights_reports_insufficient_data(client):
    analyst = next(role for role in client.get("/roles").json() if role["name"] == "Data Analyst")

    assert analyst["measurable"] is False
    assert analyst["insufficient_data"] is True


# --------------------------------------------------------------------------- the filters


def test_measurable_true_returns_only_roles_with_weights(client):
    roles = client.get("/roles", params={"measurable": "true"}).json()

    assert [role["name"] for role in roles] == ["SDE"]


def test_measurable_false_returns_only_roles_without_weights(client):
    roles = client.get("/roles", params={"measurable": "false"}).json()

    assert [role["name"] for role in roles] == ["Data Analyst"]


def test_non_roles_can_be_excluded(client, db):
    _role(db, "Investment Banking", category="Business", status=ROLE_STATUS_NOT_A_ROLE)

    names = {role["name"] for role in client.get("/roles", params={"include_non_roles": "false"}).json()}

    assert "Investment Banking" not in names
    assert "SDE" in names


def test_deprecated_duplicates_can_be_excluded(client, db):
    canonical = _role(db, "ML Engineer")
    duplicate = _role(db, "Machine Learning Engineer", status=ROLE_STATUS_DEPRECATED)
    duplicate.canonical_role_id = canonical.id
    db.commit()

    names = {role["name"] for role in client.get("/roles", params={"include_deprecated": "false"}).json()}

    assert "Machine Learning Engineer" not in names
    assert "ML Engineer" in names


def test_a_non_role_is_never_measurable_even_with_weights_attached(client, db):
    """The classification wins over the data: a category is not a thing a student can be
    measured against, however many weights someone attaches to it."""
    role = _role(db, "Core Engineering", category="Core Engineering", status=ROLE_STATUS_NOT_A_ROLE)
    _weight(db, role.id, _canonical(db, "sql", "SQL", "sql"), 0.7)

    entry = next(r for r in client.get("/roles").json() if r["name"] == "Core Engineering")

    assert entry["measurable"] is False
    assert entry["insufficient_data"] is True


def test_a_deprecated_role_borrows_its_survivors_measurability(client, db):
    canonical = _role(db, "ML Engineer")
    _weight(db, canonical.id, _canonical(db, "python", "Python", "coding"), 0.9)
    duplicate = _role(db, "Machine Learning Engineer", status=ROLE_STATUS_DEPRECATED)
    duplicate.canonical_role_id = canonical.id
    db.commit()

    entry = next(r for r in client.get("/roles").json() if r["name"] == "Machine Learning Engineer")

    assert entry["measurable"] is True
    assert entry["canonical_role_id"] == canonical.id


# ------------------------------------------------------------------------- requirements


def test_requirements_report_every_weight_with_its_provenance(client, db):
    role = _role(db, "Cloud Engineer")
    _weight(db, role.id, _canonical(db, "cloud_platforms", "Cloud Platforms"), 0.9, band="medium")
    _weight(db, role.id, _canonical(db, "networking", "Networking"), 0.7, band="low", notes="kept as measured")

    body = client.get(f"/roles/{role.id}/requirements").json()

    assert body["insufficient_data"] is False
    assert body["version"] == 1
    assert body["provenance"] == "curated"
    assert body["observed_at"] == "2026-12-27"
    # Heaviest first, so the client does not have to sort to show what matters most.
    assert [skill["skill"] for skill in body["skills"]] == ["Cloud Platforms", "Networking"]
    assert body["skills"][0]["weight"] == 0.9
    assert body["skills"][0]["canonical_key"] == "cloud_platforms"
    assert body["skills"][1]["evidence_notes"] == "kept as measured"


def test_the_reported_confidence_is_the_weakest_in_the_set(client, db):
    """A requirement set is only as trustworthy as its least-evidenced skill, so the weakest
    band is reported rather than the most flattering one."""
    role = _role(db, "Data Engineer")
    _weight(db, role.id, _canonical(db, "etl", "ETL"), 0.8, band="medium")
    _weight(db, role.id, _canonical(db, "spark", "Spark"), 0.6, band="low")

    assert client.get(f"/roles/{role.id}/requirements").json()["confidence_band"] == "low"


def test_requirements_for_a_role_with_no_weights_are_honestly_empty(client):
    analyst_id = next(role["id"] for role in client.get("/roles").json() if role["name"] == "Data Analyst")

    body = client.get(f"/roles/{analyst_id}/requirements").json()

    assert body["insufficient_data"] is True
    assert body["skills"] == []
    assert body["version"] is None
    assert body["role"]["name"] == "Data Analyst"


def test_requirements_for_an_unknown_role_are_a_404(client):
    assert client.get("/roles/424242/requirements").status_code == 404


def test_requirements_for_a_deprecated_role_answer_with_the_survivors_set(client, db):
    """200 with canonical_role_id populated, not a redirect: the Retrofit client has no redirect
    handling, and naming where the answer came from is more useful than a 3xx."""
    canonical = _role(db, "QA/Test Engineer")
    _weight(db, canonical.id, _canonical(db, "test_design", "Test design", "case_study"), 0.7)
    duplicate = _role(db, "QA Engineer", status=ROLE_STATUS_DEPRECATED)
    duplicate.canonical_role_id = canonical.id
    db.commit()

    body = client.get(f"/roles/{duplicate.id}/requirements").json()

    assert body["insufficient_data"] is False
    assert [skill["skill"] for skill in body["skills"]] == ["Test design"]
    # The response still identifies the role that was asked for, and where it redirected.
    assert body["role"]["id"] == duplicate.id
    assert body["role"]["canonical_role_id"] == canonical.id


def test_requirements_follow_the_roles_active_weight_version(client, db):
    role = _role(db, "SDE 2")
    dsa = _canonical(db, "dsa", "DSA", "coding")
    _weight(db, role.id, dsa, 1.0, version=1)
    _weight(db, role.id, dsa, 0.8, version=2, band="medium")

    assert client.get(f"/roles/{role.id}/requirements").json()["skills"][0]["weight"] == 1.0

    role.active_weight_version = 2
    db.commit()

    promoted = client.get(f"/roles/{role.id}/requirements").json()
    assert promoted["skills"][0]["weight"] == 0.8
    assert promoted["version"] == 2


def test_requirements_for_a_non_role_are_insufficient_data(client, db):
    role = _role(db, "Finance", category="Business", status=ROLE_STATUS_NOT_A_ROLE)
    _weight(db, role.id, _canonical(db, "excel", "Excel", "tool"), 0.7)

    body = client.get(f"/roles/{role.id}/requirements").json()

    assert body["insufficient_data"] is True
    assert body["skills"] == []


def test_requirements_need_no_authentication(client):
    """Matches GET /roles, which has always been open: the catalog is reference data, not
    anyone's personal information."""
    sde_id = next(role["id"] for role in client.get("/roles").json() if role["name"] == "SDE")

    assert client.get(f"/roles/{sde_id}/requirements").status_code == 200
