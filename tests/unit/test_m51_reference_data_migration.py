"""The M5.1 reference-data migrations, run rather than read.

Same reasoning as the sibling migration tests: every other test builds its schema with
`Base.metadata.create_all`, which reads the models and would pass just as happily if these
migrations were empty. Production is built by Alembic alone.

What matters here is narrower than "do the tables appear":

  * version 1 must be a byte-faithful copy of the existing 63 weights, and
    `role_skill_weights` must come through completely untouched. If curation ever drifted into
    that table it would be destroyed by a downgrade past 6043737942f3, whose `downgrade()`
    deletes every row in it rather than only the rows it inserted.
  * convergence must deprecate and redirect without reassigning a single role id, because
    `ReadinessSnapshot.role_family_key` holds `role:{id}` as a plain string with no foreign key
    to carry a renumbering.
  * the uniqueness migration must refuse to run, with a readable message, rather than raise an
    opaque IntegrityError, when the data it asserts about is not true.
"""

import os
import uuid

import pytest
from alembic.config import Config
from sqlalchemy import inspect, text
from sqlalchemy.engine import make_url

from alembic import command
from app.core.config import settings
from tests import db_safety

_TEST_DATABASE_URL = db_safety.resolve_test_database_url()

_BEFORE_M51 = "6f21b3f26124"
_IDENTITY_REVISION = "a1c4e9f20b31"
_VOCABULARY_REVISION = "b2d5fa31c742"
_SOURCES_REVISION = "c3e60b42d853"
_CONVERGENCE_REVISION = "d4f71c53e964"
_UNIQUENESS_REVISION = "e5082d64fa75"


@pytest.fixture()
def migration_target(tmp_path, monkeypatch):
    """A throwaway database this test owns -- it runs downgrades, which would wreck the suite's
    shared one. Mirrors the fixture in the sibling migration tests."""
    if _TEST_DATABASE_URL:
        base = make_url(_TEST_DATABASE_URL)
        name = f"m51_reference_data_test_{uuid.uuid4().hex[:8]}"
        admin = db_safety.make_engine(base.set(database="postgres"), isolation_level="AUTOCOMMIT")
        with admin.connect() as connection:
            connection.execute(text(f'CREATE DATABASE "{name}"'))
        url = db_safety.hidden(base.set(database=name).render_as_string(hide_password=False))
        monkeypatch.setattr(settings, "database_url", url)
        try:
            yield url
        finally:
            db_safety.drop_temp_database(admin, name)
    else:
        url = f"sqlite:///{tmp_path / 'm51_reference_data.db'}"
        monkeypatch.setattr(settings, "database_url", url)
        yield url


def _alembic_config() -> Config:
    """Programmatic, never Config("alembic.ini") -- see the sibling tests for why."""
    root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    config = Config()
    config.set_main_option("script_location", os.path.join(root, "alembic"))
    return config


def _rows(url: str, sql: str, params=None):
    engine = db_safety.make_engine(url)
    try:
        with engine.connect() as connection:
            return connection.execute(text(sql), params or {}).fetchall()
    finally:
        engine.dispose()


def _scalar(url: str, sql: str, params=None):
    rows = _rows(url, sql, params)
    return rows[0][0] if rows else None


def _tables(url: str):
    engine = db_safety.make_engine(url)
    try:
        return set(inspect(engine).get_table_names())
    finally:
        engine.dispose()


def _columns(url: str, table: str) -> dict:
    engine = db_safety.make_engine(url)
    try:
        return {c["name"]: c for c in inspect(engine).get_columns(table)}
    finally:
        engine.dispose()


# ------------------------------------------------------------------ role identity metadata


def test_identity_columns_are_additive_and_defaulted(migration_target):
    command.upgrade(_alembic_config(), _IDENTITY_REVISION)

    columns = _columns(migration_target, "roles")
    # The original four survive untouched.
    for original in ("id", "name", "category", "description"):
        assert original in columns
    assert columns["status"]["nullable"] is False
    assert columns["active_weight_version"]["nullable"] is False
    # Nullable: most roles have no canonical target and no Career Path family.
    assert columns["canonical_role_id"]["nullable"] is True
    assert columns["family_key"]["nullable"] is True

    # Every pre-existing row got a value without anyone writing one.
    assert _scalar(migration_target, "SELECT COUNT(*) FROM roles WHERE status <> 'active'") == 0
    assert _scalar(migration_target, "SELECT COUNT(*) FROM roles WHERE active_weight_version <> 1") == 0


# ------------------------------------------------------------------- the skill vocabulary


def test_vocabulary_seeds_every_observed_weight_skill(migration_target):
    """Each of the skill strings in role_skill_weights must resolve through an alias. An
    unresolvable one would force the version-1 backfill to invent a canonical entry."""
    command.upgrade(_alembic_config(), _VOCABULARY_REVISION)

    unresolved = _rows(
        migration_target,
        "SELECT DISTINCT w.skill FROM role_skill_weights w "
        "WHERE LOWER(TRIM(w.skill)) NOT IN (SELECT alias_folded FROM skill_aliases)",
    )
    assert unresolved == [], f"skills with no alias: {[row[0] for row in unresolved]}"


def test_the_four_synonym_merges_are_applied(migration_target):
    command.upgrade(_alembic_config(), _VOCABULARY_REVISION)

    def canonical_of(alias: str) -> str:
        return _scalar(
            migration_target,
            "SELECT v.canonical_name FROM skill_vocabulary v JOIN skill_aliases a "
            "ON a.canonical_skill_id = v.id WHERE a.alias_folded = :folded",
            {"folded": alias.casefold()},
        )

    assert canonical_of("Networks") == canonical_of("Networking") == "Networking"
    assert canonical_of("Cloud") == canonical_of("Cloud platforms") == "Cloud Platforms"
    assert canonical_of("DBMS") == canonical_of("Databases") == "Databases"
    assert canonical_of("Security basics") == canonical_of("Security fundamentals") == "Security Fundamentals"


def test_look_alike_skills_are_not_merged(migration_target):
    """The instruction was explicit: do not merge skills merely because their names look
    similar. These two pairs are each weighted on different roles for different reasons."""
    command.upgrade(_alembic_config(), _VOCABULARY_REVISION)

    def canonical_of(alias: str) -> str:
        return _scalar(
            migration_target,
            "SELECT v.key FROM skill_vocabulary v JOIN skill_aliases a "
            "ON a.canonical_skill_id = v.id WHERE a.alias_folded = :folded",
            {"folded": alias.casefold()},
        )

    assert canonical_of("Machine Learning") != canonical_of("ML systems")
    assert canonical_of("Statistics") != canonical_of("Probability")


def test_profile_skill_canonical_reference_is_nullable(migration_target):
    """A student may hold a skill the vocabulary has never seen."""
    command.upgrade(_alembic_config(), _VOCABULARY_REVISION)

    assert _columns(migration_target, "skills")["canonical_skill_id"]["nullable"] is True


# -------------------------------------------------------------------- version 1 fidelity


def test_version_one_is_a_faithful_copy_of_the_existing_weights(migration_target):
    command.upgrade(_alembic_config(), _SOURCES_REVISION)

    legacy = set(
        _rows(migration_target, "SELECT role_id, skill, weight, assessment_type FROM role_skill_weights")
    )
    version_one = set(
        _rows(
            migration_target,
            "SELECT role_id, skill_name, weight, assessment_type FROM role_skill_weight_sources "
            "WHERE version = 1",
        )
    )
    assert legacy, "the seed migrations should have produced weights to copy"
    assert version_one == legacy
    assert _scalar(migration_target, "SELECT COUNT(*) FROM role_skill_weight_sources WHERE provenance <> 'seeded'") == 0


def test_version_one_records_the_seed_authors_own_confidence(migration_target):
    """6043737942f3 states that SDE / Data Analyst / Data Scientist / Data Engineer came from
    PROJECT_HANDOFF.md section 5, and that the remaining roles are "a reasonable first pass".
    Those are the bands, and they are not flattered upward."""
    command.upgrade(_alembic_config(), _SOURCES_REVISION)

    documented = _rows(
        migration_target,
        "SELECT DISTINCT s.confidence_band FROM role_skill_weight_sources s JOIN roles r ON r.id = s.role_id "
        "WHERE r.name IN ('SDE', 'Data Analyst', 'Data Scientist', 'Data Engineer')",
    )
    first_pass = _rows(
        migration_target,
        "SELECT DISTINCT s.confidence_band FROM role_skill_weight_sources s JOIN roles r ON r.id = s.role_id "
        "WHERE r.name NOT IN ('SDE', 'Data Analyst', 'Data Scientist', 'Data Engineer')",
    )
    assert [row[0] for row in documented] == ["medium"]
    assert [row[0] for row in first_pass] == ["low"]
    # Nothing claims high confidence: no weight in this product has that much evidence yet.
    assert _scalar(
        migration_target, "SELECT COUNT(*) FROM role_skill_weight_sources WHERE confidence_band = 'high'"
    ) == 0


def test_no_weight_is_marked_derived(migration_target):
    """`derived` is reserved for a future milestone. No job provider is enabled and no listing
    corpus exists, so a derived weight here would be fabricated."""
    command.upgrade(_alembic_config(), "head")

    assert _scalar(
        migration_target, "SELECT COUNT(*) FROM role_skill_weight_sources WHERE provenance = 'derived'"
    ) == 0


# ---------------------------------------------------------------------------- convergence


def test_convergence_reassigns_no_role_id_and_deletes_no_row(migration_target):
    """The central safety property. Role ids and names are captured before convergence and
    compared after: every id must still name exactly the same role."""
    config = _alembic_config()
    command.upgrade(config, _SOURCES_REVISION)
    before = dict(_rows(migration_target, "SELECT id, name FROM roles"))

    command.upgrade(config, _CONVERGENCE_REVISION)
    after = dict(_rows(migration_target, "SELECT id, name FROM roles"))

    for role_id, name in before.items():
        assert role_id in after, f"role id {role_id} ({name!r}) disappeared"
        assert after[role_id] == name, f"role id {role_id} changed from {name!r} to {after[role_id]!r}"


def test_convergence_deprecates_duplicates_and_redirects_them(migration_target):
    command.upgrade(_alembic_config(), _CONVERGENCE_REVISION)

    redirects = {
        row[0]: row[1]
        for row in _rows(
            migration_target,
            "SELECT d.name, c.name FROM roles d JOIN roles c ON c.id = d.canonical_role_id "
            "WHERE d.status = 'deprecated'",
        )
    }
    assert redirects == {
        "Software Developer": "SDE",
        "Machine Learning Engineer": "ML Engineer",
        "Security Engineer": "Cyber Security Engineer",
        "QA Engineer": "QA/Test Engineer",
        "Test Engineer": "QA/Test Engineer",
    }


def test_convergence_discards_no_curated_weights(migration_target):
    """Every deprecated role was verified to hold zero weights, so no merge loses content."""
    command.upgrade(_alembic_config(), _CONVERGENCE_REVISION)

    orphaned = _rows(
        migration_target,
        "SELECT r.name, COUNT(w.id) FROM roles r JOIN role_skill_weights w ON w.role_id = r.id "
        "WHERE r.status = 'deprecated' GROUP BY r.name",
    )
    assert orphaned == []


def test_categories_and_industries_are_demoted_but_retained(migration_target):
    command.upgrade(_alembic_config(), _CONVERGENCE_REVISION)

    demoted = {row[0] for row in _rows(migration_target, "SELECT name FROM roles WHERE status = 'not_a_role'")}
    assert demoted == {"Core Engineering", "Consulting", "Finance", "Investment Banking"}
    # Retained as rows: a profile may already point at one of them.
    assert _scalar(migration_target, "SELECT COUNT(*) FROM roles WHERE name = 'Core Engineering'") == 1


def test_the_core_engineering_category_value_is_left_in_use(migration_target):
    """D-13: the *role* named Core Engineering is demoted; the *category* of the same name is
    still used by fifteen roles and is not touched. Demoting a mis-seeded row and deleting a
    category value in active use are different operations."""
    command.upgrade(_alembic_config(), _CONVERGENCE_REVISION)

    assert _scalar(migration_target, "SELECT COUNT(*) FROM roles WHERE category = 'Core Engineering'") > 1


def test_every_role_family_binds_to_exactly_one_role(migration_target):
    command.upgrade(_alembic_config(), _CONVERGENCE_REVISION)

    bindings = {
        row[0]: row[1]
        for row in _rows(migration_target, "SELECT family_key, name FROM roles WHERE family_key IS NOT NULL")
    }
    assert bindings == {
        "sde": "SDE",
        "data_analyst": "Data Analyst",
        "data_scientist": "Data Scientist",
        "ml_engineer": "ML Engineer",
        "ui_ux_designer": "UI/UX Designer",
        "business_analyst": "Business Analyst",
        # D-8: DevOps Engineer, with Cloud Engineer left as its own role.
        "devops_engineer": "DevOps Engineer",
        # D-9: a new row, because HR Analyst is a different job.
        "hr_recruiter": "HR Recruiter",
    }


def test_cloud_engineer_and_cybersecurity_stay_separate_active_roles(migration_target):
    """D-8 and D-14. Cloud Engineer keeps its own five weights rather than being folded into
    the devops family, and Cybersecurity stays canonical because it holds the only security
    weights in the taxonomy."""
    command.upgrade(_alembic_config(), _CONVERGENCE_REVISION)

    for name in ("Cloud Engineer", "Cybersecurity"):
        status, canonical = _rows(
            migration_target, "SELECT status, canonical_role_id FROM roles WHERE name = :name", {"name": name}
        )[0]
        assert status == "active", f"{name} should remain active"
        assert canonical is None, f"{name} should not redirect anywhere"
        assert _scalar(
            migration_target,
            "SELECT COUNT(*) FROM role_skill_weights w JOIN roles r ON r.id = w.role_id WHERE r.name = :name",
            {"name": name},
        ) > 0


def test_language_specialisations_stay_selectable(migration_target):
    """D-10: Java / Python / C++ Developer are kept as separate selectable roles."""
    command.upgrade(_alembic_config(), _CONVERGENCE_REVISION)

    for name in ("Java Developer", "Python Developer", "C++ Developer"):
        assert (
            _scalar(migration_target, "SELECT status FROM roles WHERE name = :name", {"name": name}) == "active"
        )


# ------------------------------------------------------------------------------ uniqueness


def test_uniqueness_migration_rejects_duplicate_weights_with_a_readable_message(migration_target):
    """The one migration in this sequence that can legitimately fail. It must name the rows."""
    config = _alembic_config()
    command.upgrade(config, _CONVERGENCE_REVISION)

    engine = db_safety.make_engine(migration_target)
    try:
        with engine.begin() as connection:
            role_id = connection.execute(text("SELECT id FROM roles WHERE name = 'SDE'")).scalar_one()
            connection.execute(
                text(
                    "INSERT INTO role_skill_weights (role_id, skill, weight, assessment_type) "
                    "VALUES (:role_id, 'DSA', 0.4, 'coding')"
                ),
                {"role_id": role_id},
            )
    finally:
        engine.dispose()

    with pytest.raises(RuntimeError) as excinfo:
        command.upgrade(config, _UNIQUENESS_REVISION)

    message = str(excinfo.value)
    assert "DSA" in message
    assert "Nothing has been changed" in message


# ---------------------------------------------------------------------------- round trip


def test_the_migrations_round_trip(migration_target):
    """A downgrade that leaves something behind fails only on the next upgrade, which in
    practice means during a rollback."""
    config = _alembic_config()
    command.upgrade(config, "head")
    command.downgrade(config, _BEFORE_M51)

    rolled_back = _tables(migration_target)
    assert "skill_vocabulary" not in rolled_back
    assert "skill_aliases" not in rolled_back
    assert "role_skill_weight_sources" not in rolled_back
    assert set(_columns(migration_target, "roles")) == {"id", "name", "category", "description"}
    assert "canonical_skill_id" not in _columns(migration_target, "skills")
    # The weights themselves are never the thing that gets rolled back.
    assert _scalar(migration_target, "SELECT COUNT(*) FROM role_skill_weights") == 63

    command.upgrade(config, "head")
    assert _scalar(migration_target, "SELECT COUNT(*) FROM role_skill_weight_sources WHERE version = 1") == 63


def test_the_migrations_produce_the_schema_the_models_declare(migration_target):
    """Guards against the migrations and the models drifting apart, since everywhere else the
    schema comes from the models and the two are never compared."""
    from app.models.role import Role
    from app.models.role_skill_weight_source import RoleSkillWeightSource
    from app.models.skill_vocabulary import SkillAlias, SkillVocabulary

    command.upgrade(_alembic_config(), "head")

    for model in (Role, SkillVocabulary, SkillAlias, RoleSkillWeightSource):
        migrated = _columns(migration_target, model.__tablename__)
        for column in model.__table__.columns:
            if column.primary_key:
                continue
            assert column.name in migrated, (
                f"{model.__tablename__}: model declares {column.name}, the migration does not create it"
            )
            assert migrated[column.name]["nullable"] == column.nullable, (
                f"{model.__tablename__}.{column.name}: model says nullable={column.nullable}, "
                f"migration produced nullable={migrated[column.name]['nullable']}"
            )
