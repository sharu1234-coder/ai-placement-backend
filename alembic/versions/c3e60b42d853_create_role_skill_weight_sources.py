"""create role skill weight sources

TALVIORA AI M5.1 Phase C. One new table, plus a backfill of the existing 63 weights as an
immutable version 1. `role_skill_weights` itself is not read from except to copy, and is never
written to, altered or dropped by this migration.

Why curated weights must live here rather than in role_skill_weights: the seed migration
6043737942f3 has an unqualified downgrade --

    def downgrade() -> None:
        conn = op.get_bind()
        conn.execute(weights_table.delete())

-- which removes every row in that table, not only the rows it inserted. A curated weight
written there would be destroyed silently by any downgrade past that revision. Keeping curated
content in its own table makes that class of loss structurally impossible.

Confidence bands are the seed author's assessment, not a later guess. 6043737942f3's own
comment reads: "SDE / Data Analyst / Data Scientist / Data Engineer skill lists are taken
directly from PROJECT_HANDOFF.md section 5. The remaining 7 roles have no skill breakdown in
the doc ('starting points, not fixed' / 'keep role weights configurable') -- these are a
reasonable first pass, easily adjusted later via this same table." Those four roles therefore
carry `medium`; the other seven carry `low`.

Roles are matched by NAME, not by id, because ids are environment-specific while the seed
migration's provenance statement is about named roles.

Revision ID: c3e60b42d853
Revises: b2d5fa31c742
Create Date: 2026-12-27
"""
import datetime
from typing import Sequence, Union

import sqlalchemy as sa

from alembic import op

revision: str = "c3e60b42d853"
down_revision: Union[str, None] = "b2d5fa31c742"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

# The date 6043737942f3 was authored -- when these weights were actually asserted.
_SEED_OBSERVED_AT = datetime.date(2026, 8, 22)
_SEED_SOURCE_REF = "alembic:6043737942f3"
_DOC_SOURCE_REF = "alembic:6043737942f3; PROJECT_HANDOFF.md section 5"

# Named in 6043737942f3's comment as having come from the handoff document rather than from a
# first pass.
_DOCUMENTED_ROLES = frozenset({"SDE", "Data Analyst", "Data Scientist", "Data Engineer"})

_DOCUMENTED_NOTE = (
    "Seeded 2026-08-22. Skill list taken from PROJECT_HANDOFF.md section 5 per the seed "
    "migration's own comment."
)
_FIRST_PASS_NOTE = (
    "Seeded 2026-08-22. The seed migration records no skill breakdown in the source document "
    'for this role and describes these values as "a reasonable first pass, easily adjusted '
    'later".'
)


def _fold(value: str) -> str:
    """Must stay identical to services.skill_vocabulary.fold_skill_name."""
    return " ".join(value.split()).casefold()


def _slugify(value: str) -> str:
    """A key for skill_vocabulary.key, which is String(60).

    Truncated to 56 so the de-duplication suffix below still fits. SQLite ignores a VARCHAR
    length; PostgreSQL rejects the insert outright, so an untruncated key would turn a
    skill name longer than 60 characters into a migration failure in production only.
    """
    out = []
    for ch in value:
        out.append(ch.lower() if (ch.isalnum() or ch == "_") else "_")
    return ("_".join("".join(out).split("_")) or "skill")[:56]


def upgrade() -> None:
    op.create_table(
        "role_skill_weight_sources",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("role_id", sa.Integer(), nullable=False),
        sa.Column("canonical_skill_id", sa.Integer(), nullable=False),
        sa.Column("skill_name", sa.String(length=100), nullable=False),
        sa.Column("assessment_type", sa.String(length=20), nullable=False),
        sa.Column("weight", sa.Float(), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("provenance", sa.String(length=20), nullable=False),
        sa.Column("source_ref", sa.String(length=200), nullable=True),
        sa.Column("observed_at", sa.Date(), nullable=False),
        sa.Column("evidence_notes", sa.Text(), nullable=True),
        sa.Column("confidence_band", sa.String(length=10), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(["role_id"], ["roles.id"]),
        sa.ForeignKeyConstraint(["canonical_skill_id"], ["skill_vocabulary.id"]),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "role_id", "canonical_skill_id", "version", name="uq_role_skill_weight_source_version"
        ),
        sa.CheckConstraint("weight > 0 AND weight <= 1", name="ck_role_skill_weight_source_weight_range"),
        sa.CheckConstraint("version >= 1", name="ck_role_skill_weight_source_version_positive"),
    )
    op.create_index("ix_role_skill_weight_sources_role_id", "role_skill_weight_sources", ["role_id"])
    op.create_index(
        "ix_role_skill_weight_sources_canonical_skill_id", "role_skill_weight_sources", ["canonical_skill_id"]
    )
    op.create_index("ix_role_skill_weight_sources_version", "role_skill_weight_sources", ["version"])

    conn = op.get_bind()
    now = datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None)

    alias_to_canonical = {
        row[0]: row[1]
        for row in conn.execute(sa.text("SELECT alias_folded, canonical_skill_id FROM skill_aliases")).fetchall()
    }
    existing_keys = {row[0] for row in conn.execute(sa.text("SELECT key FROM skill_vocabulary")).fetchall()}

    weights = conn.execute(
        sa.text(
            "SELECT w.role_id, r.name, w.skill, w.weight, w.assessment_type "
            "FROM role_skill_weights w JOIN roles r ON r.id = w.role_id "
            "ORDER BY w.role_id, w.skill"
        )
    ).fetchall()

    rows = []
    for role_id, role_name, skill, weight, assessment_type in weights:
        folded = _fold(skill)
        canonical_id = alias_to_canonical.get(folded)
        if canonical_id is None:
            # A weight whose skill string the seeded vocabulary does not know. Rather than drop
            # the weight (silent data loss) or abort the migration (blocking an environment
            # this repository cannot inspect), promote the string to a canonical entry and
            # record it. canonical_skill_id is NOT NULL here precisely so every version-1 row
            # is attributable.
            key = _slugify(skill)
            suffix = 2
            while key in existing_keys:
                key = f"{_slugify(skill)}_{suffix}"
                suffix += 1
            existing_keys.add(key)
            conn.execute(
                sa.text(
                    "INSERT INTO skill_vocabulary "
                    "(key, canonical_name, assessment_type, provenance, status, notes, created_at) "
                    "VALUES (:key, :name, :atype, 'seeded', 'active', :notes, :created_at)"
                ),
                {
                    "key": key,
                    "name": skill,
                    "atype": assessment_type,
                    "notes": "Promoted during the version-1 backfill: present in role_skill_weights "
                    "but absent from the seeded vocabulary.",
                    "created_at": now,
                },
            )
            canonical_id = conn.execute(
                sa.text("SELECT id FROM skill_vocabulary WHERE key = :key"), {"key": key}
            ).scalar_one()
            conn.execute(
                sa.text(
                    "INSERT INTO skill_aliases (canonical_skill_id, alias, alias_folded, source, created_at) "
                    "VALUES (:cid, :alias, :folded, 'db_weight', :created_at)"
                ),
                {"cid": canonical_id, "alias": skill, "folded": folded, "created_at": now},
            )
            alias_to_canonical[folded] = canonical_id

        documented = role_name in _DOCUMENTED_ROLES
        rows.append(
            {
                "role_id": role_id,
                "canonical_skill_id": canonical_id,
                "skill_name": skill,
                "assessment_type": assessment_type,
                "weight": weight,
                "version": 1,
                "provenance": "seeded",
                "source_ref": _DOC_SOURCE_REF if documented else _SEED_SOURCE_REF,
                "observed_at": _SEED_OBSERVED_AT,
                "evidence_notes": _DOCUMENTED_NOTE if documented else _FIRST_PASS_NOTE,
                "confidence_band": "medium" if documented else "low",
                "created_at": now,
            }
        )

    if rows:
        conn.execute(
            sa.text(
                "INSERT INTO role_skill_weight_sources "
                "(role_id, canonical_skill_id, skill_name, assessment_type, weight, version, provenance, "
                " source_ref, observed_at, evidence_notes, confidence_band, created_at) "
                "VALUES (:role_id, :canonical_skill_id, :skill_name, :assessment_type, :weight, :version, "
                " :provenance, :source_ref, :observed_at, :evidence_notes, :confidence_band, :created_at)"
            ),
            rows,
        )


def downgrade() -> None:
    # role_skill_weights is untouched by this migration, so dropping this table loses nothing
    # that is not still present there.
    op.drop_index("ix_role_skill_weight_sources_version", table_name="role_skill_weight_sources")
    op.drop_index(
        "ix_role_skill_weight_sources_canonical_skill_id", table_name="role_skill_weight_sources"
    )
    op.drop_index("ix_role_skill_weight_sources_role_id", table_name="role_skill_weight_sources")
    op.drop_table("role_skill_weight_sources")
