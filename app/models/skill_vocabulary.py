"""The canonical skill vocabulary (M5.1 Phase B).

This is an **alias-resolution layer over free text, not a constraint on it.** That distinction
is the whole design, and it is forced by how skills actually enter the system:

  * `GeneratedRoleOverview.core_skills` is `List[str]` -- unconstrained model output. An
    AI-assisted Career Path persists those strings verbatim into `CareerPath.role_overview`,
    and `skill_graph.get_role_skill_weights_from_overview` reads them straight back out. There
    is no point at which an unknown skill name can be rejected without breaking the
    AI-assisted/custom role tier outright.
  * `ReadinessSnapshot.per_skill_confidence_percent` is a `{skill_name: percent}` JSON record
    of a measurement that was taken on a given day. Rewriting those keys to match a later
    vocabulary decision would falsify history.

So nothing in this module is ever enforced as a foreign key on the weight path, and resolution
always falls back to the raw string. The vocabulary exists to make *curation* coherent -- to
let "Networks" and "Networking" be recognised as one skill when an owner curates weights --
not to police what a role may claim.

Seeded from the 42 distinct skill strings already present in `role_skill_weights`, which is
sound because `assessment_type` is already a 1:1 function of skill across all 42 rows: no
skill in the existing data carries two different assessment types.
"""

import datetime
from typing import Optional

from sqlalchemy import DateTime, ForeignKey, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.database.base import Base

# Where a canonical entry came from. Mirrors the weight provenance vocabulary, deliberately:
# a skill introduced by a future derivation milestone must be distinguishable from one that
# was seeded or hand-curated.
SKILL_PROVENANCE_SEEDED = "seeded"
SKILL_PROVENANCE_CURATED = "curated"
SKILL_PROVENANCES = (SKILL_PROVENANCE_SEEDED, SKILL_PROVENANCE_CURATED)

SKILL_STATUS_ACTIVE = "active"
SKILL_STATUS_DEPRECATED = "deprecated"
SKILL_STATUSES = (SKILL_STATUS_ACTIVE, SKILL_STATUS_DEPRECATED)

# Where an alias was observed. `role_catalog` aliases are display phrases from Career Path's
# ROLE_FAMILIES, which are prose rather than skill names ("Power BI or Tableau",
# "Docker (basics)", "A prototyping tool"); recording the source keeps them distinguishable
# from genuine synonyms found in the weight data.
ALIAS_SOURCE_DB_WEIGHT = "db_weight"
ALIAS_SOURCE_ROLE_CATALOG = "role_catalog"
ALIAS_SOURCE_MANUAL = "manual"
ALIAS_SOURCES = (ALIAS_SOURCE_DB_WEIGHT, ALIAS_SOURCE_ROLE_CATALOG, ALIAS_SOURCE_MANUAL)


class SkillVocabulary(Base):
    """One canonical skill."""

    __tablename__ = "skill_vocabulary"

    id: Mapped[int] = mapped_column(primary_key=True)
    # Stable slug, e.g. "networking". The identifier curated weights are keyed by, so it must
    # outlive any change to the display name.
    key: Mapped[str] = mapped_column(String(60), unique=True, nullable=False)
    canonical_name: Mapped[str] = mapped_column(String(100), nullable=False)
    # aptitude/technical/sql/coding/case_study/statistics/tool -- the seven values fixed by
    # alembic 6043737942f3. That migration deliberately excluded "project" and "HR" as
    # "interview stages (Stage 9/10), not testable skills"; they must not reappear here.
    assessment_type: Mapped[str] = mapped_column(String(20), nullable=False)
    provenance: Mapped[str] = mapped_column(String(20), nullable=False, default=SKILL_PROVENANCE_SEEDED)
    status: Mapped[str] = mapped_column(String(20), nullable=False, default=SKILL_STATUS_ACTIVE)
    # Free-text note on why a canonical entry exists in this shape -- in particular why two
    # similar names were NOT merged (e.g. "Machine Learning" vs "ML systems").
    notes: Mapped[Optional[str]] = mapped_column(String(500), nullable=True)
    created_at: Mapped[datetime.datetime] = mapped_column(
        DateTime, nullable=False, default=lambda: datetime.datetime.now(datetime.timezone.utc)
    )


class SkillAlias(Base):
    """An observed spelling that resolves to a canonical skill.

    `alias_folded` is the lookup key: the alias case-folded and whitespace-collapsed, stored
    rather than computed so the uniqueness guarantee lives in the database instead of in
    whichever caller happens to normalise first. The original `alias` is kept verbatim for
    display and provenance.
    """

    __tablename__ = "skill_aliases"
    __table_args__ = (UniqueConstraint("alias_folded", name="uq_skill_alias_folded"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    canonical_skill_id: Mapped[int] = mapped_column(
        ForeignKey("skill_vocabulary.id"), nullable=False, index=True
    )
    alias: Mapped[str] = mapped_column(String(100), nullable=False)
    alias_folded: Mapped[str] = mapped_column(String(100), nullable=False, index=True)
    source: Mapped[str] = mapped_column(String(20), nullable=False, default=ALIAS_SOURCE_MANUAL)
    created_at: Mapped[datetime.datetime] = mapped_column(
        DateTime, nullable=False, default=lambda: datetime.datetime.now(datetime.timezone.utc)
    )
