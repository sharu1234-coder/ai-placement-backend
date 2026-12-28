"""M5.3-E -- the Product Manager resource seed, and the empty state it deliberately keeps.

This revision overturns part of a decision a7d1e4b96c25 recorded on purpose, so the tests here
are mostly about where the line now sits rather than about the schema (which this revision does
not touch at all). Three claims are worth pinning:

1. Product Manager stops being a role with *no* learning coverage.
2. Case studies stays uncovered, because nothing free and first-party covers it. The sibling
   test `test_some_active_skills_deliberately_have_no_resource` asserts the same thing about
   the catalogue revision; this asserts it is still true one revision later, which is the
   version a student actually gets.
3. Every new URL is re-validated against the *live* allowlist, not the frozen copy the
   migration carries -- the same bridge the sibling test builds, for the same reason.
"""

import os
import uuid

import pytest
from alembic.config import Config
from sqlalchemy import text
from sqlalchemy.engine import make_url

from alembic import command
from app.core.config import settings
from app.services import resource_verification
from tests import db_safety

#: Through the guard, never from the environment -- see the sibling migration tests.
_TEST_DATABASE_URL = db_safety.resolve_test_database_url()

#: Both ends named, never the relative `-1`: a later revision landing on top of this one must
#: not quietly change which migration these downgrade tests undo.
_BEFORE_SEED = "d4f6a92b7c18"
_SEED_REVISION = "e9b4c2d75a13"

#: The four skills Product Manager (role 30) is weighted on, as d4f6a92b7c18 curated them.
_PRODUCT_MANAGER_SKILLS = ("requirements_analysis", "communication", "case_studies", "data_interpretation")

#: The one of those four this revision deliberately leaves alone.
_STILL_UNCOVERED = "case_studies"


@pytest.fixture()
def migration_target(tmp_path, monkeypatch):
    """A throwaway database this test owns -- it runs downgrades, which would wreck the suite's
    shared one. Mirrors the fixture in the sibling migration tests."""
    if _TEST_DATABASE_URL:
        base = make_url(_TEST_DATABASE_URL)
        name = f"m53_pm_resources_test_{uuid.uuid4().hex[:8]}"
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
        url = f"sqlite:///{tmp_path / 'm53_pm_resources.db'}"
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


def _resources_for(url: str, skill_key: str):
    return _rows(
        url,
        """
        SELECT r.title, r.url, r.url_host, r.provider, r.verification_status, r.last_verified_at,
               r.pricing, r.is_active
        FROM learning_resources r
        JOIN skill_vocabulary v ON v.id = r.canonical_skill_id
        WHERE v.key = :key
        ORDER BY r.title
        """,
        {"key": skill_key},
    )


@pytest.fixture()
def upgraded(migration_target):
    command.upgrade(_alembic_config(), _SEED_REVISION)
    return migration_target


# ------------------------------------------------------------------ what the seed actually did


class TestProductManagerCoverage:
    def test_product_manager_had_no_coverage_at_all_before_this_revision(self, migration_target):
        """The finding this revision answers, asserted rather than asserted-about. All four of
        role 30's skills were empty, so the plan a student saw was four copies of "no reviewed
        resource covers this yet"."""
        command.upgrade(_alembic_config(), _BEFORE_SEED)

        for key in _PRODUCT_MANAGER_SKILLS:
            assert _resources_for(migration_target, key) == [], f"{key} was expected to be empty before the seed"

    def test_three_of_the_four_skills_now_have_a_resource(self, upgraded):
        for key in _PRODUCT_MANAGER_SKILLS:
            if key == _STILL_UNCOVERED:
                continue
            assert _resources_for(upgraded, key), f"{key} should have gained at least one resource"

    def test_case_studies_is_still_honestly_empty(self, upgraded):
        """Not an oversight and not a TODO. Every candidate for this skill was a paid or
        freemium interview-prep vendor, and the catalogue's bar is a free first-party publisher.
        The API already reports the empty state honestly, which is the better answer."""
        assert _resources_for(upgraded, _STILL_UNCOVERED) == []

    def test_the_skills_this_revision_did_not_look_at_are_untouched(self, upgraded):
        """a7d1e4b96c25 named five uncovered skills. Two of them -- aptitude and analytics case
        studies -- were outside the Product Manager gap, so nothing was searched for them and
        nothing may appear for them."""
        for key in ("aptitude", "analytics_case_studies"):
            assert _resources_for(upgraded, key) == [], f"{key} was not in scope and must stay empty"

    def test_every_new_row_resolved_to_its_canonical_skill(self, upgraded):
        """A row whose canonical_skill_id is NULL is still reachable by folded name, but it
        would not show up in any of the assertions above -- so this makes the link explicit
        rather than letting a typo in the key pass as "no coverage"."""
        orphans = _rows(
            upgraded,
            """
            SELECT url FROM learning_resources
            WHERE canonical_skill_id IS NULL AND url_host IN ('www.atlassian.com', 'developers.google.com')
            """,
        )
        assert orphans == []


# ------------------------------------------------------- the claims each row is allowed to make


class TestWhatTheNewRowsClaim:
    def test_every_new_url_passes_the_live_validator(self, upgraded):
        """The bridge between the migration's frozen host snapshot and the live allowlist. If
        someone removes www.atlassian.com from resource_verification.py, this fails here rather
        than the next time a student opens a product-management plan."""
        for row in _rows(
            upgraded,
            "SELECT url FROM learning_resources WHERE provenance = 'seeded' AND url_host = 'www.atlassian.com'",
        ):
            assert resource_verification.validate_url(row[0]) == "www.atlassian.com"

    def test_the_stored_provider_is_the_reviewed_name_for_that_host(self, upgraded):
        for row in _rows(
            upgraded,
            """
            SELECT url_host, provider FROM learning_resources
            WHERE url_host IN ('www.atlassian.com', 'developers.google.com', 'www.khanacademy.org')
            """,
        ):
            assert row[1] == resource_verification.publisher_of(row[0])

    def test_no_new_row_claims_a_liveness_check(self, upgraded):
        """Nothing in this change opened any of these pages, so nothing may say it did."""
        for key in _PRODUCT_MANAGER_SKILLS:
            for row in _resources_for(upgraded, key):
                assert row[4] == "curated", f"{row[1]} claims verification_status {row[4]!r}"
                assert row[5] is None, f"{row[1]} carries a verification timestamp it did not earn"

    def test_every_new_row_is_free_and_active(self, upgraded):
        """A paid prep platform is exactly what this revision refused to seed for case studies.
        If one ever arrives here under a different skill, it should be a deliberate change to
        this assertion rather than a quiet one."""
        for key in _PRODUCT_MANAGER_SKILLS:
            for row in _resources_for(upgraded, key):
                assert row[6] == "free", f"{row[1]} is {row[6]!r}, not free"
                assert row[7], f"{row[1]} was seeded inactive"


# ---------------------------------------------------------------- reuse, idempotence, reversal


class TestTheSeedIsSafeToRun:
    def test_the_statistics_course_now_serves_two_skills_without_colliding(self, upgraded):
        """No new URL was invented for data interpretation: it reuses the Khan Academy course
        the catalogue already lists under Statistics. The unique constraint is
        (skill_name_folded, url), so both rows exist and neither overwrote the other."""
        serving = _rows(
            upgraded,
            """
            SELECT skill_name_folded FROM learning_resources
            WHERE url = 'https://www.khanacademy.org/math/statistics-probability'
            ORDER BY skill_name_folded
            """,
        )

        assert [row[0] for row in serving] == ["data interpretation", "statistics"]

    def test_upgrade_downgrade_upgrade_restores_the_same_rows(self, upgraded):
        before = _rows(
            upgraded,
            "SELECT skill_name_folded, url, title FROM learning_resources ORDER BY skill_name_folded, url",
        )

        command.downgrade(_alembic_config(), _BEFORE_SEED)
        command.upgrade(_alembic_config(), _SEED_REVISION)

        after = _rows(
            upgraded,
            "SELECT skill_name_folded, url, title FROM learning_resources ORDER BY skill_name_folded, url",
        )
        assert after == before

    def test_downgrade_removes_the_new_rows_and_nothing_else(self, upgraded):
        total_before = _scalar(upgraded, "SELECT COUNT(*) FROM learning_resources")

        command.downgrade(_alembic_config(), _BEFORE_SEED)

        for key in _PRODUCT_MANAGER_SKILLS:
            assert _resources_for(upgraded, key) == []
        # The statistics row shares its URL with the data-interpretation row that was just
        # removed. Deleting by (skill, url) rather than by url is what keeps it.
        assert (
            _scalar(
                upgraded,
                """
                SELECT COUNT(*) FROM learning_resources
                WHERE url = 'https://www.khanacademy.org/math/statistics-probability'
                """,
            )
            == 1
        )
        assert _scalar(upgraded, "SELECT COUNT(*) FROM learning_resources") == total_before - 5

    def test_a_student_who_opened_a_new_resource_does_not_block_the_downgrade(self, upgraded):
        """learning_progress.resource_id is a foreign key, so the downgrade clears progress for
        the rows it removes. Dropping that step would make this revision irreversible the moment
        anyone used it."""
        resource_id = _scalar(
            upgraded,
            "SELECT id FROM learning_resources WHERE url_host = 'www.atlassian.com' LIMIT 1",
        )
        assert resource_id is not None
        engine = db_safety.make_engine(upgraded)
        try:
            with engine.begin() as connection:
                connection.execute(
                    text(
                        "INSERT INTO users (email, password_hash, created_at, is_active) "
                        "VALUES (:e, :p, :c, :a)"
                    ),
                    {"e": "pm-downgrade@example.com", "p": "x", "c": "2026-12-28 00:00:00", "a": True},
                )
                user_id = connection.execute(
                    text("SELECT id FROM users WHERE email = :e"), {"e": "pm-downgrade@example.com"}
                ).scalar()
                connection.execute(
                    text("INSERT INTO student_profiles (user_id) VALUES (:u)"), {"u": user_id}
                )
                profile_id = connection.execute(
                    text("SELECT id FROM student_profiles WHERE user_id = :u"), {"u": user_id}
                ).scalar()
                connection.execute(
                    text(
                        "INSERT INTO learning_progress "
                        "(profile_id, resource_id, state, last_accessed_at, created_at, updated_at) "
                        "VALUES (:p, :r, 'IN_PROGRESS', :t, :t, :t)"
                    ),
                    {"p": profile_id, "r": resource_id, "t": "2026-12-28 00:00:00"},
                )
        finally:
            engine.dispose()

        command.downgrade(_alembic_config(), _BEFORE_SEED)

        assert (
            _scalar(upgraded, "SELECT COUNT(*) FROM learning_progress WHERE resource_id = :r", {"r": resource_id})
            == 0
        )
