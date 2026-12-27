"""Versioned, provenanced role skill weights (M5.1 Phase C).

Why this is a separate table rather than columns on `role_skill_weights`:

  1. The seed migration that populated `role_skill_weights` has an unqualified downgrade --
     `conn.execute(weights_table.delete())` in alembic 6043737942f3 -- which removes EVERY row
     in that table, not only the rows it inserted. A curated weight written there would be
     silently destroyed by any downgrade past that revision. Keeping curated content in its own
     table makes that class of loss structurally impossible.

  2. Every current reader (skill_graph.get_role_skill_weights_by_role_id, and through it
     career_decision_service, career_strategy.targets and role_context's fallback) keeps
     reading `role_skill_weights` unchanged. Version 1 here is a faithful copy of that table,
     so no live calculation moves when this milestone lands.

`skill_name` and `assessment_type` are snapshotted onto each row rather than joined from
`skill_vocabulary`. That is deliberate: a version records what was asserted at a point in
time, so a later vocabulary decision -- merging an alias, renaming a canonical skill --
must not retroactively alter what an older version said. Historical accuracy is therefore a
property of the schema, not a convention callers have to remember.
"""

import datetime
from typing import Optional

from sqlalchemy import CheckConstraint, Date, DateTime, Float, ForeignKey, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.database.base import Base

# How a weight came to exist.
#   seeded  -- the original August 2026 seed (alembic 6043737942f3), preserved as version 1.
#   curated -- a human curation decision, with evidence recorded on the row.
#   derived -- reserved for a future milestone that derives weights from an externally sourced
#              job-listing corpus. Defined here so that milestone needs no schema change;
#              unreachable in M5.1, because no listing corpus exists and no job provider is
#              enabled (product-owner decision D-7).
WEIGHT_PROVENANCE_SEEDED = "seeded"
WEIGHT_PROVENANCE_CURATED = "curated"
WEIGHT_PROVENANCE_DERIVED = "derived"
WEIGHT_PROVENANCES = (WEIGHT_PROVENANCE_SEEDED, WEIGHT_PROVENANCE_CURATED, WEIGHT_PROVENANCE_DERIVED)

# How much the evidence behind a weight is actually worth. Recorded honestly rather than
# flatteringly: the seed migration's own comment states that roles 1-4 took their skill lists
# from PROJECT_HANDOFF.md section 5, while "the remaining 7 roles have no skill breakdown in
# the doc ... these are a reasonable first pass". Those are the author's words, and they are
# what the seeded bands below reflect.
CONFIDENCE_HIGH = "high"
CONFIDENCE_MEDIUM = "medium"
CONFIDENCE_LOW = "low"
CONFIDENCE_BANDS = (CONFIDENCE_HIGH, CONFIDENCE_MEDIUM, CONFIDENCE_LOW)

# The seven-point scale the existing data already uses. All 63 seeded weights fall on exactly
# these values, so this is the model's real scale rather than a continuum that happens to be
# sparsely populated -- and a coarse scale is honestly matched to evidence this thin.
WEIGHT_SCALE = (1.0, 0.9, 0.8, 0.7, 0.6, 0.5, 0.4)


class RoleSkillWeightSource(Base):
    __tablename__ = "role_skill_weight_sources"
    __table_args__ = (
        # One weight per (role, skill, version). Re-curating a skill means a new version, never
        # a second row inside an existing one.
        UniqueConstraint("role_id", "canonical_skill_id", "version", name="uq_role_skill_weight_source_version"),
        CheckConstraint("weight > 0 AND weight <= 1", name="ck_role_skill_weight_source_weight_range"),
        CheckConstraint("version >= 1", name="ck_role_skill_weight_source_version_positive"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    role_id: Mapped[int] = mapped_column(ForeignKey("roles.id"), nullable=False, index=True)
    canonical_skill_id: Mapped[int] = mapped_column(ForeignKey("skill_vocabulary.id"), nullable=False, index=True)

    # Immutable snapshots -- see the module docstring. Not derived from canonical_skill_id at
    # read time, so a vocabulary change cannot rewrite what an older version asserted.
    skill_name: Mapped[str] = mapped_column(String(100), nullable=False)
    assessment_type: Mapped[str] = mapped_column(String(20), nullable=False)

    weight: Mapped[float] = mapped_column(Float, nullable=False)
    version: Mapped[int] = mapped_column(Integer, nullable=False, index=True)
    provenance: Mapped[str] = mapped_column(String(20), nullable=False)
    # Where the weight came from: an alembic revision, a document section, or a curation note.
    source_ref: Mapped[Optional[str]] = mapped_column(String(200), nullable=True)
    observed_at: Mapped[datetime.date] = mapped_column(Date, nullable=False)
    evidence_notes: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    confidence_band: Mapped[str] = mapped_column(String(10), nullable=False)
    created_at: Mapped[datetime.datetime] = mapped_column(
        DateTime, nullable=False, default=lambda: datetime.datetime.now(datetime.timezone.utc)
    )
