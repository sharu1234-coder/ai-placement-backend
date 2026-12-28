"""M5.2 Batch 2 -- the catalogue migration, its seed, and the constraints that keep it honest.

The seed is the part of M5.2 a reviewer cannot check by reading the schema, so it is checked
here: every URL is re-validated against the *live* allowlist in
`app/services/resource_verification.py`, not the frozen copy the migration carries. The two are
deliberately separate (a historical migration must not change behaviour when the live list is
edited), and this test is the bridge that stops them drifting apart unnoticed.
"""

import os
import uuid

import pytest
from alembic.config import Config
from sqlalchemy import inspect, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import IntegrityError

from alembic import command
from app.core.config import settings
from app.services import resource_verification
from tests import db_safety

#: Through the guard, never from the environment. This module creates and drops whole
#: databases, so it is exactly the kind of caller tests/db_safety.py exists to validate --
#: reading the variable directly would skip the opt-in, the naming convention and the check
#: that the URL is not the application's own. The suite has a test asserting no module does
#: that, and it was right to fail this one.
_TEST_DATABASE_URL = db_safety.resolve_test_database_url()

#: This file tests one revision, so it names it rather than tracking `head`. The downgrade
#: tests below used the relative form `-1`, which means "undo the newest revision" and only
#: meant "undo the catalogue" while the catalogue happened to be newest. M5.3 added two
#: revisions above it, at which point `-1` started undoing an unrelated one and
#: `test_downgrade_removes_everything_it_added` failed looking for tables that were never
#: dropped. Naming both ends makes the tests say what they mean.
_BEFORE_CATALOGUE = "f619bf75ab86"
_CATALOGUE_REVISION = "a7d1e4b96c25"


@pytest.fixture()
def migration_target(tmp_path, monkeypatch):
    """A throwaway database this test owns -- it runs downgrades, which would wreck the suite's
    shared one. Mirrors the fixture in the sibling migration tests."""
    if _TEST_DATABASE_URL:
        base = make_url(_TEST_DATABASE_URL)
        name = f"m52_catalogue_test_{uuid.uuid4().hex[:8]}"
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
        url = f"sqlite:///{tmp_path / 'm52_catalogue.db'}"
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


def _execute(url: str, sql: str, params=None):
    engine = db_safety.make_engine(url)
    try:
        with engine.begin() as connection:
            connection.execute(text(sql), params or {})
    finally:
        engine.dispose()


def _tables(url: str):
    engine = db_safety.make_engine(url)
    try:
        return set(inspect(engine).get_table_names())
    finally:
        engine.dispose()


@pytest.fixture()
def upgraded(migration_target):
    command.upgrade(_alembic_config(), _CATALOGUE_REVISION)
    return migration_target


#: A minimal row factory for constraint tests. Every column the table requires, so a test can
#: vary exactly one field and attribute the failure to it.
def _insert_resource(url: str, **overrides) -> None:
    row = {
        "canonical_skill_id": None,
        "skill_name": "Constraint Probe",
        "skill_name_folded": "constraint probe",
        "title": "Probe",
        "provider": "Python",
        "url": "https://docs.python.org/3/tutorial/probe.html",
        "url_host": "docs.python.org",
        "resource_type": "documentation",
        "difficulty": "beginner",
        "language": "en",
        "estimated_minutes": None,
        "pricing": "free",
        "description": None,
        "verification_status": "curated",
        "verification_source": "official_domain_allowlist",
        "last_verified_at": None,
        "provenance": "curated",
        "is_active": True,
        "created_at": "2026-12-27 00:00:00",
    }
    row.update(overrides)
    _execute(
        url,
        """
        INSERT INTO learning_resources (
            canonical_skill_id, skill_name, skill_name_folded, title, provider, url, url_host,
            resource_type, difficulty, language, estimated_minutes, pricing, description,
            verification_status, verification_source, last_verified_at, provenance, is_active,
            created_at
        ) VALUES (
            :canonical_skill_id, :skill_name, :skill_name_folded, :title, :provider, :url, :url_host,
            :resource_type, :difficulty, :language, :estimated_minutes, :pricing, :description,
            :verification_status, :verification_source, :last_verified_at, :provenance, :is_active,
            :created_at
        )
        """,
        row,
    )


# ----------------------------------------------------------------------- the tables exist


class TestSchema:
    def test_both_tables_are_created(self, upgraded):
        tables = _tables(upgraded)
        assert "learning_resources" in tables
        assert "learning_progress" in tables

    def test_the_catalogue_carries_no_reference_to_any_student(self, upgraded):
        """The privacy boundary, asserted structurally. Shared reference data must have no way
        to point at a profile, a resume or a job description -- if it cannot reference them it
        cannot be derived from them by a later change either."""
        engine = db_safety.make_engine(upgraded)
        try:
            referenced = {fk["referred_table"] for fk in inspect(engine).get_foreign_keys("learning_resources")}
        finally:
            engine.dispose()

        assert referenced == {"skill_vocabulary"}

    def test_progress_is_owned_by_a_profile(self, upgraded):
        engine = db_safety.make_engine(upgraded)
        try:
            referenced = {fk["referred_table"] for fk in inspect(engine).get_foreign_keys("learning_progress")}
        finally:
            engine.dispose()

        assert referenced == {"student_profiles", "learning_resources", "roadmap_tasks"}

    def test_downgrade_removes_everything_it_added(self, upgraded):
        command.downgrade(_alembic_config(), _BEFORE_CATALOGUE)

        tables = _tables(upgraded)
        assert "learning_resources" not in tables
        assert "learning_progress" not in tables
        # And left the M5.1 table it depends on alone.
        assert "skill_vocabulary" in tables

    def test_upgrade_downgrade_upgrade_restores_the_same_catalogue(self, upgraded):
        before = _scalar(upgraded, "SELECT COUNT(*) FROM learning_resources")

        command.downgrade(_alembic_config(), _BEFORE_CATALOGUE)
        command.upgrade(_alembic_config(), _CATALOGUE_REVISION)

        assert _scalar(upgraded, "SELECT COUNT(*) FROM learning_resources") == before


# ------------------------------------------------------------------- the seed, re-validated


class TestSeedTrust:
    def test_every_seeded_url_passes_the_live_validator(self, upgraded):
        """The bridge between the migration's frozen host snapshot and the live allowlist. If a
        publisher is ever removed from review, this fails and names the row that relied on it."""
        rows = _rows(upgraded, "SELECT title, url FROM learning_resources ORDER BY id")
        assert rows, "the catalogue seeded nothing"

        for title, url in rows:
            # Raises ResourceUrlRejected with the reason if the row would not be accepted today.
            host = resource_verification.validate_url(url)
            assert host, title

    def test_the_stored_host_matches_the_url(self, upgraded):
        for url, stored_host in _rows(upgraded, "SELECT url, url_host FROM learning_resources"):
            assert resource_verification.host_of(url) == stored_host

    def test_the_stored_provider_is_the_reviewed_name_for_that_host(self, upgraded):
        """A publisher label is a claim about who wrote the page, so it comes from the reviewed
        allowlist rather than from whatever the curator typed."""
        for host, provider in _rows(upgraded, "SELECT url_host, provider FROM learning_resources"):
            assert provider == resource_verification.publisher_of(host)

    def test_no_seeded_row_claims_a_liveness_check(self, upgraded):
        """The central honesty property of M5.2. Nothing was fetched while seeding, so nothing
        may say it was."""
        assert _scalar(upgraded, "SELECT COUNT(*) FROM learning_resources WHERE last_verified_at IS NOT NULL") == 0
        assert _scalar(
            upgraded, "SELECT COUNT(*) FROM learning_resources WHERE verification_status <> 'curated'"
        ) == 0

    def test_every_seeded_row_is_https(self, upgraded):
        assert _scalar(upgraded, "SELECT COUNT(*) FROM learning_resources WHERE url NOT LIKE 'https://%'") == 0

    def test_every_seeded_row_resolved_to_a_canonical_skill(self, upgraded):
        """Not a requirement of the schema -- `canonical_skill_id` is nullable so that custom
        skills work -- but it is true of the seed, and a seed row that silently failed to
        resolve would be a curation mistake rather than a design choice."""
        assert _scalar(upgraded, "SELECT COUNT(*) FROM learning_resources WHERE canonical_skill_id IS NULL") == 0

    def test_no_duplicate_resource_within_a_skill(self, upgraded):
        duplicates = _rows(
            upgraded,
            """
            SELECT skill_name_folded, url, COUNT(*) AS n
            FROM learning_resources GROUP BY skill_name_folded, url HAVING COUNT(*) > 1
            """,
        )
        assert duplicates == []

    def test_some_active_skills_deliberately_have_no_resource(self, upgraded):
        """The insufficient-data story has to be real, not theoretical. Interview-stage and
        judgement skills have no linkable syllabus, and the catalogue says so by staying empty
        rather than by linking something plausible."""
        uncovered = [
            row[0]
            for row in _rows(
                upgraded,
                """
                SELECT key FROM skill_vocabulary
                WHERE status = 'active'
                  AND id NOT IN (
                      SELECT canonical_skill_id FROM learning_resources WHERE canonical_skill_id IS NOT NULL
                  )
                ORDER BY key
                """,
            )
        ]

        assert "aptitude" in uncovered
        assert "case_studies" in uncovered

    def test_a_deprecated_vocabulary_entry_never_received_a_resource(self, upgraded):
        """M5.1 marked three unmappable catalogue phrases deprecated. Curating a resource onto
        one would resurrect a skill the previous milestone retired."""
        assert (
            _scalar(
                upgraded,
                """
                SELECT COUNT(*) FROM learning_resources r
                JOIN skill_vocabulary v ON v.id = r.canonical_skill_id
                WHERE v.status = 'deprecated'
                """,
            )
            == 0
        )


# -------------------------------------------------------------- constraints that enforce it


class TestResourceConstraints:
    def test_the_same_resource_cannot_be_listed_twice_for_one_skill(self, upgraded):
        _insert_resource(upgraded)

        with pytest.raises(IntegrityError):
            _insert_resource(upgraded)

    def test_the_same_url_may_serve_two_different_skills(self, upgraded):
        """Deliberate. OWASP Top 10 is the right answer for both security fundamentals and
        common vulnerabilities, and forcing a choice would impoverish one of them."""
        _insert_resource(upgraded, skill_name="Probe A", skill_name_folded="probe a")
        _insert_resource(upgraded, skill_name="Probe B", skill_name_folded="probe b")

        assert _scalar(upgraded, "SELECT COUNT(*) FROM learning_resources WHERE title = 'Probe'") == 2

    def test_a_curated_row_cannot_carry_a_verification_timestamp(self, upgraded):
        """`curated` means nobody fetched it. A timestamp would be a check that never happened."""
        with pytest.raises(IntegrityError):
            _insert_resource(upgraded, verification_status="curated", last_verified_at="2026-12-27 00:00:00")

    def test_a_link_checked_row_must_say_when_it_was_checked(self, upgraded):
        with pytest.raises(IntegrityError):
            _insert_resource(upgraded, verification_status="link_checked", last_verified_at=None)

    def test_an_inactive_row_may_record_when_the_check_found_it_gone(self, upgraded):
        """The reason the rule is two one-directional checks and not an equivalence: a liveness
        check that finds a dead page did run, and must be able to record when."""
        _insert_resource(upgraded, verification_status="inactive", last_verified_at="2026-12-27 00:00:00")

        assert _scalar(upgraded, "SELECT COUNT(*) FROM learning_resources WHERE verification_status = 'inactive'") == 1

    def test_an_inactive_row_may_also_have_never_been_checked(self, upgraded):
        """A maintainer can disable a row by hand without fetching anything."""
        _insert_resource(upgraded, verification_status="inactive", last_verified_at=None, title="Hand disabled")

        assert _scalar(upgraded, "SELECT COUNT(*) FROM learning_resources WHERE title = 'Hand disabled'") == 1

    @pytest.mark.parametrize(
        "column,value",
        [
            ("resource_type", "blog_post"),
            ("difficulty", "expert"),
            ("pricing", "cheap"),
            ("verification_status", "verified"),
        ],
    )
    def test_a_value_outside_the_vocabulary_is_rejected(self, upgraded, column, value):
        """`verification_status='verified'` is in this list on purpose: the word M5.2 refuses to
        store, because it is the one a reader would over-trust."""
        with pytest.raises(IntegrityError):
            _insert_resource(upgraded, **{column: value})

    def test_a_non_positive_duration_is_rejected(self, upgraded):
        with pytest.raises(IntegrityError):
            _insert_resource(upgraded, estimated_minutes=0)
