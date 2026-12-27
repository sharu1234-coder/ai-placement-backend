"""M5.1 T1 characterization -- role_context.resolve_role_context.

These tests pin behaviour that M5.1 must NOT change. They are deliberately redundant with
nothing: each one covers a guarantee the role-identity convergence or the canonical skill
vocabulary could plausibly break, and that no existing test currently asserts.

What is pinned here, and why each matters to M5.1:

  * `role:{id}` key synthesis. ReadinessSnapshot.role_family_key is a String(60) holding this
    value with NO foreign key to roles.id. Role convergence therefore cannot rewrite role ids:
    there is nothing to cascade through, and a rewritten id would silently strand a student's
    entire coverage history. The exact string form is load-bearing, so it is asserted directly
    rather than inferred from behaviour.

  * Raw-string pass-through of skill names. CareerPath.role_overview holds AI-generated
    free text (GeneratedRoleOverview.core_skills is List[str], unconstrained), so the canonical
    skill vocabulary must resolve names without rewriting unknown ones. A vocabulary that
    normalised these at read time would change which keys downstream weights are looked up by.

  * The two weight scales that reach the same student. Career Path resolves through
    role_overview at 1.0/0.6; a legacy target role resolves through RoleSkillWeight's seven-step
    scale. This divergence (M5.0 defect D-2) is deliberately NOT fixed in M5.1, so it is pinned
    to prove the milestone left the live calculation alone.

  * Never fabricating a role. resolve_role_context returns None rather than a default when
    neither source is set -- the `insufficient_data` story M5.1 formalises depends on this
    already being honest.
"""

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.database.base import Base
from app.models.career_path import CareerPath
from app.models.profile import StudentProfile
from app.models.role import Role
from app.models.role_skill_weight import RoleSkillWeight
from app.services.role_context import resolve_role_context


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


def _profile(db, target_role_id=None, *, user_id=1) -> StudentProfile:
    # user_id carries a UNIQUE constraint, so a test needing two profiles must vary it.
    profile = StudentProfile(user_id=user_id, target_role_id=target_role_id)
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


# --------------------------------------------------------------------- no role is not a role


def test_no_career_path_and_no_target_role_returns_none(db):
    """Never a fabricated default. M5.1 adds `insufficient_data` on top of this, not instead."""
    assert resolve_role_context(db, _profile(db)) is None


def test_target_role_id_pointing_at_a_missing_role_returns_none(db):
    """A dangling target_role_id resolves to None, not to a synthesized placeholder role.

    Relevant to M5.1 because convergence marks rows deprecated/not_a_role rather than deleting
    them -- precisely so this branch is never reached for a role a student already picked.
    """
    profile = _profile(db, target_role_id=4242)
    assert resolve_role_context(db, profile) is None


# ------------------------------------------------------------------- the role:{id} key form


def test_target_role_synthesizes_the_literal_role_colon_id_key(db):
    """The snapshot key format is `role:{id}` exactly -- no padding, prefix or separator drift.

    ReadinessSnapshot.role_family_key stores this string with no FK back to roles.id, so this
    format is the only link between a student's coverage history and the role it was measured
    against.
    """
    role = _role(db, "SDE")
    db.add(RoleSkillWeight(role_id=role.id, skill="DSA", weight=1.0, assessment_type="coding"))
    db.commit()

    context = resolve_role_context(db, _profile(db, target_role_id=role.id))

    assert context is not None
    assert context.role_family_key == f"role:{role.id}"
    assert context.role_source == "target_role"
    assert context.display_role_name == "SDE"
    assert context.is_estimate is False


def test_a_role_with_no_weights_still_resolves_with_the_same_key_and_empty_weights(db):
    """The `insufficient_data` case in M5.1 terms: a real role, honestly measurable against
    nothing. The context still resolves (so the role is named) and weights are empty (so no
    coverage number can be computed from it)."""
    role = _role(db, "Investment Banking", category="Business")

    context = resolve_role_context(db, _profile(db, target_role_id=role.id))

    assert context is not None
    assert context.role_family_key == f"role:{role.id}"
    assert context.weights == {}


# ------------------------------------------------------- career path precedence and its key


def test_career_path_key_comes_from_the_path_not_from_role_colon_id(db):
    """A primary Career Path wins over target_role_id, and contributes its OWN family key.

    Pinned because convergence binds ROLE_FAMILIES keys to canonical role ids: that binding
    must not start rewriting a live CareerPath row's persisted role_family_key.
    """
    role = _role(db, "Data Analyst", category="Data")
    db.add(RoleSkillWeight(role_id=role.id, skill="Excel", weight=0.7, assessment_type="tool"))
    db.commit()
    profile = _profile(db, target_role_id=role.id)
    db.add(
        CareerPath(
            profile_id=profile.id,
            role_family_key="sde",
            display_role_name="Software Engineer",
            is_primary=True,
            generated_via="catalog",
            role_overview={"core_skills": ["Problem Solving"], "tools": []},
        )
    )
    db.commit()

    context = resolve_role_context(db, profile)

    assert context is not None
    assert context.role_family_key == "sde"
    assert context.role_source == "career_path"
    assert context.display_role_name == "Software Engineer"
    # The legacy target role's own skill is absent: the two sources never merge.
    assert "Excel" not in context.weights


def test_non_primary_career_path_is_ignored_in_favour_of_the_target_role(db):
    role = _role(db, "SDE")
    db.add(RoleSkillWeight(role_id=role.id, skill="DSA", weight=1.0, assessment_type="coding"))
    db.commit()
    profile = _profile(db, target_role_id=role.id)
    db.add(
        CareerPath(
            profile_id=profile.id,
            role_family_key="custom:archived",
            display_role_name="Archived Role",
            is_primary=False,
            generated_via="ai_generated",
            role_overview={"core_skills": ["Something Else"], "tools": []},
        )
    )
    db.commit()

    context = resolve_role_context(db, profile)

    assert context is not None
    assert context.role_family_key == f"role:{role.id}"
    assert context.weights == {"DSA": 1.0}


@pytest.mark.parametrize(
    "generated_via, expected_is_estimate",
    [("catalog", False), ("ai_generated", True), ("fallback", True)],
)
def test_is_estimate_is_exactly_generated_via_not_catalog(db, generated_via, expected_is_estimate):
    """`is_estimate` is derived from generated_via alone. M5.1 adds confidence bands to role
    WEIGHTS, which is a different axis -- it must not start feeding this flag."""
    profile = _profile(db)
    db.add(
        CareerPath(
            profile_id=profile.id,
            role_family_key=f"custom:{generated_via}",
            display_role_name="Some Role",
            is_primary=True,
            generated_via=generated_via,
            role_overview={"core_skills": ["A Skill"], "tools": []},
        )
    )
    db.commit()

    context = resolve_role_context(db, profile)

    assert context is not None
    assert context.is_estimate is expected_is_estimate


# ------------------------------------------------------- free-text skill-name pass-through


def test_ai_generated_skill_names_pass_through_verbatim(db):
    """Unknown, unnormalised, free-text skill names survive resolution exactly as persisted.

    This is the guarantee that forbids a NOT NULL canonical_skill_id on the weight path: these
    strings come from GeneratedRoleOverview.core_skills (List[str], unconstrained), so the
    canonical vocabulary must be an alias lookup that falls back to the raw string.
    """
    profile = _profile(db)
    db.add(
        CareerPath(
            profile_id=profile.id,
            role_family_key="custom:prompt-engineer",
            display_role_name="Prompt Engineer",
            is_primary=True,
            generated_via="ai_generated",
            role_overview={
                "core_skills": ["Retrieval-Augmented Generation", "networks", "Networking"],
                "tools": ["LangChain / LlamaIndex"],
            },
        )
    )
    db.commit()

    context = resolve_role_context(db, profile)

    assert context is not None
    # Verbatim keys, including a casing variant and a synonym pair that M5.1's vocabulary
    # merges for CURATION purposes. Merging aliases must not collapse these persisted keys.
    assert context.weights == {
        "Retrieval-Augmented Generation": 1.0,
        "networks": 1.0,
        "Networking": 1.0,
        "LangChain / LlamaIndex": 0.6,
    }


def test_role_overview_core_skill_wins_over_the_same_name_as_a_tool(db):
    """setdefault() semantics: a name listed as both core skill and tool keeps the core weight.

    Pinned because the vocabulary work touches exactly this merge point.
    """
    profile = _profile(db)
    db.add(
        CareerPath(
            profile_id=profile.id,
            role_family_key="custom:overlap",
            display_role_name="Overlap Role",
            is_primary=True,
            generated_via="catalog",
            role_overview={"core_skills": ["Docker"], "tools": ["Docker"]},
        )
    )
    db.commit()

    context = resolve_role_context(db, profile)

    assert context is not None
    assert context.weights == {"Docker": 1.0}


# ------------------------------------------------- the two scales, pinned as a known defect


def test_the_same_skill_carries_a_different_weight_on_each_resolution_path(db):
    """M5.0 defect D-2, pinned rather than fixed.

    The identical skill name resolves to 1.0 through a Career Path (role_overview's
    _CORE_SKILL_WEIGHT) and to 0.7 through a legacy target role (its RoleSkillWeight row, on
    the seven-step scale). M5.1 is explicitly NOT permitted to change a live calculation, so
    this test exists to fail loudly if the divergence is "tidied up" without an owner decision.
    """
    role = _role(db, "DevOps Engineer")
    db.add(RoleSkillWeight(role_id=role.id, skill="Linux", weight=0.7, assessment_type="technical"))
    db.commit()

    target_only = _profile(db, target_role_id=role.id)
    via_target = resolve_role_context(db, target_only)

    path_profile = _profile(db, target_role_id=role.id, user_id=2)
    db.add(
        CareerPath(
            profile_id=path_profile.id,
            role_family_key="devops_engineer",
            display_role_name="DevOps / Cloud Engineer",
            is_primary=True,
            generated_via="catalog",
            role_overview={"core_skills": ["Linux"], "tools": []},
        )
    )
    db.commit()
    via_path = resolve_role_context(db, path_profile)

    assert via_target is not None and via_path is not None
    assert via_target.weights["Linux"] == 0.7
    assert via_path.weights["Linux"] == 1.0
    assert via_target.weights["Linux"] != via_path.weights["Linux"]
