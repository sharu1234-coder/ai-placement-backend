"""The M5.3 weight-promotion migration, run rather than read.

Same reasoning as the sibling migration tests: every other test builds its schema with
`Base.metadata.create_all`, which would pass just as happily if this revision were empty.

What matters here:

  * the defect is real before the revision runs -- every role reads version 1 while a curated
    version 2 sits in the same database, which is the state M5.1 left behind;
  * promotion moves no weight. Not a row, not a value. The only column this revision is allowed
    to touch is `roles.active_weight_version`;
  * the two roles curated only at version 2 become measurable, which is the student-visible
    point of the change;
  * `downgrade` returns every role to version 1, so a revision that promoted the wrong thing is
    a single `alembic downgrade` away from harmless -- and the curated rows survive it, because
    nothing here deletes them.
"""

import os
import uuid

import pytest
from alembic.config import Config
from sqlalchemy import text
from sqlalchemy.engine import make_url

from alembic import command
from app.core.config import settings
from tests import db_safety

_TEST_DATABASE_URL = db_safety.resolve_test_database_url()

_UNIQUENESS_REVISION = "e5082d64fa75"
_CURATION_REVISION = "f619bf75ab86"
_CATALOGUE_REVISION = "a7d1e4b96c25"
_PROMOTION_REVISION = "b7c2f9e41d83"

#: Curated at version 2 by M5.1 Phase D.
_CURATED_ROLE_IDS = (1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 32, 76)
#: Of those, the two that have no version 1 at all -- they were unmeasurable before this ran.
_ROLES_WITHOUT_V1 = (32, 76)


@pytest.fixture()
def migration_target(tmp_path, monkeypatch):
    """A throwaway database this test owns -- it runs downgrades, which would wreck the suite's
    shared one. Mirrors the fixture in the sibling migration tests."""
    if _TEST_DATABASE_URL:
        base = make_url(_TEST_DATABASE_URL)
        name = f"m53_promotion_test_{uuid.uuid4().hex[:8]}"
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
        url = f"sqlite:///{tmp_path / 'm53_promotion.db'}"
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


def _versions(url: str) -> dict:
    return {row[0]: row[1] for row in _rows(url, "SELECT id, active_weight_version FROM roles")}


def _weight_fingerprint(url: str) -> list:
    """Every weight row, in a stable order. Any insert, delete or value change moves this."""
    return _rows(
        url,
        "SELECT role_id, version, skill_name, weight, provenance, confidence_band "
        "FROM role_skill_weight_sources ORDER BY role_id, version, skill_name",
    )


def _legacy_fingerprint(url: str) -> list:
    return _rows(
        url,
        "SELECT role_id, skill, weight, assessment_type FROM role_skill_weights "
        "ORDER BY role_id, skill",
    )


class TestTheDefectIsRealBeforeTheFix:
    def test_curated_version_two_exists_but_no_role_reads_it(self, migration_target):
        command.upgrade(_alembic_config(), _CATALOGUE_REVISION)

        versions = _versions(migration_target)
        curated = {
            row[0]
            for row in _rows(
                migration_target,
                "SELECT DISTINCT role_id FROM role_skill_weight_sources WHERE version = 2",
            )
        }

        assert curated == set(_CURATED_ROLE_IDS)
        # The whole point: thirteen roles have curated content and not one of them is reading it.
        assert set(versions.values()) == {1}

    def test_the_two_version_two_only_roles_have_nothing_to_measure_with(self, migration_target):
        command.upgrade(_alembic_config(), _CATALOGUE_REVISION)

        for role_id in _ROLES_WITHOUT_V1:
            at_v1 = _rows(
                migration_target,
                "SELECT COUNT(*) FROM role_skill_weight_sources WHERE role_id = :r AND version = 1",
                {"r": role_id},
            )[0][0]
            legacy = _rows(
                migration_target,
                "SELECT COUNT(*) FROM role_skill_weights WHERE role_id = :r",
                {"r": role_id},
            )[0][0]
            assert at_v1 == 0
            assert legacy == 0


class TestPromotion:
    def test_exactly_the_curated_roles_are_promoted(self, migration_target):
        command.upgrade(_alembic_config(), _PROMOTION_REVISION)

        versions = _versions(migration_target)

        for role_id in _CURATED_ROLE_IDS:
            assert versions[role_id] == 2, f"role {role_id} should read version 2"
        for role_id, version in versions.items():
            if role_id not in _CURATED_ROLE_IDS:
                assert version == 1, f"role {role_id} has no curation and must stay at version 1"

    def test_promotion_moves_no_weight_row_in_either_table(self, migration_target):
        command.upgrade(_alembic_config(), _CATALOGUE_REVISION)
        before_sources = _weight_fingerprint(migration_target)
        before_legacy = _legacy_fingerprint(migration_target)

        command.upgrade(_alembic_config(), _PROMOTION_REVISION)

        assert _weight_fingerprint(migration_target) == before_sources
        assert _legacy_fingerprint(migration_target) == before_legacy

    def test_version_two_carries_the_same_weights_as_version_one(self, migration_target):
        """Pins the claim the revision's own docstring makes, so promotion cannot silently
        start changing what a student is measured against."""
        command.upgrade(_alembic_config(), _PROMOTION_REVISION)

        mismatches = _rows(
            migration_target,
            """
            SELECT v1.role_id, v1.skill_name, v1.weight, v2.weight
              FROM role_skill_weight_sources v1
              JOIN role_skill_weight_sources v2
                ON v2.role_id = v1.role_id
               AND v2.canonical_skill_id = v1.canonical_skill_id
               AND v2.version = 2
             WHERE v1.version = 1
               AND v1.weight <> v2.weight
            """,
        )

        assert mismatches == []

    def test_only_case_and_token_compatible_renames_occur(self, migration_target):
        """A rename whose tokens are neither a subset nor a superset of the original stops
        matching evidence a student already earned, because `skill_matching.skill_present`
        matches on token containment. M5.1 refused three such renames; this keeps that refusal
        honest."""
        from app.services.skill_matching import tokens

        command.upgrade(_alembic_config(), _PROMOTION_REVISION)

        renames = _rows(
            migration_target,
            """
            SELECT v1.skill_name, v2.skill_name
              FROM role_skill_weight_sources v1
              JOIN role_skill_weight_sources v2
                ON v2.role_id = v1.role_id
               AND v2.canonical_skill_id = v1.canonical_skill_id
               AND v2.version = 2
             WHERE v1.version = 1
               AND v1.skill_name <> v2.skill_name
            """,
        )

        assert renames, "expected the four known normalisations"
        for old, new in renames:
            old_tokens, new_tokens = tokens(old), tokens(new)
            assert old_tokens <= new_tokens or new_tokens <= old_tokens, (
                f"renaming {old!r} to {new!r} shares no token containment, so a resume that "
                "matched the old name would stop matching the new one"
            )

    def test_no_role_ends_up_reading_a_version_that_has_no_rows(self, migration_target):
        command.upgrade(_alembic_config(), _PROMOTION_REVISION)

        stranded = _rows(
            migration_target,
            """
            SELECT r.id, r.active_weight_version
              FROM roles r
             WHERE EXISTS (SELECT 1 FROM role_skill_weight_sources s WHERE s.role_id = r.id)
               AND NOT EXISTS (
                     SELECT 1 FROM role_skill_weight_sources s
                      WHERE s.role_id = r.id AND s.version = r.active_weight_version
                   )
            """,
        )

        assert stranded == []


class TestRollback:
    def test_downgrade_returns_every_role_to_version_one(self, migration_target):
        command.upgrade(_alembic_config(), _PROMOTION_REVISION)
        assert set(_versions(migration_target).values()) == {1, 2}

        command.downgrade(_alembic_config(), _CATALOGUE_REVISION)

        assert set(_versions(migration_target).values()) == {1}

    def test_downgrade_keeps_every_curated_weight(self, migration_target):
        """The structural hazard `role_skill_weight_sources` was created to avoid: a downgrade
        that destroys curated content. This revision must not be able to."""
        command.upgrade(_alembic_config(), _PROMOTION_REVISION)
        before = _weight_fingerprint(migration_target)

        command.downgrade(_alembic_config(), _CATALOGUE_REVISION)

        assert _weight_fingerprint(migration_target) == before

    def test_the_round_trip_is_idempotent(self, migration_target):
        command.upgrade(_alembic_config(), _PROMOTION_REVISION)
        promoted = _versions(migration_target)

        command.downgrade(_alembic_config(), _CATALOGUE_REVISION)
        command.upgrade(_alembic_config(), _PROMOTION_REVISION)

        assert _versions(migration_target) == promoted

    def test_downgrading_past_the_curation_still_works_afterwards(self, migration_target):
        """Promotion must not block the path back through f619bf75ab86, which deletes the
        version 2 rows -- a role left pointing at version 2 would be stranded there."""
        command.upgrade(_alembic_config(), _PROMOTION_REVISION)

        # Below f619bf75ab86, not to it: downgrading *to* a revision leaves that revision
        # applied, so the version 2 rows it inserted would still be there.
        command.downgrade(_alembic_config(), _UNIQUENESS_REVISION)

        remaining = _rows(
            migration_target,
            "SELECT COUNT(*) FROM role_skill_weight_sources WHERE version = 2",
        )[0][0]
        assert remaining == 0
        assert set(_versions(migration_target).values()) == {1}
