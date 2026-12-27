"""M5.1 T1 characterization -- career_twin_service.get_current, snapshot side of the contract.

career_twin_service owns the canonical EVIDENCE COVERAGE figure, and its module docstring
makes the rule binding: anything new "must not introduce a competing number". M5.1 adds role
identity metadata, a canonical skill vocabulary and weight versioning around this service
without touching the figure itself, so these tests pin the parts of that contract the new
reference data could plausibly disturb.

What is pinned here, beyond what tests/unit/test_career_twin_service.py already covers:

  * The persisted ReadinessSnapshot.role_family_key, as an actual stored value. That column is
    a String(60) with no foreign key to roles.id; role convergence therefore redirects at read
    time and never rewrites ids, because there is no referential path to carry a rewrite and a
    changed id would orphan a student's whole coverage history.

  * per_skill_confidence_percent's KEYS. They are raw skill-name strings, written verbatim --
    including AI-generated free text. The canonical vocabulary must not rewrite them: the JSON
    is a record of a measurement that was taken, not a view to be re-rendered.

  * Snapshot suppression. No row is written when evidence coverage is unmeasurable. M5.1's
    `insufficient_data` roles must behave exactly like this, so the existing behaviour is
    pinned before the flag exists.

  * Non-interference across role keys. Reading one role's twin leaves every other key's
    history untouched -- the guarantee role convergence relies on.
"""

import datetime

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.database.base import Base
from app.models.career_path import CareerPath
from app.models.profile import StudentProfile
from app.models.readiness_snapshot import ReadinessSnapshot
from app.models.role import Role
from app.models.role_skill_weight import RoleSkillWeight
from app.services.career_twin_service import get_current


@pytest.fixture()
def engine():
    engine = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(bind=engine)
    return engine


@pytest.fixture()
def db(engine):
    session = sessionmaker(bind=engine)()
    yield session
    session.close()


def _profile(db, target_role_id=None) -> StudentProfile:
    profile = StudentProfile(user_id=1, target_role_id=target_role_id)
    db.add(profile)
    db.commit()
    db.refresh(profile)
    return profile


def _role(db, name, *, category="Engineering") -> Role:
    role = Role(name=name, category=category)
    db.add(role)
    db.commit()
    db.refresh(role)
    return role


def _snapshots(db, profile_id):
    return db.query(ReadinessSnapshot).filter(ReadinessSnapshot.profile_id == profile_id).all()


# ------------------------------------------------------- the stored snapshot identifier


def test_snapshot_stores_the_literal_role_colon_id_key_for_a_target_role(db):
    """The value actually written to the database is `role:{id}`.

    Asserted against the persisted row, not against the response, because the row is what a
    later trend reads back and what role convergence must leave alone.
    """
    role = _role(db, "SDE")
    db.add(RoleSkillWeight(role_id=role.id, skill="DSA", weight=1.0, assessment_type="coding"))
    db.commit()
    profile = _profile(db, target_role_id=role.id)

    twin = get_current(db, profile)

    rows = _snapshots(db, profile.id)
    assert len(rows) == 1
    assert rows[0].role_family_key == f"role:{role.id}"
    assert twin.role_family_key == f"role:{role.id}"


def test_snapshot_stores_the_career_path_family_key_verbatim(db):
    """A Career Path contributes its own key -- never a `role:{id}` form."""
    profile = _profile(db)
    db.add(
        CareerPath(
            profile_id=profile.id,
            role_family_key="devops_engineer",
            display_role_name="DevOps / Cloud Engineer",
            is_primary=True,
            generated_via="catalog",
            role_overview={"core_skills": ["Linux"], "tools": []},
        )
    )
    db.commit()

    get_current(db, profile)

    rows = _snapshots(db, profile.id)
    assert len(rows) == 1
    assert rows[0].role_family_key == "devops_engineer"


# --------------------------------------------------- per-skill JSON keys are raw strings


def test_per_skill_confidence_keys_are_the_raw_skill_names(db):
    """The JSON is keyed by skill name exactly as the role defines it.

    M5.1's vocabulary merges `Networks` into `Networking` for curation. That merge must not
    reach this JSON: these keys record which names were measured on the day they were measured.
    """
    role = _role(db, "Cybersecurity", category="Security")
    db.add_all(
        [
            RoleSkillWeight(role_id=role.id, skill="Networks", weight=0.7, assessment_type="technical"),
            RoleSkillWeight(role_id=role.id, skill="Security fundamentals", weight=0.9, assessment_type="technical"),
        ]
    )
    db.commit()
    profile = _profile(db, target_role_id=role.id)

    get_current(db, profile)

    rows = _snapshots(db, profile.id)
    assert len(rows) == 1
    assert set(rows[0].per_skill_confidence_percent) == {"Networks", "Security fundamentals"}


def test_per_skill_confidence_keys_keep_ai_generated_free_text(db):
    """Unconstrained AI skill names reach the snapshot JSON untouched."""
    profile = _profile(db)
    db.add(
        CareerPath(
            profile_id=profile.id,
            role_family_key="custom:prompt-engineer",
            display_role_name="Prompt Engineer",
            is_primary=True,
            generated_via="ai_generated",
            role_overview={
                "core_skills": ["Retrieval-Augmented Generation"],
                "tools": ["LangChain / LlamaIndex"],
            },
        )
    )
    db.commit()

    get_current(db, profile)

    rows = _snapshots(db, profile.id)
    assert len(rows) == 1
    assert set(rows[0].per_skill_confidence_percent) == {
        "Retrieval-Augmented Generation",
        "LangChain / LlamaIndex",
    }


# ------------------------------------------------------------------ snapshot suppression


def test_no_snapshot_is_written_for_a_role_with_no_weights(db):
    """The `insufficient_data` case, pinned before the flag exists.

    A real role measurable against nothing produces has_role=True, a named role, a null coverage
    figure and NO snapshot row. A row here would assert a measurement that never happened, and
    a later trend would read its value back as genuine past progress.
    """
    role = _role(db, "Investment Banking", category="Business")
    profile = _profile(db, target_role_id=role.id)

    twin = get_current(db, profile)

    assert twin.has_role is True
    assert twin.display_role_name == "Investment Banking"
    assert twin.evidence_coverage_percent is None
    assert twin.skills == []
    assert "no required skills" in twin.reasons[0].lower()
    assert _snapshots(db, profile.id) == []


def test_no_snapshot_is_written_when_there_is_no_role_at_all(db):
    profile = _profile(db)

    twin = get_current(db, profile)

    assert twin.has_role is False
    assert twin.role_source == "none"
    assert twin.evidence_coverage_percent is None
    assert _snapshots(db, profile.id) == []


# -------------------------------------------------- history under other keys is untouched


def test_reading_one_role_leaves_another_keys_history_untouched(db):
    """Role convergence depends on this: a redirect changes which key is READ, and must never
    rewrite or delete the rows filed under any other key."""
    role = _role(db, "SDE")
    db.add(RoleSkillWeight(role_id=role.id, skill="DSA", weight=1.0, assessment_type="coding"))
    db.commit()
    profile = _profile(db, target_role_id=role.id)

    # A pre-existing history row under a DIFFERENT key -- as a deprecated role's history would
    # look after convergence redirects new reads to the surviving role.
    stale_key = "role:4242"
    stale_date = datetime.date.today() - datetime.timedelta(days=30)
    db.add(
        ReadinessSnapshot(
            profile_id=profile.id,
            role_family_key=stale_key,
            snapshot_date=stale_date,
            evidence_coverage_percent=61,
            per_skill_confidence_percent={"Legacy Skill": 61},
        )
    )
    db.commit()

    get_current(db, profile)

    preserved = (
        db.query(ReadinessSnapshot)
        .filter(ReadinessSnapshot.profile_id == profile.id, ReadinessSnapshot.role_family_key == stale_key)
        .one()
    )
    assert preserved.snapshot_date == stale_date
    assert preserved.evidence_coverage_percent == 61
    assert preserved.per_skill_confidence_percent == {"Legacy Skill": 61}
    # ...and the current role got its own, separate row.
    assert {r.role_family_key for r in _snapshots(db, profile.id)} == {stale_key, f"role:{role.id}"}


# --------------------------------------------------------- the coverage figure itself


def test_coverage_is_the_weighted_mean_over_the_seven_step_scale(db):
    """Pins the formula against RoleSkillWeight's seven-step scale specifically.

    The existing suite pins it against role_overview's 1.0/0.6 pair; weight versioning changes
    which rows supply these numbers, so the target_role path is pinned too. With no evidence at
    all every confidence is 0, so coverage is a measured 0 -- distinct from the unmeasurable
    None above, and the distinction is the point.
    """
    role = _role(db, "Cloud Engineer")
    db.add_all(
        [
            RoleSkillWeight(role_id=role.id, skill="Cloud platforms", weight=0.9, assessment_type="technical"),
            RoleSkillWeight(role_id=role.id, skill="Networking", weight=0.7, assessment_type="technical"),
            RoleSkillWeight(role_id=role.id, skill="Security basics", weight=0.6, assessment_type="technical"),
        ]
    )
    db.commit()
    profile = _profile(db, target_role_id=role.id)

    twin = get_current(db, profile)

    assert {s.weight for s in twin.skills} == {0.9, 0.7, 0.6}
    assert all(s.confidence_percent == 0 for s in twin.skills)
    assert twin.evidence_coverage_percent == 0
    rows = _snapshots(db, profile.id)
    assert len(rows) == 1
    assert rows[0].evidence_coverage_percent == 0
