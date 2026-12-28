"""M5.3 Phase B1: the role coverage report.

The report exists so that "every active role has an explicit coverage status" is a fact about
the database rather than a claim in a document. These tests pin the two things that would make
it worthless: over-claiming (reporting curation a role is not actually reading) and
under-reporting (calling a role covered when the student's screen would still be empty).
"""

import datetime

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.database.base import Base
from app.models.learning_resource import (
    RESOURCE_TYPE_DOCUMENTATION,
    VERIFICATION_CURATED,
    LearningResource,
)
from app.models.role import ROLE_STATUS_ACTIVE, ROLE_STATUS_DEPRECATED, ROLE_STATUS_NOT_A_ROLE, Role
from app.models.role_skill_weight import RoleSkillWeight
from app.models.role_skill_weight_source import (
    CONFIDENCE_LOW,
    WEIGHT_PROVENANCE_CURATED,
    WEIGHT_PROVENANCE_SEEDED,
    RoleSkillWeightSource,
)
from app.models.skill_vocabulary import SkillAlias, SkillVocabulary
from app.services import role_coverage, skill_vocabulary


@pytest.fixture()
def db():
    engine = create_engine(
        "sqlite:///:memory:", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    Base.metadata.create_all(bind=engine)
    session = sessionmaker(bind=engine)()
    yield session
    session.close()


def _role(db, name, *, status=ROLE_STATUS_ACTIVE, version=1, **kwargs) -> Role:
    role = Role(name=name, category="Engineering", status=status, active_weight_version=version, **kwargs)
    db.add(role)
    db.commit()
    db.refresh(role)
    return role


def _skill(db, key, name) -> SkillVocabulary:
    entry = SkillVocabulary(key=key, canonical_name=name, assessment_type="technical")
    db.add(entry)
    db.commit()
    db.refresh(entry)
    return entry


def _alias(db, skill, alias) -> None:
    """Resolution is alias-table driven -- a canonical entry alone resolves nothing."""
    db.add(
        SkillAlias(
            canonical_skill_id=skill.id,
            alias=alias,
            alias_folded=skill_vocabulary.fold_skill_name(alias),
        )
    )
    db.commit()


def _weight(db, role, skill, *, version, provenance, weight=0.9) -> None:
    db.add(
        RoleSkillWeightSource(
            role_id=role.id,
            canonical_skill_id=skill.id,
            skill_name=skill.canonical_name,
            assessment_type="technical",
            weight=weight,
            version=version,
            provenance=provenance,
            observed_at=datetime.date(2026, 12, 28),
            confidence_band=CONFIDENCE_LOW,
        )
    )
    db.commit()


def _resource(db, skill, *, title, url) -> None:
    db.add(
        LearningResource(
            canonical_skill_id=skill.id,
            skill_name=skill.canonical_name,
            skill_name_folded=skill.canonical_name.casefold(),
            title=title,
            provider="Example",
            url=url,
            url_host="example.org",
            resource_type=RESOURCE_TYPE_DOCUMENTATION,
            difficulty="beginner",
            language="en",
            pricing="free",
            verification_status=VERIFICATION_CURATED,
            provenance="curated",
            is_active=True,
        )
    )
    db.commit()


class TestCoverageStatus:
    def test_a_role_with_no_weights_anywhere_is_none(self, db):
        _role(db, "Mechanical Engineer")

        (item,) = role_coverage.selectable_coverage(db)

        assert item.coverage == role_coverage.COVERAGE_NONE
        assert item.weight_count == 0
        assert item.is_measurable is False
        assert item.is_learning_ready is False

    def test_a_role_reading_a_seeded_version_is_not_reported_as_curated(self, db):
        role = _role(db, "SDE", version=1)
        skill = _skill(db, "dsa", "DSA")
        _weight(db, role, skill, version=1, provenance=WEIGHT_PROVENANCE_SEEDED)

        (item,) = role_coverage.selectable_coverage(db)

        assert item.coverage == role_coverage.COVERAGE_SEEDED
        assert item.weight_count == 1

    def test_curation_the_role_is_not_reading_is_reported_as_unused_not_as_coverage(self, db):
        """The exact state M5.1 left behind: version 2 exists, every role still reads 1."""
        role = _role(db, "SDE", version=1)
        skill = _skill(db, "dsa", "DSA")
        _weight(db, role, skill, version=1, provenance=WEIGHT_PROVENANCE_SEEDED)
        _weight(db, role, skill, version=2, provenance=WEIGHT_PROVENANCE_CURATED)

        (item,) = role_coverage.selectable_coverage(db)

        # Reported at what it reads, not at the best version that happens to exist for it.
        assert item.coverage == role_coverage.COVERAGE_SEEDED
        assert item.available_versions == (1, 2)
        assert item.has_unused_curation is True

    def test_a_promoted_role_is_reported_as_curated(self, db):
        role = _role(db, "UI/UX Designer", version=2)
        skill = _skill(db, "figma", "Figma")
        _weight(db, role, skill, version=2, provenance=WEIGHT_PROVENANCE_CURATED)

        (item,) = role_coverage.selectable_coverage(db)

        assert item.coverage == role_coverage.COVERAGE_CURATED
        assert item.has_unused_curation is False

    def test_a_role_served_only_by_the_legacy_table_says_so(self, db):
        """`get_versioned_role_skill_weights` falls back to `role_skill_weights`, so such a role
        really is measurable -- but calling it curated would overstate the evidence."""
        role = _role(db, "Data Engineer", version=1)
        db.add(RoleSkillWeight(role_id=role.id, skill="ETL", weight=0.9, assessment_type="technical"))
        db.commit()

        (item,) = role_coverage.selectable_coverage(db)

        assert item.coverage == role_coverage.COVERAGE_LEGACY
        assert item.is_measurable is True

    def test_a_mixed_version_is_reported_at_its_weakest_row(self, db):
        role = _role(db, "Hybrid", version=1)
        curated = _skill(db, "dsa", "DSA")
        seeded = _skill(db, "oop", "OOP")
        _weight(db, role, curated, version=1, provenance=WEIGHT_PROVENANCE_CURATED)
        _weight(db, role, seeded, version=1, provenance=WEIGHT_PROVENANCE_SEEDED)

        (item,) = role_coverage.selectable_coverage(db)

        assert item.coverage == role_coverage.COVERAGE_SEEDED


class TestLearningReadiness:
    def test_weights_without_resources_are_measurable_but_not_learning_ready(self, db):
        """The gap this milestone is about: the role resolves, the screen is still empty."""
        role = _role(db, "Business Analyst", version=1)
        skill = _skill(db, "aptitude", "Aptitude")
        _weight(db, role, skill, version=1, provenance=WEIGHT_PROVENANCE_SEEDED)

        (item,) = role_coverage.selectable_coverage(db)

        assert item.is_measurable is True
        assert item.is_learning_ready is False
        assert item.unresourced_skills == ("Aptitude",)
        assert item.resourced_skills == ()

    def test_a_resourced_skill_makes_the_role_learning_ready(self, db):
        role = _role(db, "SDE", version=1)
        skill = _skill(db, "dsa", "DSA")
        _weight(db, role, skill, version=1, provenance=WEIGHT_PROVENANCE_SEEDED)
        _resource(db, skill, title="DSA primer", url="https://example.org/dsa")

        (item,) = role_coverage.selectable_coverage(db)

        assert item.is_learning_ready is True
        assert item.resourced_skills == ("DSA",)
        assert item.unresourced_skills == ()

    def test_partial_resourcing_reports_both_halves(self, db):
        role = _role(db, "Data Analyst", version=1)
        covered = _skill(db, "sql", "SQL")
        bare = _skill(db, "case_studies", "Case studies")
        _weight(db, role, covered, version=1, provenance=WEIGHT_PROVENANCE_SEEDED, weight=1.0)
        _weight(db, role, bare, version=1, provenance=WEIGHT_PROVENANCE_SEEDED, weight=0.5)
        _resource(db, covered, title="SQL tutorial", url="https://example.org/sql")

        (item,) = role_coverage.selectable_coverage(db)

        assert item.is_learning_ready is True
        assert item.resourced_skills == ("SQL",)
        assert item.unresourced_skills == ("Case studies",)

    def test_skills_are_named_in_the_roles_vocabulary_not_the_catalogues(self, db):
        """A resource curated as "Databases" serving a requirement recorded as "DBMS" must not
        rename the student's requirement. Guards the alias-resolution path specifically.

        This is the live shape of the data, not a contrived one: M5.1 deliberately refused to
        rename DBMS -> Databases because `{dbms}` and `{databases}` share no tokens, so a rename
        would stop matching evidence a student had already earned. The requirement therefore
        keeps the name it was measured under while `canonical_skill_id` points at Databases.
        """
        role = _role(db, "SDE", version=1)
        databases = _skill(db, "databases", "Databases")
        _alias(db, databases, "DBMS")
        _weight(db, role, databases, version=1, provenance=WEIGHT_PROVENANCE_SEEDED)
        db.query(RoleSkillWeightSource).filter(
            RoleSkillWeightSource.role_id == role.id
        ).update({"skill_name": "DBMS"})
        db.commit()
        _resource(db, databases, title="Database docs", url="https://example.org/db")

        (item,) = role_coverage.selectable_coverage(db)

        assert item.resourced_skills == ("DBMS",)
        assert item.unresourced_skills == ()

    def test_no_resources_flag_skips_the_resource_half_entirely(self, db):
        role = _role(db, "SDE", version=1)
        skill = _skill(db, "dsa", "DSA")
        _weight(db, role, skill, version=1, provenance=WEIGHT_PROVENANCE_SEEDED)

        (item,) = role_coverage.selectable_coverage(db, include_resources=False)

        assert item.is_measurable is True
        assert item.resourced_skills == ()
        assert item.unresourced_skills == ()


class TestScopeAndSummary:
    def test_selectable_coverage_excludes_deprecated_and_not_a_role(self, db):
        _role(db, "SDE")
        _role(db, "ML Engineer", status=ROLE_STATUS_DEPRECATED)
        _role(db, "Core Engineering", status=ROLE_STATUS_NOT_A_ROLE)

        names = [item.role_name for item in role_coverage.selectable_coverage(db)]

        assert names == ["SDE"]

    def test_full_coverage_includes_them_and_the_summary_still_excludes_them(self, db):
        _role(db, "SDE")
        _role(db, "ML Engineer", status=ROLE_STATUS_DEPRECATED)
        _role(db, "Consulting", status=ROLE_STATUS_NOT_A_ROLE)

        report = role_coverage.full_coverage(db)
        summary = role_coverage.summarise(report, total_roles=len(report))

        assert len(report) == 3
        # Ratios are over selectable roles only: a category seeded in by mistake was never
        # meant to be measurable, so counting it as uncovered would overstate the gap.
        assert summary.total_roles == 3
        assert summary.selectable_roles == 1
        assert summary.unmeasurable == 1

    def test_summary_counts_unused_curation(self, db):
        role = _role(db, "SDE", version=1)
        skill = _skill(db, "dsa", "DSA")
        _weight(db, role, skill, version=1, provenance=WEIGHT_PROVENANCE_SEEDED)
        _weight(db, role, skill, version=2, provenance=WEIGHT_PROVENANCE_CURATED)

        summary = role_coverage.summarise(role_coverage.selectable_coverage(db))

        assert summary.with_unused_curation == 1
        assert summary.measurable == 1
        assert summary.learning_ready == 0


class TestIntegrityProblems:
    def test_a_clean_database_reports_nothing(self, db):
        role = _role(db, "SDE", version=1)
        skill = _skill(db, "dsa", "DSA")
        _weight(db, role, skill, version=1, provenance=WEIGHT_PROVENANCE_SEEDED)

        assert role_coverage.integrity_problems(db) == []

    def test_a_role_reading_an_uncurated_version_is_a_fault(self, db):
        role = _role(db, "SDE", version=3)
        skill = _skill(db, "dsa", "DSA")
        _weight(db, role, skill, version=1, provenance=WEIGHT_PROVENANCE_SEEDED)

        (problem,) = role_coverage.integrity_problems(db)

        assert "version 3" in problem
        assert "[1]" in problem

    def test_a_role_with_no_weights_at_all_is_not_a_fault(self, db):
        """Thin content is a curation gap, not a structural defect -- `--strict` must not fail
        a build over the 54 roles this milestone exists to fill."""
        _role(db, "Mechanical Engineer", version=1)

        assert role_coverage.integrity_problems(db) == []

    def test_a_not_a_role_row_carrying_weights_is_a_fault(self, db):
        role = _role(db, "Core Engineering", status=ROLE_STATUS_NOT_A_ROLE)
        skill = _skill(db, "dsa", "DSA")
        _weight(db, role, skill, version=1, provenance=WEIGHT_PROVENANCE_SEEDED)

        problems = role_coverage.integrity_problems(db)

        assert any("not_a_role but carries skill weights" in problem for problem in problems)
