"""M5.1 reference-data services: role identity resolution, skill vocabulary, weight versioning.

Covers the behaviours the batch plan names as gates -- role identity mapping, skill alias and
normalization, weight versioning, and account isolation -- at the service layer, where the
migration tests cover them at the schema layer.
"""

import datetime

import pytest
from sqlalchemy import create_engine
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.database.base import Base
from app.models.career_strategy_target import CareerStrategyTarget
from app.models.profile import StudentProfile
from app.models.role import ROLE_STATUS_DEPRECATED, ROLE_STATUS_NOT_A_ROLE, Role
from app.models.role_skill_weight import RoleSkillWeight
from app.models.role_skill_weight_source import RoleSkillWeightSource
from app.models.skill import Skill
from app.models.skill_vocabulary import SkillAlias, SkillVocabulary
from app.services import role_identity, skill_graph, skill_vocabulary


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


def _role(db, name, **kwargs) -> Role:
    role = Role(name=name, category=kwargs.pop("category", "Engineering"), **kwargs)
    db.add(role)
    db.commit()
    db.refresh(role)
    return role


def _canonical_skill(db, key, name, assessment_type="technical", *, aliases=()) -> SkillVocabulary:
    entry = SkillVocabulary(
        key=key, canonical_name=name, assessment_type=assessment_type, provenance="seeded", status="active"
    )
    db.add(entry)
    db.commit()
    db.refresh(entry)
    for alias in (name, *aliases):
        db.add(
            SkillAlias(
                canonical_skill_id=entry.id,
                alias=alias,
                alias_folded=skill_vocabulary.fold_skill_name(alias),
                source="db_weight",
            )
        )
    db.commit()
    return entry


def _weight_row(db, role_id, canonical, weight, version, **kwargs) -> None:
    db.add(
        RoleSkillWeightSource(
            role_id=role_id,
            canonical_skill_id=canonical.id,
            skill_name=kwargs.pop("skill_name", canonical.canonical_name),
            assessment_type=canonical.assessment_type,
            weight=weight,
            version=version,
            provenance=kwargs.pop("provenance", "seeded"),
            observed_at=kwargs.pop("observed_at", datetime.date(2026, 8, 22)),
            confidence_band=kwargs.pop("confidence_band", "low"),
            **kwargs,
        )
    )
    db.commit()


# ------------------------------------------------------------------ role identity mapping


def test_a_deprecated_role_resolves_to_its_canonical_survivor(db):
    canonical = _role(db, "ML Engineer")
    duplicate = _role(db, "Machine Learning Engineer", status=ROLE_STATUS_DEPRECATED)
    duplicate.canonical_role_id = canonical.id
    db.commit()

    assert role_identity.canonical_role(db, duplicate).id == canonical.id
    assert role_identity.canonical_role_by_id(db, duplicate.id).name == "ML Engineer"


def test_a_canonical_role_resolves_to_itself(db):
    role = _role(db, "SDE")
    assert role_identity.canonical_role(db, role).id == role.id


def test_an_unknown_role_id_resolves_to_none(db):
    assert role_identity.canonical_role_by_id(db, 4242) is None


def test_family_keys_resolve_to_canonical_roles(db):
    canonical = _role(db, "ML Engineer", family_key="ml_engineer")

    assert role_identity.role_for_family_key(db, "ml_engineer").id == canonical.id
    # A custom:/AI-assisted key has no catalog entry by construction.
    assert role_identity.role_for_family_key(db, "custom:prompt-engineer") is None
    assert role_identity.role_for_family_key(db, "") is None


def test_a_family_key_bound_to_a_deprecated_role_still_reaches_the_survivor(db):
    canonical = _role(db, "QA/Test Engineer")
    duplicate = _role(db, "QA Engineer", status=ROLE_STATUS_DEPRECATED, family_key="qa_engineer")
    duplicate.canonical_role_id = canonical.id
    db.commit()

    assert role_identity.role_for_family_key(db, "qa_engineer").name == "QA/Test Engineer"


def test_only_active_roles_are_selectable(db):
    active = _role(db, "SDE")
    _role(db, "Consulting", category="Business", status=ROLE_STATUS_NOT_A_ROLE)
    deprecated = _role(db, "Software Developer", status=ROLE_STATUS_DEPRECATED)
    deprecated.canonical_role_id = active.id
    db.commit()

    assert [role.name for role in role_identity.selectable_roles(db)] == ["SDE"]
    assert [role.name for role in role_identity.deprecated_roles(db)] == ["Software Developer"]


def test_redirect_chains_are_rejected(db):
    first = _role(db, "Role A")
    second = _role(db, "Role B")
    third = _role(db, "Role C")
    second.canonical_role_id = third.id
    first.canonical_role_id = second.id
    db.commit()

    with pytest.raises(ValueError, match="chains are not supported"):
        role_identity.assert_no_redirect_chains(db)


def test_a_self_redirect_is_rejected(db):
    role = _role(db, "Role A")
    role.canonical_role_id = role.id
    db.commit()

    with pytest.raises(ValueError, match="redirects to itself"):
        role_identity.assert_no_redirect_chains(db)
    # ...but the read path still terminates rather than looping.
    assert role_identity.canonical_role(db, role).id == role.id


def test_redirecting_two_targets_to_one_role_does_not_violate_the_target_uniqueness(db):
    """The hazard that rules out rewriting role ids.

    career_strategy_targets carries UniqueConstraint(profile_id, role_id). A profile that
    targets both a duplicate and its survivor would break that constraint the moment a merge
    rewrote the duplicate's role_id. Because convergence redirects at read time instead, both
    rows coexist untouched and resolve to the same canonical role.
    """
    canonical = _role(db, "ML Engineer")
    duplicate = _role(db, "Machine Learning Engineer", status=ROLE_STATUS_DEPRECATED)
    duplicate.canonical_role_id = canonical.id
    profile = StudentProfile(user_id=1)
    db.add(profile)
    db.commit()
    db.refresh(profile)

    db.add_all(
        [
            CareerStrategyTarget(profile_id=profile.id, role_id=canonical.id, position=0),
            CareerStrategyTarget(profile_id=profile.id, role_id=duplicate.id, position=1),
        ]
    )
    db.commit()

    targets = db.query(CareerStrategyTarget).filter(CareerStrategyTarget.profile_id == profile.id).all()
    assert len(targets) == 2
    resolved = {role_identity.canonical_role_by_id(db, target.role_id).id for target in targets}
    assert resolved == {canonical.id}


def test_a_not_a_role_entry_is_never_measurable(db):
    role = _role(db, "Consulting", category="Business", status=ROLE_STATUS_NOT_A_ROLE)
    canonical = _canonical_skill(db, "sql", "SQL", "sql")
    # Even with a weight attached, the classification wins.
    _weight_row(db, role.id, canonical, 0.7, version=1)

    assert role_identity.is_measurable(db, role) is False


def test_a_role_with_no_weights_is_not_measurable(db):
    assert role_identity.is_measurable(db, _role(db, "Investment Banking", category="Business")) is False


# ----------------------------------------------------------- skill alias and normalization


def test_folding_collapses_case_and_whitespace(db):
    assert skill_vocabulary.fold_skill_name("  Machine   Learning  ") == "machine learning"
    assert skill_vocabulary.fold_skill_name("NETWORKS") == skill_vocabulary.fold_skill_name("networks")


def test_an_alias_resolves_to_its_canonical_skill(db):
    _canonical_skill(db, "networking", "Networking", aliases=("Networks",))

    assert skill_vocabulary.resolve(db, "Networks").canonical_name == "Networking"
    # Case and spacing are not significant.
    assert skill_vocabulary.resolve(db, "  networks ").canonical_name == "Networking"


def test_an_unknown_skill_resolves_to_none_and_passes_through_by_name(db):
    """The non-destructive guarantee. Unknown is an ordinary answer, never an error, because
    GeneratedRoleOverview.core_skills is unconstrained model output."""
    _canonical_skill(db, "networking", "Networking", aliases=("Networks",))

    assert skill_vocabulary.resolve(db, "Retrieval-Augmented Generation") is None
    assert skill_vocabulary.canonical_name_for(db, "Retrieval-Augmented Generation") == (
        "Retrieval-Augmented Generation"
    )
    assert skill_vocabulary.canonical_name_for(db, "Networks") == "Networking"


def test_resolve_many_keys_results_by_the_callers_own_strings(db):
    _canonical_skill(db, "networking", "Networking", aliases=("Networks",))
    _canonical_skill(db, "python", "Python", "coding")

    resolved = skill_vocabulary.resolve_many(db, ["Networks", "Python", "LangChain", "  python  "])

    assert resolved["Networks"].canonical_name == "Networking"
    assert resolved["Python"].canonical_name == "Python"
    assert resolved["  python  "].canonical_name == "Python"
    assert resolved["LangChain"] is None


def test_resolve_many_tolerates_empty_input(db):
    assert skill_vocabulary.resolve_many(db, []) == {}
    assert skill_vocabulary.resolve_many(db, ["", "   "]) == {}
    assert skill_vocabulary.resolve(db, "") is None


def test_aliases_are_listed_for_audit(db):
    canonical = _canonical_skill(db, "cloud_platforms", "Cloud Platforms", aliases=("Cloud",))

    assert skill_vocabulary.aliases_for(db, canonical.id) == ["Cloud", "Cloud Platforms"]


def test_two_spellings_differing_only_by_case_cannot_both_be_aliases(db):
    """uq_skill_alias_folded puts the dedup guarantee in the database rather than in whichever
    caller normalises first. This is why the seed inserts only the spellings actually observed
    in the weight data: "Cloud platforms" and "Cloud Platforms" are one alias, not two."""
    canonical = _canonical_skill(db, "cloud_platforms", "Cloud Platforms")

    db.add(
        SkillAlias(
            canonical_skill_id=canonical.id,
            alias="Cloud platforms",
            alias_folded=skill_vocabulary.fold_skill_name("Cloud platforms"),
            source="db_weight",
        )
    )
    with pytest.raises(IntegrityError):
        db.commit()
    db.rollback()


# --------------------------------------------------------------------- weight versioning


def test_the_active_version_supplies_the_weights(db):
    role = _role(db, "SDE")
    dsa = _canonical_skill(db, "dsa", "DSA", "coding")
    _weight_row(db, role.id, dsa, 1.0, version=1)

    assert skill_graph.get_versioned_role_skill_weights(db, role.id) == {"DSA": 1.0}


def test_a_curated_version_is_inert_until_the_role_is_promoted(db):
    """Curation lands as version 2 and changes nothing until an owner raises the role's active
    version -- one role at a time, and a bad curation rolls back with a single UPDATE."""
    role = _role(db, "SDE")
    dsa = _canonical_skill(db, "dsa", "DSA", "coding")
    _weight_row(db, role.id, dsa, 1.0, version=1)
    _weight_row(db, role.id, dsa, 0.8, version=2, provenance="curated", confidence_band="medium")

    assert skill_graph.get_versioned_role_skill_weights(db, role.id) == {"DSA": 1.0}

    role.active_weight_version = 2
    db.commit()
    assert skill_graph.get_versioned_role_skill_weights(db, role.id) == {"DSA": 0.8}

    role.active_weight_version = 1
    db.commit()
    assert skill_graph.get_versioned_role_skill_weights(db, role.id) == {"DSA": 1.0}


def test_an_uncurated_active_version_falls_back_to_the_legacy_table(db):
    """Reporting the weights that do exist beats reporting none -- this covers a database
    migrated before the backfill, and a role pointed at a version nobody curated."""
    role = _role(db, "SDE")
    db.add(RoleSkillWeight(role_id=role.id, skill="DSA", weight=1.0, assessment_type="coding"))
    role.active_weight_version = 7
    db.commit()

    assert skill_graph.get_versioned_role_skill_weights(db, role.id) == {"DSA": 1.0}


def test_an_unknown_role_has_no_versioned_weights(db):
    assert skill_graph.get_versioned_role_skill_weights(db, 4242) == {}


def test_a_version_keeps_the_skill_name_it_recorded_after_a_canonical_rename(db):
    """A version records what was asserted when it was asserted. Renaming the canonical skill
    must not retroactively change the keys an older version produces."""
    role = _role(db, "Cybersecurity", category="Security")
    networking = _canonical_skill(db, "networking", "Networking", aliases=("Networks",))
    _weight_row(db, role.id, networking, 0.7, version=1, skill_name="Networks")

    assert skill_graph.get_versioned_role_skill_weights(db, role.id) == {"Networks": 0.7}

    networking.canonical_name = "Computer Networking"
    db.commit()

    assert skill_graph.get_versioned_role_skill_weights(db, role.id) == {"Networks": 0.7}


def test_the_legacy_reader_is_untouched_by_versioning(db):
    """Every current caller still reads role_skill_weights, so no live calculation moves."""
    role = _role(db, "SDE")
    db.add(RoleSkillWeight(role_id=role.id, skill="DSA", weight=1.0, assessment_type="coding"))
    db.commit()
    dsa = _canonical_skill(db, "dsa", "DSA", "coding")
    _weight_row(db, role.id, dsa, 0.4, version=1)

    # The versioned reader sees the new table; the legacy reader still sees the old one.
    assert skill_graph.get_versioned_role_skill_weights(db, role.id) == {"DSA": 0.4}
    assert skill_graph.get_role_skill_weights_by_role_id(db, role.id) == {"DSA": 1.0}


# ------------------------------------------------------------------------ account isolation


def test_a_canonical_skill_reference_creates_no_cross_profile_read_path(db):
    """profile_id stays the sole ownership column. The canonical reference points at a shared
    read-only dictionary row, so two students resolving the same skill learn nothing about
    each other."""
    canonical = _canonical_skill(db, "python", "Python", "coding")
    first = StudentProfile(user_id=1)
    second = StudentProfile(user_id=2)
    db.add_all([first, second])
    db.commit()
    db.refresh(first)
    db.refresh(second)

    db.add_all(
        [
            Skill(profile_id=first.id, name="Python", canonical_skill_id=canonical.id),
            Skill(profile_id=second.id, name="python", canonical_skill_id=canonical.id),
        ]
    )
    db.commit()

    owned = db.query(Skill).filter(Skill.profile_id == first.id).all()
    assert [skill.profile_id for skill in owned] == [first.id]
    assert len(db.query(Skill).filter(Skill.canonical_skill_id == canonical.id).all()) == 2


def test_a_profile_skill_the_vocabulary_does_not_know_is_still_storable(db):
    profile = StudentProfile(user_id=1)
    db.add(profile)
    db.commit()
    db.refresh(profile)

    db.add(Skill(profile_id=profile.id, name="Retrieval-Augmented Generation", canonical_skill_id=None))
    db.commit()

    stored = db.query(Skill).filter(Skill.profile_id == profile.id).one()
    assert stored.name == "Retrieval-Augmented Generation"
    assert stored.canonical_skill_id is None
