"""The M5.3-B3 role curation, run rather than read.

Same reasoning as the sibling migration tests: `Base.metadata.create_all` would pass just as
happily if this revision were empty, so these tests upgrade through the real chain.

What matters here:

  * the gap is real before the revision runs -- 25 active roles resolve no skill weight at all,
    which is what a student currently gets when they pick one;
  * after it runs those roles resolve weights THROUGH THE SERVICE the product actually calls,
    not merely in a table a reader might never consult;
  * nothing is invented. Every weight sits on the documented seven-point scale, no row claims
    `high` confidence, every row cites its evidence, and every curated skill name is the exact
    canonical spelling so already-earned evidence keeps matching;
  * the 29 roles left uncurated STAY uncurated. That list is the honest half of this change --
    those roles' defining competencies have no vocabulary, so weighting them from peripheral
    skills would inflate readiness. A later migration must not quietly fill them in;
  * the thirteen roles curated by M5.1 are untouched;
  * `downgrade` restores the exact prior state, promotion included.
"""

import os
import uuid

import pytest
from alembic.config import Config
from sqlalchemy import bindparam, text
from sqlalchemy.engine import make_url

from alembic import command
from app.core.config import settings
from app.models.role_skill_weight_source import (
    CONFIDENCE_BANDS,
    CONFIDENCE_HIGH,
    WEIGHT_PROVENANCE_CURATED,
    WEIGHT_SCALE,
)
from tests import db_safety

_TEST_DATABASE_URL = db_safety.resolve_test_database_url()

_ALIASES_REVISION = "c8e3a05b16f4"
_B3_REVISION = "d4f6a92b7c18"

#: Curated at version 2 by M5.1 Phase D and promoted by M5.3-B1. Must not move here.
_PRE_EXISTING_CURATED = (1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 32, 76)

#: Curated by this revision.
_B3_ROLE_IDS = (
    13, 14, 15, 22, 24, 26, 29, 30, 31, 33, 34, 35, 37, 38,
    41, 42, 43, 44, 45, 46, 47, 66, 67, 69, 70,
)

#: Left uncurated on purpose -- defining competency absent from skill_vocabulary.
_DELIBERATELY_UNCURATED = (
    16, 17, 18, 19, 20, 21, 23, 27, 28,
    48, 49, 50, 51, 52, 53, 54, 55, 56, 57, 58, 59, 60, 61,
    68, 71, 72, 73, 74, 75,
)


@pytest.fixture()
def migration_target(tmp_path, monkeypatch):
    """A throwaway database this test owns -- it runs downgrades."""
    if _TEST_DATABASE_URL:
        base = make_url(_TEST_DATABASE_URL)
        name = f"m53_b3_test_{uuid.uuid4().hex[:8]}"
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
        url = f"sqlite:///{tmp_path / 'm53_b3.db'}"
        monkeypatch.setattr(settings, "database_url", url)
        yield url


def _alembic_config() -> Config:
    root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    config = Config()
    config.set_main_option("script_location", os.path.join(root, "alembic"))
    return config


def _rows(url: str, sql: str, params=None):
    """Any sequence parameter is bound as an expanding IN list. Without that SQLAlchemy emits a
    single placeholder for the whole tuple and the driver rejects the statement."""
    params = params or {}
    statement = text(sql)
    expanding = [
        bindparam(name, expanding=True)
        for name, value in params.items()
        if isinstance(value, (list, tuple, set))
    ]
    if expanding:
        statement = statement.bindparams(*expanding)
    engine = db_safety.make_engine(url)
    try:
        with engine.connect() as connection:
            return connection.execute(statement, params).fetchall()
    finally:
        engine.dispose()


def _service_weights(url: str, role_id: int) -> dict:
    """What the product actually reads: skill_graph's versioned resolver, not raw SQL."""
    from sqlalchemy.orm import Session

    from app.services import skill_graph

    engine = db_safety.make_engine(url)
    try:
        with Session(engine) as db:
            return dict(skill_graph.get_versioned_role_skill_weights(db, role_id))
    finally:
        engine.dispose()


def _fingerprint(url: str) -> list:
    return _rows(
        url,
        "SELECT role_id, version, skill_name, weight, provenance, confidence_band "
        "FROM role_skill_weight_sources ORDER BY role_id, version, skill_name",
    )


def _versions(url: str) -> dict:
    return {row[0]: row[1] for row in _rows(url, "SELECT id, active_weight_version FROM roles")}


@pytest.fixture()
def before(migration_target):
    """Upgraded to the revision immediately before this one."""
    command.upgrade(_alembic_config(), _ALIASES_REVISION)
    return migration_target


@pytest.fixture()
def curated(migration_target):
    """Upgraded through this revision."""
    command.upgrade(_alembic_config(), _B3_REVISION)
    return migration_target


class TestTheGapIsRealBeforeTheFix:
    def test_the_target_roles_resolve_no_weight_at_all(self, before):
        """The product defect, stated as a measurement: pick one of these roles today and the
        service that drives every requirement and recommendation returns an empty mapping."""
        for role_id in _B3_ROLE_IDS:
            assert _service_weights(before, role_id) == {}, (
                f"role {role_id} already resolves weights before B3 -- "
                "the premise of this migration is wrong"
            )

    def test_those_roles_are_active_and_therefore_selectable(self, before):
        statuses = dict(
            _rows(
                before,
                "SELECT id, status FROM roles WHERE id IN :ids",
                {"ids": tuple(_B3_ROLE_IDS)},
            )
        )
        assert len(statuses) == len(_B3_ROLE_IDS)
        assert set(statuses.values()) == {"active"}


class TestCurationMakesRolesMeasurable:
    def test_every_curated_role_resolves_weights_through_the_service(self, curated):
        for role_id in _B3_ROLE_IDS:
            weights = _service_weights(curated, role_id)
            assert weights, f"role {role_id} still resolves nothing after curation"

    def test_measurable_selectable_roles_rise_from_13_to_38(self, curated):
        """The headline number, measured the way the coverage service measures it."""
        from sqlalchemy.orm import Session

        from app.services import role_coverage

        engine = db_safety.make_engine(curated)
        try:
            with Session(engine) as db:
                items = role_coverage.selectable_coverage(db)
        finally:
            engine.dispose()
        assert len(items) == 67
        assert sum(1 for item in items if item.is_measurable) == 38

    def test_each_curated_role_was_promoted_to_version_two(self, curated):
        versions = _versions(curated)
        for role_id in _B3_ROLE_IDS:
            assert versions[role_id] == 2, (
                f"role {role_id} holds curated rows it does not read -- promotion is the "
                "whole point, since version 1 is empty for these roles"
            )

    def test_no_role_outside_the_curated_set_changed_version(self, before, migration_target):
        """Promotion is surgical: only roles this revision curated may move."""
        baseline = _versions(before)
        command.upgrade(_alembic_config(), _B3_REVISION)
        after = _versions(migration_target)
        moved = {rid for rid, v in after.items() if baseline.get(rid) != v}
        assert moved == set(_B3_ROLE_IDS)


class TestNothingIsInvented:
    def test_every_weight_sits_on_the_documented_scale(self, curated):
        rows = _rows(
            curated,
            "SELECT role_id, skill_name, weight FROM role_skill_weight_sources "
            "WHERE version = 2 AND role_id IN :ids",
            {"ids": tuple(_B3_ROLE_IDS)},
        )
        assert rows
        for role_id, skill_name, weight in rows:
            assert round(weight, 2) in WEIGHT_SCALE, (
                f"role {role_id} skill {skill_name!r} has weight {weight}, which is not a step "
                f"on the established scale {WEIGHT_SCALE}"
            )

    def test_no_row_claims_high_confidence(self, curated):
        """A single hand-authored description is not top-band evidence, and every readiness
        figure downstream inherits this band."""
        bands = {
            row[0]
            for row in _rows(
                curated,
                "SELECT DISTINCT confidence_band FROM role_skill_weight_sources "
                "WHERE version = 2 AND role_id IN :ids",
                {"ids": tuple(_B3_ROLE_IDS)},
            )
        }
        assert bands
        assert CONFIDENCE_HIGH not in bands
        assert bands <= set(CONFIDENCE_BANDS)

    def test_every_row_is_curated_provenance_and_cites_its_evidence(self, curated):
        rows = _rows(
            curated,
            "SELECT role_id, skill_name, provenance, evidence_notes, source_ref "
            "FROM role_skill_weight_sources WHERE version = 2 AND role_id IN :ids",
            {"ids": tuple(_B3_ROLE_IDS)},
        )
        assert rows
        for role_id, skill_name, provenance, notes, source_ref in rows:
            assert provenance == WEIGHT_PROVENANCE_CURATED
            assert notes and notes.strip(), f"role {role_id} skill {skill_name!r} cites nothing"
            assert source_ref and "roles.description" in source_ref

    def test_skill_names_are_the_exact_canonical_spelling(self, curated):
        """Evidence is matched by token set against the stored `skill_name`. A curated row whose
        name drifts from its canonical entry would silently stop matching what a student earned,
        so this pins name and canonical_skill_id together."""
        mismatched = _rows(
            curated,
            "SELECT s.role_id, s.skill_name, v.canonical_name "
            "FROM role_skill_weight_sources s "
            "JOIN skill_vocabulary v ON v.id = s.canonical_skill_id "
            "WHERE s.version = 2 AND s.role_id IN :ids AND s.skill_name <> v.canonical_name",
            {"ids": tuple(_B3_ROLE_IDS)},
        )
        assert mismatched == []

    def test_no_row_points_at_a_deprecated_or_missing_vocabulary_entry(self, curated):
        bad = _rows(
            curated,
            "SELECT s.role_id, s.skill_name FROM role_skill_weight_sources s "
            "LEFT JOIN skill_vocabulary v ON v.id = s.canonical_skill_id "
            "WHERE s.version = 2 AND s.role_id IN :ids "
            "  AND (v.id IS NULL OR v.status <> 'active')",
            {"ids": tuple(_B3_ROLE_IDS)},
        )
        assert bad == []

    def test_no_duplicate_skill_within_a_role(self, curated):
        dupes = _rows(
            curated,
            "SELECT role_id, canonical_skill_id, COUNT(*) c FROM role_skill_weight_sources "
            "WHERE version = 2 AND role_id IN :ids "
            "GROUP BY role_id, canonical_skill_id HAVING COUNT(*) > 1",
            {"ids": tuple(_B3_ROLE_IDS)},
        )
        assert dupes == []

    def test_the_thirteen_pre_existing_curated_roles_are_untouched(self, before, migration_target):
        baseline = [
            row
            for row in _fingerprint(before)
            if row[0] in _PRE_EXISTING_CURATED
        ]
        command.upgrade(_alembic_config(), _B3_REVISION)
        after = [
            row
            for row in _fingerprint(migration_target)
            if row[0] in _PRE_EXISTING_CURATED
        ]
        assert after == baseline

    def test_the_legacy_weight_table_is_not_written_to(self, before, migration_target):
        """`role_skill_weights` is version 1 and must stay exactly as seeded -- its own model
        docstring says curated content is never written into it."""
        baseline = _rows(
            before,
            "SELECT role_id, skill, weight FROM role_skill_weights ORDER BY role_id, skill",
        )
        command.upgrade(_alembic_config(), _B3_REVISION)
        after = _rows(
            migration_target,
            "SELECT role_id, skill, weight FROM role_skill_weights ORDER BY role_id, skill",
        )
        assert after == baseline


class TestTheRefusalsHold:
    def test_deliberately_uncurated_roles_resolve_nothing(self, curated):
        """The honest half of this change. Each of these roles has a defining competency with no
        vocabulary entry; weighting them from peripheral skills would report readiness for a role
        whose core is unmeasured. If a later migration curates one, it must justify itself by
        editing this list -- not by slipping past it."""
        for role_id in _DELIBERATELY_UNCURATED:
            assert _service_weights(curated, role_id) == {}, (
                f"role {role_id} is on the deliberately-uncurated list but now resolves weights"
            )

    def test_uncurated_roles_remain_selectable_rather_than_hidden(self, curated):
        """Consolidation was not approved, so an unservable role stays visible and answers
        honestly -- it is never deprecated or removed to tidy the coverage number."""
        statuses = dict(
            _rows(
                curated,
                "SELECT id, status FROM roles WHERE id IN :ids",
                {"ids": tuple(_DELIBERATELY_UNCURATED)},
            )
        )
        assert len(statuses) == len(_DELIBERATELY_UNCURATED)
        assert set(statuses.values()) == {"active"}

    def test_no_role_status_or_redirect_changed(self, before, migration_target):
        baseline = _rows(
            before, "SELECT id, status, canonical_role_id FROM roles ORDER BY id"
        )
        command.upgrade(_alembic_config(), _B3_REVISION)
        after = _rows(
            migration_target, "SELECT id, status, canonical_role_id FROM roles ORDER BY id"
        )
        assert after == baseline

    def test_no_learning_resource_is_added_changed_or_deactivated(self, before, migration_target):
        """Curation describes what a role needs. It must never invent something to study."""
        baseline = _rows(
            before,
            "SELECT id, url, skill_name_folded, is_active FROM learning_resources ORDER BY id",
        )
        command.upgrade(_alembic_config(), _B3_REVISION)
        after = _rows(
            migration_target,
            "SELECT id, url, skill_name_folded, is_active FROM learning_resources ORDER BY id",
        )
        assert after == baseline

    def test_no_vocabulary_entry_or_alias_is_added(self, before, migration_target):
        baseline = (
            _rows(before, "SELECT id, key, canonical_name, status FROM skill_vocabulary ORDER BY id"),
            _rows(before, "SELECT id, alias_folded FROM skill_aliases ORDER BY id"),
        )
        command.upgrade(_alembic_config(), _B3_REVISION)
        after = (
            _rows(migration_target, "SELECT id, key, canonical_name, status FROM skill_vocabulary ORDER BY id"),
            _rows(migration_target, "SELECT id, alias_folded FROM skill_aliases ORDER BY id"),
        )
        assert after == baseline


class TestRollback:
    def test_downgrade_restores_the_exact_prior_state(self, before, migration_target):
        baseline_rows = _fingerprint(before)
        baseline_versions = _versions(before)
        command.upgrade(_alembic_config(), _B3_REVISION)
        assert _fingerprint(migration_target) != baseline_rows
        command.downgrade(_alembic_config(), _ALIASES_REVISION)
        assert _fingerprint(migration_target) == baseline_rows
        assert _versions(migration_target) == baseline_versions

    def test_downgrade_leaves_the_curated_roles_unmeasurable_again(self, curated):
        command.downgrade(_alembic_config(), _ALIASES_REVISION)
        for role_id in _B3_ROLE_IDS:
            assert _service_weights(curated, role_id) == {}

    def test_rerunning_the_upgrade_inserts_nothing_twice(self, curated, migration_target):
        """The uniqueness constraint would abort a blind re-insert, so the revision guards on
        existing version 2 rows. Proven by downgrading only the stamp and re-running."""
        fingerprint = _fingerprint(migration_target)
        command.downgrade(_alembic_config(), _ALIASES_REVISION)
        command.upgrade(_alembic_config(), _B3_REVISION)
        assert _fingerprint(migration_target) == fingerprint

    def test_upgrade_downgrade_upgrade_is_stable(self, curated, migration_target):
        fingerprint = _fingerprint(migration_target)
        versions = _versions(migration_target)
        command.downgrade(_alembic_config(), _ALIASES_REVISION)
        command.upgrade(_alembic_config(), _B3_REVISION)
        assert _fingerprint(migration_target) == fingerprint
        assert _versions(migration_target) == versions
