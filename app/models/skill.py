from typing import Optional

from sqlalchemy import ForeignKey, String
from sqlalchemy.orm import Mapped, mapped_column

from app.database.base import Base

# Registers skill_vocabulary with Base.metadata wherever Skill is imported. Without it,
# create_all() sorts a foreign key whose target table is absent and fails outright -- the FK
# below is the only reference to that table from the runtime model graph.
from app.models.skill_vocabulary import SkillVocabulary  # noqa: F401


class Skill(Base):
    """A skill a student claims on their own profile.

    `profile_id` remains the sole ownership column. `canonical_skill_id` (M5.1) points at a
    shared, read-only dictionary row, never at another profile's data, so it creates no
    cross-profile read path: resolving a canonical skill reveals nothing about any other user.

    It is deliberately NULLABLE. A student may claim a skill the vocabulary has never seen,
    and `name` stays the authoritative free text either way -- the reference is an optional
    annotation on top of it, not a replacement for it.
    """

    __tablename__ = "skills"

    id: Mapped[int] = mapped_column(primary_key=True)
    profile_id: Mapped[int] = mapped_column(ForeignKey("student_profiles.id"), nullable=False, index=True)
    name: Mapped[str] = mapped_column(String(100), nullable=False)
    proficiency: Mapped[Optional[str]] = mapped_column(String(50), nullable=True)
    canonical_skill_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("skill_vocabulary.id"), nullable=True, index=True
    )
