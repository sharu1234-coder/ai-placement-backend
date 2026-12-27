"""M5.2 -- the verified learning-resource catalogue.

This is *shared reference data*, in the same class as M5.1's canonical skill vocabulary and
role-skill weight sources: curated by maintainers, identical for every student, and never
derived from any student's resume, profile, job descriptions or learning history. Nothing a
student does writes to this table. That separation is the whole privacy story, and it is why
progress lives in its own profile-owned table rather than as a column here.

On the word "verified"
----------------------
A URL that parses is not a verified resource, and this module refuses to let the two be
confused. Verification is deliberately split in two, because the platform can honestly do one
of them offline and cannot do the other without making outbound requests it is not authorised
to make:

  * Provenance and shape -- checked deterministically, with no network access at all: the URL
    is HTTPS, well formed, and its host sits on a reviewed allowlist of official documentation
    and established learning platforms. Every seeded row has passed this.
  * Liveness -- whether the page is reachable *right now*. This requires an outbound request,
    so it only ever happens when a maintainer explicitly runs the reverification script. Until
    that has run for a given row, `last_verified_at` is NULL and the status stays `curated`.

So `curated` means "we know whose page this is and that the link is well formed", and
`link_checked` means "someone actually fetched it and it answered". The API reports both and
the client must not render the first as if it were the second. `app/world/capabilities.py`
declares the world-retrieval capability for learning resources unsupported for the same
reason this distinction exists: a plausible-looking citation nobody checked is the specific
failure this layer is built to prevent.
"""

import datetime
from typing import Optional

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.database.base import Base

# --------------------------------------------------------------------------- vocabularies

#: What kind of thing the resource is. Ordered roughly by how directly it teaches: reference
#: material first, then taught content, then things the student does.
RESOURCE_TYPE_DOCUMENTATION = "documentation"
RESOURCE_TYPE_OFFICIAL_TUTORIAL = "official_tutorial"
RESOURCE_TYPE_COURSE = "course"
RESOURCE_TYPE_VIDEO = "video"
RESOURCE_TYPE_PRACTICE = "practice"
RESOURCE_TYPE_EXERCISES = "exercises"
RESOURCE_TYPE_PROJECT = "project"
RESOURCE_TYPE_INTERVIEW_PREP = "interview_prep"

RESOURCE_TYPES = (
    RESOURCE_TYPE_DOCUMENTATION,
    RESOURCE_TYPE_OFFICIAL_TUTORIAL,
    RESOURCE_TYPE_COURSE,
    RESOURCE_TYPE_VIDEO,
    RESOURCE_TYPE_PRACTICE,
    RESOURCE_TYPE_EXERCISES,
    RESOURCE_TYPE_PROJECT,
    RESOURCE_TYPE_INTERVIEW_PREP,
)

DIFFICULTY_BEGINNER = "beginner"
DIFFICULTY_INTERMEDIATE = "intermediate"
DIFFICULTY_ADVANCED = "advanced"
DIFFICULTIES = (DIFFICULTY_BEGINNER, DIFFICULTY_INTERMEDIATE, DIFFICULTY_ADVANCED)

#: Deliberately includes `unknown`. A paywall that appeared after curation is not something
#: this catalogue can detect, and guessing "free" would be the kind of claim M5.2 exists to
#: avoid making.
PRICING_FREE = "free"
PRICING_FREEMIUM = "freemium"
PRICING_PAID = "paid"
PRICING_UNKNOWN = "unknown"
PRICINGS = (PRICING_FREE, PRICING_FREEMIUM, PRICING_PAID, PRICING_UNKNOWN)

#: See the module docstring. `curated` is NOT a claim that the page is reachable.
VERIFICATION_CURATED = "curated"
VERIFICATION_LINK_CHECKED = "link_checked"
VERIFICATION_INACTIVE = "inactive"
VERIFICATION_STATUSES = (VERIFICATION_CURATED, VERIFICATION_LINK_CHECKED, VERIFICATION_INACTIVE)

#: How the current status was arrived at, kept so a reviewer never has to guess.
VERIFICATION_SOURCE_CURATED_SEED = "curated_seed"
VERIFICATION_SOURCE_DOMAIN_ALLOWLIST = "official_domain_allowlist"
VERIFICATION_SOURCE_MAINTAINER_CHECK = "maintainer_link_check"
VERIFICATION_SOURCES = (
    VERIFICATION_SOURCE_CURATED_SEED,
    VERIFICATION_SOURCE_DOMAIN_ALLOWLIST,
    VERIFICATION_SOURCE_MAINTAINER_CHECK,
)

RESOURCE_PROVENANCE_SEEDED = "seeded"
RESOURCE_PROVENANCE_CURATED = "curated"
RESOURCE_PROVENANCES = (RESOURCE_PROVENANCE_SEEDED, RESOURCE_PROVENANCE_CURATED)


class LearningResource(Base):
    """One curated resource for one skill.

    A resource is scoped to a single skill rather than tagged with many, because a
    recommendation has to be able to say *why* it was shown, and "it is the official tutorial
    for this exact skill" is a reason a student can check. The same URL may legitimately appear
    for two different skills; the unique constraint is therefore on (skill, url), not url alone.
    """

    __tablename__ = "learning_resources"

    id: Mapped[int] = mapped_column(primary_key=True)

    #: Nullable on purpose, and this is load-bearing. Skill names reach this platform from
    #: AI-generated role overviews and from students' own typing, so a NOT NULL canonical
    #: reference would make whole categories of skill un-resourceable. When the vocabulary
    #: knows the name this points at it; when it does not, `skill_name` still stands alone.
    canonical_skill_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("skill_vocabulary.id"), nullable=True, index=True
    )
    #: The skill as displayed, and an immutable snapshot -- never joined for display. A later
    #: rename of the canonical skill must not silently restate what this resource was curated
    #: for, for the same reason M5.1's weight sources keep their own `skill_name`.
    skill_name: Mapped[str] = mapped_column(String(100), nullable=False)
    #: Case/whitespace-folded `skill_name`, for lookup and for the uniqueness rule. Must be
    #: produced by `app.services.skill_vocabulary.fold_skill_name` so that a resource is found
    #: by the same folding the vocabulary itself uses.
    skill_name_folded: Mapped[str] = mapped_column(String(100), nullable=False, index=True)

    title: Mapped[str] = mapped_column(String(200), nullable=False)
    #: Who publishes it, as a student would recognise it ("MDN", "PostgreSQL"), not a legal
    #: entity. Shown next to the title so the student can judge the source for themselves.
    provider: Mapped[str] = mapped_column(String(80), nullable=False)
    url: Mapped[str] = mapped_column(String(500), nullable=False)
    #: Stored rather than parsed on read: the allowlist check runs on every write and every
    #: read path, and re-parsing a URL per row to do it would make a list query do string work
    #: proportional to its own length for a value that cannot change without the URL changing.
    url_host: Mapped[str] = mapped_column(String(120), nullable=False, index=True)

    resource_type: Mapped[str] = mapped_column(String(30), nullable=False)
    difficulty: Mapped[str] = mapped_column(String(20), nullable=False)
    #: BCP-47-ish, kept short. Everything seeded is "en"; the column exists so that adding a
    #: second language later is data, not a migration.
    language: Mapped[str] = mapped_column(String(10), nullable=False, default="en")
    #: NULL when the publisher states no duration. An invented "about 3 hours" would be a
    #: fabricated figure, and the UI renders the absence rather than a guess.
    estimated_minutes: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    pricing: Mapped[str] = mapped_column(String(20), nullable=False, default=PRICING_UNKNOWN)
    description: Mapped[Optional[str]] = mapped_column(String(500), nullable=True)

    verification_status: Mapped[str] = mapped_column(String(20), nullable=False, default=VERIFICATION_CURATED)
    verification_source: Mapped[str] = mapped_column(
        String(60), nullable=False, default=VERIFICATION_SOURCE_CURATED_SEED
    )
    #: NULL means no liveness check has ever run for this row. It is never backfilled with the
    #: seed date: that would claim a check happened on a day nothing was fetched.
    last_verified_at: Mapped[Optional[datetime.datetime]] = mapped_column(DateTime, nullable=True)

    provenance: Mapped[str] = mapped_column(String(30), nullable=False, default=RESOURCE_PROVENANCE_SEEDED)
    #: Soft disable. A resource that turns out to be gone is deactivated rather than deleted,
    #: so a student's existing progress row keeps pointing at something that still explains
    #: what they were working on.
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)

    created_at: Mapped[datetime.datetime] = mapped_column(
        DateTime, nullable=False, default=lambda: datetime.datetime.now(datetime.timezone.utc)
    )

    __table_args__ = (
        # One resource per (skill, url). The same page may serve two skills; it may not be
        # listed twice for one skill, which is the duplicate a student would actually see.
        UniqueConstraint("skill_name_folded", "url", name="uq_learning_resource_skill_url"),
        CheckConstraint(
            "resource_type IN ('documentation', 'official_tutorial', 'course', 'video', "
            "'practice', 'exercises', 'project', 'interview_prep')",
            name="ck_learning_resource_type",
        ),
        CheckConstraint(
            "difficulty IN ('beginner', 'intermediate', 'advanced')",
            name="ck_learning_resource_difficulty",
        ),
        CheckConstraint(
            "pricing IN ('free', 'freemium', 'paid', 'unknown')",
            name="ck_learning_resource_pricing",
        ),
        CheckConstraint(
            "verification_status IN ('curated', 'link_checked', 'inactive')",
            name="ck_learning_resource_verification_status",
        ),
        # The claim that must never be made by accident. Two one-directional rules rather
        # than one equivalence, because `inactive` is reachable two ways: a liveness check that
        # found the page gone (which DID run, and records when), or a maintainer disabling a row
        # by hand (which ran no check at all). Only `curated` and `link_checked` are pinned.
        CheckConstraint(
            "verification_status <> 'link_checked' OR last_verified_at IS NOT NULL",
            name="ck_learning_resource_checked_implies_timestamp",
        ),
        CheckConstraint(
            "verification_status <> 'curated' OR last_verified_at IS NULL",
            name="ck_learning_resource_curated_was_never_checked",
        ),
        CheckConstraint("estimated_minutes IS NULL OR estimated_minutes > 0", name="ck_learning_resource_minutes"),
        # Covers the main recommendation query: active rows for a folded skill name.
        Index("ix_learning_resource_active_skill", "skill_name_folded", "is_active"),
    )
