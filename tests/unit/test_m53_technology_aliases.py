"""M5.3 Phase B4: technology-name aliases, run as a migration and exercised through the
production resolution path.

Two things are worth pinning here, and they pull in opposite directions:

  * the aliases must actually work -- "PostgreSQL" has to reach the PostgreSQL resource that
    has been sitting in the catalogue, unreachable, since M5.2 landed;
  * the aliases must not over-reach. An alias is a claim that one name denotes an instance of
    one skill. Where that claim would be false the alias must stay absent, and a test is the
    only thing that stops a later well-meaning edit from adding it.
"""

import datetime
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

_PROMOTION_REVISION = "b7c2f9e41d83"
_ALIAS_REVISION = "c8e3a05b16f4"


@pytest.fixture()
def migration_target(tmp_path, monkeypatch):
    """A throwaway database this test owns -- it runs downgrades."""
    if _TEST_DATABASE_URL:
        base = make_url(_TEST_DATABASE_URL)
        name = f"m53_alias_test_{uuid.uuid4().hex[:8]}"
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
        url = f"sqlite:///{tmp_path / 'm53_alias.db'}"
        monkeypatch.setattr(settings, "database_url", url)
        yield url


def _alembic_config() -> Config:
    root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    config = Config()
    config.set_main_option("script_location", os.path.join(root, "alembic"))
    return config


def _session(url: str):
    from sqlalchemy.orm import sessionmaker

    engine = db_safety.make_engine(url)
    return sessionmaker(bind=engine)(), engine


def _resolve(url: str, name: str):
    """Resolve through the production path, not through SQL."""
    from app.services import skill_vocabulary

    db, engine = _session(url)
    try:
        entry = skill_vocabulary.resolve(db, name)
        return None if entry is None else entry.key
    finally:
        db.close()
        engine.dispose()


def _resources_for(url: str, name: str):
    from app.services import learning_resources

    db, engine = _session(url)
    try:
        matches = learning_resources.resources_for_skill(db, name, limit=10)
        return [match.resource.title for match in matches]
    finally:
        db.close()
        engine.dispose()


class TestTheGapIsRealBeforeTheFix:
    def test_postgresql_resolves_to_nothing_and_finds_nothing(self, migration_target):
        command.upgrade(_alembic_config(), _PROMOTION_REVISION)

        assert _resolve(migration_target, "PostgreSQL") is None
        assert _resources_for(migration_target, "PostgreSQL") == []
        # ...while the resource it should have found is right there in the catalogue.
        db, engine = _session(migration_target)
        try:
            present = db.execute(
                text("SELECT COUNT(*) FROM learning_resources WHERE LOWER(title) LIKE '%postgres%'")
            ).scalar()
        finally:
            db.close()
            engine.dispose()
        assert present >= 1

    @pytest.mark.parametrize("name", ["Docker", "AWS", "Terraform", "Kubernetes", "pandas"])
    def test_common_technology_names_resolve_to_nothing(self, migration_target, name):
        command.upgrade(_alembic_config(), _PROMOTION_REVISION)

        assert _resolve(migration_target, name) is None


class TestAliasesResolve:
    @pytest.mark.parametrize(
        "name,expected_key",
        [
            ("PostgreSQL", "databases"),
            ("postgres", "databases"),
            ("MySQL", "databases"),
            ("Docker", "containers"),
            ("k8s", "containers"),
            ("AWS", "cloud_platforms"),
            ("Google Cloud Platform", "cloud_platforms"),
            ("Terraform", "infrastructure_as_code"),
            ("Jenkins", "ci_cd"),
            ("Bash", "scripting"),
            ("pandas", "python"),
            ("PyTorch", "machine_learning"),
            ("TypeScript", "javascript"),
            ("Selenium", "automation_basics"),
            ("Data structures and algorithms", "dsa"),
            ("Object-oriented programming", "oop"),
            ("REST APIs", "apis"),
            ("Apache Spark", "spark"),
        ],
    )
    def test_a_technology_name_resolves_to_its_skill(self, migration_target, name, expected_key):
        command.upgrade(_alembic_config(), _ALIAS_REVISION)

        assert _resolve(migration_target, name) == expected_key

    def test_resolution_ignores_case_and_surrounding_whitespace(self, migration_target):
        command.upgrade(_alembic_config(), _ALIAS_REVISION)

        assert _resolve(migration_target, "  POSTGRESQL  ") == "databases"


class TestDiscoveryActuallyImproves:
    def test_postgresql_now_reaches_a_real_curated_resource(self, migration_target):
        """The student-visible point of the whole revision."""
        command.upgrade(_alembic_config(), _ALIAS_REVISION)

        titles = _resources_for(migration_target, "PostgreSQL")

        assert titles, "PostgreSQL must now find something"
        assert any("postgres" in title.casefold() for title in titles)

    @pytest.mark.parametrize("name", ["Docker", "AWS", "Terraform", "Bash", "TypeScript"])
    def test_technology_names_now_return_resources(self, migration_target, name):
        command.upgrade(_alembic_config(), _ALIAS_REVISION)

        assert _resources_for(migration_target, name), f"{name} should now find material"

    def test_no_resource_row_is_added_changed_or_deactivated(self, migration_target):
        """This revision makes existing content findable. It must not touch the catalogue."""
        command.upgrade(_alembic_config(), _PROMOTION_REVISION)
        db, engine = _session(migration_target)
        try:
            before = db.execute(
                text(
                    "SELECT id, url, title, verification_status, is_active, canonical_skill_id "
                    "FROM learning_resources ORDER BY id"
                )
            ).fetchall()
        finally:
            db.close()
            engine.dispose()

        command.upgrade(_alembic_config(), _ALIAS_REVISION)

        db, engine = _session(migration_target)
        try:
            after = db.execute(
                text(
                    "SELECT id, url, title, verification_status, is_active, canonical_skill_id "
                    "FROM learning_resources ORDER BY id"
                )
            ).fetchall()
        finally:
            db.close()
            engine.dispose()
        assert after == before


class TestRefusals:
    """Each of these absences is a decision, recorded so a later edit has to argue with a test."""

    def test_tableau_is_not_aliased_to_power_bi(self, migration_target):
        command.upgrade(_alembic_config(), _ALIAS_REVISION)

        # ROLE_FAMILIES says "Power BI or Tableau", but the one curated resource is Microsoft's.
        # Answering a Tableau question with it would be a wrong answer dressed as a match.
        assert _resolve(migration_target, "Tableau") is None

    def test_redis_is_not_aliased_to_databases(self, migration_target):
        command.upgrade(_alembic_config(), _ALIAS_REVISION)

        assert _resolve(migration_target, "Redis") is None

    @pytest.mark.parametrize(
        "unresourced_skill",
        ["Aptitude", "Case studies", "Analytics case studies", "Data interpretation", "Requirements analysis"],
    )
    def test_genuine_content_gaps_are_still_empty(self, migration_target, unresourced_skill):
        """These five are the real holes in the catalogue. They resolve -- they are canonical
        skills -- but nothing has been curated for them, and no alias can change that. If one
        of these ever starts returning a resource, it is because content was authored, which is
        the only honest way for it to happen."""
        command.upgrade(_alembic_config(), _ALIAS_REVISION)

        assert _resolve(migration_target, unresourced_skill) is not None
        assert _resources_for(migration_target, unresourced_skill) == []


class TestRollback:
    def test_downgrade_removes_exactly_the_added_aliases(self, migration_target):
        command.upgrade(_alembic_config(), _PROMOTION_REVISION)
        db, engine = _session(migration_target)
        try:
            before = db.execute(
                text("SELECT alias_folded FROM skill_aliases ORDER BY alias_folded")
            ).fetchall()
        finally:
            db.close()
            engine.dispose()

        command.upgrade(_alembic_config(), _ALIAS_REVISION)
        command.downgrade(_alembic_config(), _PROMOTION_REVISION)

        db, engine = _session(migration_target)
        try:
            after = db.execute(
                text("SELECT alias_folded FROM skill_aliases ORDER BY alias_folded")
            ).fetchall()
        finally:
            db.close()
            engine.dispose()
        assert after == before

    def test_the_round_trip_is_idempotent(self, migration_target):
        command.upgrade(_alembic_config(), _ALIAS_REVISION)
        command.downgrade(_alembic_config(), _PROMOTION_REVISION)
        command.upgrade(_alembic_config(), _ALIAS_REVISION)

        assert _resolve(migration_target, "PostgreSQL") == "databases"

    def test_rerunning_the_upgrade_does_not_duplicate(self, migration_target):
        """`alias_folded` is UNIQUE, so a second insert of the same spelling would abort the
        upgrade outright. The skip-existing guard is what makes this revision safe to apply to
        a database a maintainer has already hand-edited."""
        command.upgrade(_alembic_config(), _ALIAS_REVISION)
        db, engine = _session(migration_target)
        try:
            # created_at is NOT NULL with a Python-side default, so raw SQL must supply it.
            db.execute(
                text(
                    "INSERT INTO skill_aliases "
                    "(canonical_skill_id, alias, alias_folded, source, created_at) "
                    "SELECT id, 'Hand added', 'hand added', 'manual', :now FROM skill_vocabulary "
                    "WHERE key = 'databases'"
                ),
                {"now": datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None)},
            )
            db.commit()
            count = db.execute(text("SELECT COUNT(*) FROM skill_aliases")).scalar()
        finally:
            db.close()
            engine.dispose()

        command.downgrade(_alembic_config(), _PROMOTION_REVISION)
        command.upgrade(_alembic_config(), _ALIAS_REVISION)

        db, engine = _session(migration_target)
        try:
            # The hand-added alias survived the downgrade and the re-upgrade added no duplicate.
            survived = db.execute(
                text("SELECT COUNT(*) FROM skill_aliases WHERE alias_folded = 'hand added'")
            ).scalar()
            total = db.execute(text("SELECT COUNT(*) FROM skill_aliases")).scalar()
        finally:
            db.close()
            engine.dispose()
        assert survived == 1
        assert total == count
