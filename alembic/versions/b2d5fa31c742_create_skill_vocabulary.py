"""create skill vocabulary

TALVIORA AI M5.1 Phase B. Two new tables plus one nullable column on `skills`. Nothing
existing is altered or rewritten.

Seeded from the 42 distinct skill strings already present in role_skill_weights, and from
nothing else. That bound is deliberate. Career Path's ROLE_FAMILIES contributes 73 further
strings, but they are display prose rather than skill names -- 15 are disjunctions
("Power BI or Tableau", "AWS/GCP/Azure"), 8 carry parenthetical qualifiers ("Docker (basics)"),
8 are composites ("Statistics & Probability"), and 2 are indefinite placeholders with no
referent at all ("A prototyping tool", "An HRIS platform"). Turning those into canonical
skills requires per-role curation judgement, which belongs to the reviewed curation step, not
to a migration.

Seeding from the weight data is sound because assessment_type is already a 1:1 function of
skill across all 63 existing rows: no skill carries two different assessment types, so each
canonical entry has exactly one defensible type.

Four synonym merges are applied, each verified against the data first: no single role holds
both members of any pair, so every merge is weight-safe and no role needs a weight arbitrated
between two competing values.

  Networking            <- Networks           (roles 8, 9 / roles 1, 11)
  Cloud Platforms       <- Cloud              (role 9 / roles 4, 8)
  Databases             <- DBMS               (role 7 / role 1, both already assessment_type sql)
  Security Fundamentals <- Security basics    (role 11 / role 9)

Two look-alike pairs are deliberately NOT merged, per the approved instruction not to merge
skills merely because their names resemble one another:

  Machine Learning vs ML systems -- the modelling discipline vs MLOps/systems engineering.
      Each is weighted 1.0 on a different role precisely because it is that role's defining
      skill; merging them would erase what separates a Data Scientist from an ML Engineer.
  Statistics vs Probability -- ROLE_FAMILIES bundles these as "Statistics & Probability";
      the weight data splits them, and the split is the more precise model.

Revision ID: b2d5fa31c742
Revises: a1c4e9f20b31
Create Date: 2026-12-27
"""
import datetime
from typing import Sequence, Union

import sqlalchemy as sa

from alembic import op

revision: str = "b2d5fa31c742"
down_revision: Union[str, None] = "a1c4e9f20b31"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_NOT_MERGED_ML = (
    "Deliberately distinct from ML systems: the modelling discipline, not the systems/MLOps "
    "engineering around it. Both are weighted 1.0 on different roles."
)
_NOT_MERGED_MLSYS = (
    "Deliberately distinct from Machine Learning: systems/MLOps engineering around a model, "
    "not the modelling discipline itself."
)
_NOT_MERGED_STATS = "Deliberately distinct from Probability, which ROLE_FAMILIES bundles and the weight data splits."
_NOT_MERGED_PROB = "Deliberately distinct from Statistics, which ROLE_FAMILIES bundles and the weight data splits."

# (key, canonical_name, assessment_type, notes)
_CANONICAL: tuple[tuple[str, str, str, str | None], ...] = (
    ("analytics_case_studies", "Analytics case studies", "case_study", None),
    ("apis", "APIs", "technical", None),
    ("aptitude", "Aptitude", "aptitude", None),
    ("automation_basics", "Automation basics", "coding", None),
    ("case_studies", "Case studies", "case_study", None),
    ("ci_cd", "CI/CD", "technical", None),
    ("cloud_platforms", "Cloud Platforms", "technical", 'Canonical for the "Cloud" / "Cloud platforms" pair.'),
    ("common_vulnerabilities", "Common vulnerabilities", "technical", None),
    ("containers", "Containers", "technical", None),
    ("data_interpretation", "Data interpretation", "case_study", None),
    ("data_warehousing", "Data warehousing", "technical", None),
    ("databases", "Databases", "sql", 'Canonical for "DBMS"; both rows already used assessment_type sql.'),
    ("dsa", "DSA", "coding", None),
    ("etl", "ETL", "technical", None),
    ("excel", "Excel", "tool", None),
    ("html_css", "HTML/CSS", "technical", None),
    ("infrastructure_as_code", "Infrastructure as code", "technical", None),
    ("javascript", "JavaScript", "coding", None),
    ("linux", "Linux", "technical", None),
    ("machine_learning", "Machine Learning", "technical", _NOT_MERGED_ML),
    ("ml_systems", "ML systems", "technical", _NOT_MERGED_MLSYS),
    ("model_deployment", "Model deployment", "technical", None),
    ("model_evaluation", "Model evaluation", "technical", None),
    ("networking", "Networking", "technical", 'Canonical for the "Networking" / "Networks" pair.'),
    ("oop", "OOP", "technical", None),
    ("os", "OS", "technical", None),
    ("pipelines", "Pipelines", "technical", None),
    ("power_bi", "Power BI", "tool", None),
    ("probability", "Probability", "statistics", _NOT_MERGED_PROB),
    ("python", "Python", "coding", None),
    ("requirements_analysis", "Requirements analysis", "technical", None),
    ("scripting", "Scripting", "coding", None),
    ("security_fundamentals", "Security Fundamentals", "technical", 'Canonical for "Security basics".'),
    ("spark", "Spark", "technical", None),
    ("sql", "SQL", "sql", None),
    ("statistics", "Statistics", "statistics", _NOT_MERGED_STATS),
    ("test_design", "Test design", "case_study", None),
    ("testing_fundamentals", "Testing fundamentals", "technical", None),
)

# (alias_as_observed, canonical_key). Every one of the 42 strings observed in
# role_skill_weights appears here, so resolution of existing data never falls through.
_ALIASES: tuple[tuple[str, str], ...] = (
    ("Analytics case studies", "analytics_case_studies"),
    ("APIs", "apis"),
    ("Aptitude", "aptitude"),
    ("Automation basics", "automation_basics"),
    ("Case studies", "case_studies"),
    ("CI/CD", "ci_cd"),
    ("Cloud", "cloud_platforms"),
    ("Cloud platforms", "cloud_platforms"),
    ("Common vulnerabilities", "common_vulnerabilities"),
    ("Containers", "containers"),
    ("Data interpretation", "data_interpretation"),
    ("Data warehousing", "data_warehousing"),
    ("Databases", "databases"),
    ("DBMS", "databases"),
    ("DSA", "dsa"),
    ("ETL", "etl"),
    ("Excel", "excel"),
    ("HTML/CSS", "html_css"),
    ("Infrastructure as code", "infrastructure_as_code"),
    ("JavaScript", "javascript"),
    ("Linux", "linux"),
    ("Machine Learning", "machine_learning"),
    ("ML systems", "ml_systems"),
    ("Model deployment", "model_deployment"),
    ("Model evaluation", "model_evaluation"),
    ("Networking", "networking"),
    ("Networks", "networking"),
    ("OOP", "oop"),
    ("OS", "os"),
    ("Pipelines", "pipelines"),
    ("Power BI", "power_bi"),
    ("Probability", "probability"),
    ("Python", "python"),
    ("Requirements analysis", "requirements_analysis"),
    ("Scripting", "scripting"),
    ("Security basics", "security_fundamentals"),
    ("Security fundamentals", "security_fundamentals"),
    ("Spark", "spark"),
    ("SQL", "sql"),
    ("Statistics", "statistics"),
    ("Test design", "test_design"),
    ("Testing fundamentals", "testing_fundamentals"),
)


def _fold(value: str) -> str:
    """The stored lookup key. Must stay identical to services.skill_vocabulary.fold_skill_name."""
    return " ".join(value.split()).casefold()


def upgrade() -> None:
    vocabulary = op.create_table(
        "skill_vocabulary",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("key", sa.String(length=60), nullable=False),
        sa.Column("canonical_name", sa.String(length=100), nullable=False),
        sa.Column("assessment_type", sa.String(length=20), nullable=False),
        sa.Column("provenance", sa.String(length=20), nullable=False),
        sa.Column("status", sa.String(length=20), nullable=False),
        sa.Column("notes", sa.String(length=500), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("key", name="uq_skill_vocabulary_key"),
    )

    op.create_table(
        "skill_aliases",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("canonical_skill_id", sa.Integer(), nullable=False),
        sa.Column("alias", sa.String(length=100), nullable=False),
        sa.Column("alias_folded", sa.String(length=100), nullable=False),
        sa.Column("source", sa.String(length=20), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(["canonical_skill_id"], ["skill_vocabulary.id"]),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("alias_folded", name="uq_skill_alias_folded"),
    )
    op.create_index("ix_skill_aliases_canonical_skill_id", "skill_aliases", ["canonical_skill_id"])
    op.create_index("ix_skill_aliases_alias_folded", "skill_aliases", ["alias_folded"])

    # Naive UTC: the column is TIMESTAMP WITHOUT TIME ZONE, and an aware value round-trips
    # differently on SQLite and PostgreSQL.
    now = datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None)

    op.bulk_insert(
        vocabulary,
        [
            {
                "key": key,
                "canonical_name": name,
                "assessment_type": assessment_type,
                "provenance": "seeded",
                "status": "active",
                "notes": notes,
                "created_at": now,
            }
            for key, name, assessment_type, notes in _CANONICAL
        ],
    )

    # Ids are assigned by the database, so the alias rows are built from a read-back rather
    # than from an assumed ordering.
    conn = op.get_bind()
    key_to_id = {
        row[0]: row[1] for row in conn.execute(sa.text("SELECT key, id FROM skill_vocabulary")).fetchall()
    }
    conn.execute(
        sa.text(
            "INSERT INTO skill_aliases (canonical_skill_id, alias, alias_folded, source, created_at) "
            "VALUES (:canonical_skill_id, :alias, :alias_folded, :source, :created_at)"
        ),
        [
            {
                "canonical_skill_id": key_to_id[key],
                "alias": alias,
                "alias_folded": _fold(alias),
                "source": "db_weight",
                "created_at": now,
            }
            for alias, key in _ALIASES
        ],
    )

    # Nullable by design: a student may claim a skill the vocabulary has never seen, and
    # skills.name stays the authoritative free text either way. batch_alter_table because
    # SQLite cannot ADD CONSTRAINT.
    with op.batch_alter_table("skills", schema=None) as batch_op:
        batch_op.add_column(sa.Column("canonical_skill_id", sa.Integer(), nullable=True))
        batch_op.create_foreign_key(
            "fk_skills_canonical_skill_id",
            "skill_vocabulary",
            ["canonical_skill_id"],
            ["id"],
        )

    op.create_index("ix_skills_canonical_skill_id", "skills", ["canonical_skill_id"])


def downgrade() -> None:
    op.drop_index("ix_skills_canonical_skill_id", table_name="skills")
    with op.batch_alter_table("skills", schema=None) as batch_op:
        batch_op.drop_constraint("fk_skills_canonical_skill_id", type_="foreignkey")
        batch_op.drop_column("canonical_skill_id")

    op.drop_index("ix_skill_aliases_alias_folded", table_name="skill_aliases")
    op.drop_index("ix_skill_aliases_canonical_skill_id", table_name="skill_aliases")
    op.drop_table("skill_aliases")
    op.drop_table("skill_vocabulary")
