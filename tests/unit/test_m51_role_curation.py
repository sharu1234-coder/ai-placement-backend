"""M5.1 Phase D curation, verified against the migrated database.

The curation's whole claim is that it invents nothing and changes nothing live. These tests
check that claim rather than restating it:

  * version 1 is still byte-identical to role_skill_weights afterwards,
  * no role's active_weight_version moved, so no reader sees version 2 yet,
  * and -- the invariant that shaped the whole pass -- every curated name is token-compatible
    with the name it replaced, so promoting a role cannot silently discard evidence a student
    already earned. Evidence is matched by token set, not by string equality
    (skill_matching.skill_present), so a rename like Networks -> Networking looks harmless and
    is not.
"""

import os
import uuid

import pytest
from alembic.config import Config
from sqlalchemy import text
from sqlalchemy.engine import make_url

from alembic import command
from app.core.config import settings
from app.services.skill_matching import tokens
from tests import db_safety

_TEST_DATABASE_URL = db_safety.resolve_test_database_url()

_BEFORE_CURATION = "e5082d64fa75"
_CURATION_REVISION = "f619bf75ab86"
_CURATED_VERSION = 2


@pytest.fixture()
def migration_target(tmp_path, monkeypatch):
    if _TEST_DATABASE_URL:
        base = make_url(_TEST_DATABASE_URL)
        name = f"m51_curation_test_{uuid.uuid4().hex[:8]}"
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
        url = f"sqlite:///{tmp_path / 'm51_curation.db'}"
        monkeypatch.setattr(settings, "database_url", url)
        yield url


def _alembic_config() -> Config:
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


@pytest.fixture()
def curated(migration_target):
    """Stops at the curation revision, not at `head`.

    Every assertion in this file is about what *curating* did, and several of them -- that no
    role was promoted, that version 1 came through untouched -- are true of that revision and
    are not meant to be claims about every revision that will ever follow it. Measuring them at
    `head` quietly turned them into exactly that, so M5.3's promotion revision (b7c2f9e41d83),
    whose entire purpose is to promote the thirteen curated roles, failed
    `test_curation_promotes_no_role` as though the promotion were a defect.

    Pinning changes no assertion. It makes each one measure the revision it is named after.
    """
    command.upgrade(_alembic_config(), _CURATION_REVISION)
    return migration_target


# ----------------------------------------------------------- nothing live is changed


def test_curation_promotes_no_role(curated):
    """Version 2 is inert. Promotion is a deliberate, per-role owner decision -- one UPDATE --
    not a side effect of curating."""
    assert _scalar(curated, "SELECT COUNT(*) FROM roles WHERE active_weight_version <> 1") == 0


def test_version_one_survives_curation_unchanged(curated):
    legacy = set(_rows(curated, "SELECT role_id, skill, weight, assessment_type FROM role_skill_weights"))
    version_one = set(
        _rows(
            curated,
            "SELECT role_id, skill_name, weight, assessment_type FROM role_skill_weight_sources WHERE version = 1",
        )
    )
    assert version_one == legacy
    assert len(version_one) == 63


def test_curation_changes_no_weight_value_for_an_already_weighted_role(curated):
    """This pass is about skill identity, not re-weighting. A changed number would be a new
    claim about a student's readiness, and nothing here has the evidence to make one."""
    mismatches = _rows(
        curated,
        "SELECT v1.role_id, v1.skill_name, v1.weight, v2.weight "
        "FROM role_skill_weight_sources v1 JOIN role_skill_weight_sources v2 "
        "  ON v2.role_id = v1.role_id AND v2.canonical_skill_id = v1.canonical_skill_id "
        "WHERE v1.version = 1 AND v2.version = 2 AND v1.weight <> v2.weight",
    )
    assert mismatches == []


# ---------------------------------------------------------- the token-compatibility rule


def test_every_curated_rename_keeps_earned_evidence_matchable(curated):
    """The invariant behind the whole curation pass.

    For each role/skill carried from version 1, the curated name's token set must be a superset
    or subset of the measured name's -- the exact condition skill_present uses. Anything else
    silently stops matching evidence a student has already earned.
    """
    pairs = _rows(
        curated,
        "SELECT v1.role_id, v1.skill_name, v2.skill_name "
        "FROM role_skill_weight_sources v1 JOIN role_skill_weight_sources v2 "
        "  ON v2.role_id = v1.role_id AND v2.canonical_skill_id = v1.canonical_skill_id "
        "WHERE v1.version = 1 AND v2.version = 2",
    )
    assert pairs, "version 2 should carry version 1's weights forward"

    for role_id, measured, curated_name in pairs:
        measured_tokens, curated_tokens = tokens(measured), tokens(curated_name)
        assert measured_tokens <= curated_tokens or curated_tokens <= measured_tokens, (
            f"role {role_id}: renaming {measured!r} to {curated_name!r} changes the token set "
            f"({sorted(measured_tokens)} vs {sorted(curated_tokens)}), which would stop matching "
            "evidence already earned under the measured name"
        )


def test_token_incompatible_names_are_kept_but_still_linked_to_their_canonical_skill(curated):
    """The schema's two-part answer: `skill_name` keeps measurement stable, while
    `canonical_skill_id` still makes curation coherent."""
    kept = {
        row[0]: row[1]
        for row in _rows(
            curated,
            "SELECT DISTINCT s.skill_name, v.canonical_name FROM role_skill_weight_sources s "
            "JOIN skill_vocabulary v ON v.id = s.canonical_skill_id "
            "WHERE s.version = 2 AND s.skill_name <> v.canonical_name",
        )
    }
    assert kept == {
        "DBMS": "Databases",
        "Networks": "Networking",
        "Security basics": "Security Fundamentals",
    }
    # And each one says why, so the next reader does not "fix" it.
    for name in kept:
        note = _scalar(
            curated,
            "SELECT evidence_notes FROM role_skill_weight_sources WHERE version = 2 AND skill_name = :name",
            {"name": name},
        )
        assert "Name kept as measured" in note


def test_the_token_safe_renames_are_applied(curated):
    """Case-only and subset renames are safe, so they are taken."""
    curated_names = {
        row[0]
        for row in _rows(
            curated, "SELECT DISTINCT skill_name FROM role_skill_weight_sources WHERE version = 2"
        )
    }
    assert "Cloud Platforms" in curated_names
    assert "Security Fundamentals" in curated_names
    # The pre-normalisation spellings are gone from version 2...
    assert "Cloud" not in curated_names
    assert "Cloud platforms" not in curated_names
    assert "Security fundamentals" not in curated_names
    # ...but still present in version 1, which is a historical record.
    v1_names = {
        row[0]
        for row in _rows(
            curated, "SELECT DISTINCT skill_name FROM role_skill_weight_sources WHERE version = 1"
        )
    }
    assert {"Cloud", "Cloud platforms", "Security fundamentals"} <= v1_names


# ------------------------------------------------------------------ what got curated


def test_exactly_the_thirteen_evidenced_roles_are_curated(curated):
    names = {
        row[0]
        for row in _rows(
            curated,
            "SELECT DISTINCT r.name FROM role_skill_weight_sources s JOIN roles r ON r.id = s.role_id "
            "WHERE s.version = 2",
        )
    }
    assert names == {
        # The eleven that already carried weights.
        "SDE",
        "Data Analyst",
        "Data Scientist",
        "Data Engineer",
        "Business Analyst",
        "ML Engineer",
        "Web Developer",
        "DevOps Engineer",
        "Cloud Engineer",
        "QA/Test Engineer",
        "Cybersecurity",
        # The two with a ROLE_FAMILIES definition but no weights.
        "UI/UX Designer",
        "HR Recruiter",
    }


def test_catalog_roles_use_the_existing_models_core_and_tool_weights(curated):
    """1.0 and 0.6 are skill_graph._CORE_SKILL_WEIGHT and _TOOL_WEIGHT, and both are steps on
    the established seven-point scale -- not a new judgement."""
    for role_name in ("UI/UX Designer", "HR Recruiter"):
        weights = {
            row[0]
            for row in _rows(
                curated,
                "SELECT DISTINCT s.weight FROM role_skill_weight_sources s JOIN roles r ON r.id = s.role_id "
                "WHERE s.version = 2 AND r.name = :name",
                {"name": role_name},
            )
        }
        assert weights <= {1.0, 0.6}, f"{role_name} used a weight outside the catalog's own two"


def test_every_curated_weight_is_on_the_seven_point_scale(curated):
    off_scale = _rows(
        curated,
        "SELECT DISTINCT weight FROM role_skill_weight_sources "
        "WHERE weight NOT IN (1.0, 0.9, 0.8, 0.7, 0.6, 0.5, 0.4)",
    )
    assert off_scale == []


def test_every_curated_row_records_its_provenance_and_confidence(curated):
    missing = _rows(
        curated,
        "SELECT id FROM role_skill_weight_sources WHERE version = 2 AND "
        "(source_ref IS NULL OR evidence_notes IS NULL OR confidence_band IS NULL)",
    )
    assert missing == []
    assert _scalar(
        curated, "SELECT COUNT(*) FROM role_skill_weight_sources WHERE version = 2 AND provenance <> 'curated'"
    ) == 0


def test_no_curated_weight_claims_high_confidence(curated):
    """Nothing in this product has that much evidence behind it yet."""
    assert _scalar(
        curated, "SELECT COUNT(*) FROM role_skill_weight_sources WHERE confidence_band = 'high'"
    ) == 0


def test_catalog_only_roles_are_honestly_marked_low_confidence(curated):
    for role_name in ("UI/UX Designer", "HR Recruiter"):
        bands = {
            row[0]
            for row in _rows(
                curated,
                "SELECT DISTINCT s.confidence_band FROM role_skill_weight_sources s "
                "JOIN roles r ON r.id = s.role_id WHERE s.version = 2 AND r.name = :name",
                {"name": role_name},
            )
        }
        assert bands == {"low"}


# ------------------------------------------------------- what deliberately did NOT happen


def test_unweightable_catalog_phrases_are_recorded_not_promoted(curated):
    """Product disjunctions and indefinite placeholders name no skill. They are written down as
    deprecated so the decision is auditable, and never become a requirement."""
    for phrase in ("FigJam or Miro", "A prototyping tool", "An HRIS platform"):
        row = _rows(
            curated,
            "SELECT status, notes FROM skill_vocabulary WHERE canonical_name = :name",
            {"name": phrase},
        )
        assert row, f"{phrase!r} should be recorded"
        assert row[0][0] == "deprecated"
        assert "NOT a weightable skill" in row[0][1]
        # And carries no weight on any role.
        assert _scalar(
            curated,
            "SELECT COUNT(*) FROM role_skill_weight_sources WHERE skill_name = :name",
            {"name": phrase},
        ) == 0


def test_roles_without_evidence_get_no_curated_weights(curated):
    """D-6's honest half: curate every genuine role, but never invent a weight. A role with no
    evidence has no version 2 and stays unmeasurable."""
    uncurated = _scalar(
        curated,
        "SELECT COUNT(*) FROM roles r WHERE r.status = 'active' AND NOT EXISTS "
        "(SELECT 1 FROM role_skill_weight_sources s WHERE s.role_id = r.id)",
    )
    # 67 active roles, 13 curated -> 54 remain honestly unmeasurable.
    assert uncurated == 54


def test_figma_is_weighted_once_at_the_core_skill_weight(curated):
    """ROLE_FAMILIES lists Figma as both a core skill and a tool. The core weight must win --
    the same setdefault semantics skill_graph already applies."""
    rows = _rows(
        curated,
        "SELECT s.weight FROM role_skill_weight_sources s JOIN roles r ON r.id = s.role_id "
        "WHERE s.version = 2 AND r.name = 'UI/UX Designer' AND s.skill_name = 'Figma'",
    )
    assert [row[0] for row in rows] == [1.0]


# --------------------------------------------------------------------------- round trip


def test_curation_rolls_back_without_touching_version_one(curated):
    config = _alembic_config()
    command.downgrade(config, _BEFORE_CURATION)

    assert _scalar(curated, "SELECT COUNT(*) FROM role_skill_weight_sources WHERE version = 2") == 0
    assert _scalar(curated, "SELECT COUNT(*) FROM role_skill_weight_sources WHERE version = 1") == 63
    assert _scalar(curated, "SELECT COUNT(*) FROM role_skill_weights") == 63

    command.upgrade(config, _CURATION_REVISION)
    assert _scalar(curated, "SELECT COUNT(*) FROM role_skill_weight_sources WHERE version = 2") == 81
