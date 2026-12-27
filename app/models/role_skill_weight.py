from sqlalchemy import Float, ForeignKey, Index, String
from sqlalchemy.orm import Mapped, mapped_column

from app.database.base import Base


class RoleSkillWeight(Base):
    """Deviates from PROJECT_HANDOFF.md's `skill_id FK` the same way SkillGap does (see
    that model's docstring) -- but here the doc's own Pydantic schema (section 8.7,
    RoleSkillWeight) already uses `skill: str`, not an id, so this follows the doc's more
    authoritative Python schema over its looser prose entity list.

    M5.1 preserves this table exactly as version 1 of the role weights and never writes
    curated content into it -- see models/role_skill_weight_source.py for why. The only change
    is the uniqueness below, which the reader has always assumed: it builds a
    {skill: weight} dict, so a second row for the same (role, skill) would have silently won
    rather than being reported.
    """

    __tablename__ = "role_skill_weights"
    __table_args__ = (
        Index("uq_role_skill_weight_per_role_skill", "role_id", "skill", unique=True),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    role_id: Mapped[int] = mapped_column(ForeignKey("roles.id"), nullable=False, index=True)
    skill: Mapped[str] = mapped_column(String(100), nullable=False)
    weight: Mapped[float] = mapped_column(Float, nullable=False)
    # aptitude/technical/sql/coding/case_study/statistics/tool -- matches RoleSkillWeight schema
    assessment_type: Mapped[str] = mapped_column(String(20), nullable=False)
