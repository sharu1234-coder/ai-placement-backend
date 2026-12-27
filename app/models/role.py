from typing import Optional

from sqlalchemy import ForeignKey, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.database.base import Base

# Role lifecycle. M5.1 never deletes a role row and never reassigns a role id, so every
# historical reference stays resolvable:
#   active       -- a genuine, selectable job role.
#   deprecated   -- a semantic duplicate. `canonical_role_id` names the survivor; reads are
#                   redirected there, but the row and its id remain valid forever.
#   not_a_role   -- a category or industry that was seeded into this table by mistake
#                   (Core Engineering, Consulting, Finance, Investment Banking). Excluded from
#                   measurable listings, but retained because a profile may already point at it.
ROLE_STATUS_ACTIVE = "active"
ROLE_STATUS_DEPRECATED = "deprecated"
ROLE_STATUS_NOT_A_ROLE = "not_a_role"
ROLE_STATUSES = (ROLE_STATUS_ACTIVE, ROLE_STATUS_DEPRECATED, ROLE_STATUS_NOT_A_ROLE)


class Role(Base):
    """The canonical role taxonomy (M5.1, product-owner decision: "Database `roles` will be the
    canonical role taxonomy").

    Why nothing here is ever deleted or renamed. Eight foreign-key columns across seven tables
    reference `roles.id`, but the load-bearing reference is not a foreign key at all:
    `ReadinessSnapshot.role_family_key` is a String(60) holding the synthesized form
    `role:{id}` (see services/role_context.resolve_role_context). No referential action can
    carry a renumbering through to that column, so reassigning an id would silently orphan a
    student's entire evidence-coverage history while every FK still looked consistent.
    Convergence therefore redirects at read time via `canonical_role_id` and leaves ids alone.

    `name` additionally carries a UNIQUE constraint, which rules out renaming a duplicate into
    its canonical spelling -- "Machine Learning Engineer" cannot become "ML Engineer" while
    both rows exist. Deprecate-and-redirect is the only safe convergence move available.
    """

    __tablename__ = "roles"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(100), unique=True, nullable=False)
    category: Mapped[Optional[str]] = mapped_column(String(100), nullable=True)
    description: Mapped[Optional[str]] = mapped_column(Text, nullable=True)

    # --- M5.1 role identity metadata. All additive, all defaulted: an untouched row reads
    # --- exactly as it did before this milestone.
    status: Mapped[str] = mapped_column(
        String(20), nullable=False, index=True, default=ROLE_STATUS_ACTIVE, server_default="active"
    )

    # Self-referential: the surviving role a deprecated duplicate redirects to. NULL for every
    # role that is itself canonical. Never chained -- a canonical target must not itself be
    # deprecated, so a single hop always resolves (enforced in services/role_identity).
    canonical_role_id: Mapped[Optional[int]] = mapped_column(ForeignKey("roles.id"), nullable=True)

    # Binds Career Path's static ROLE_FAMILIES dict to this taxonomy, closing the two-namespace
    # split recorded as M5.0 defect D-1. UNIQUE because a family describes exactly one role.
    # NULL for the great majority of roles, which have no curated Career Path family.
    family_key: Mapped[Optional[str]] = mapped_column(String(60), unique=True, nullable=True)

    # Which version in role_skill_weight_sources is authoritative for this role. Defaults to 1
    # -- the preserved August 2026 seed -- so curation is inert until a role is explicitly
    # promoted, one role at a time, and a bad curation rolls back with a single UPDATE.
    active_weight_version: Mapped[int] = mapped_column(Integer, nullable=False, default=1, server_default="1")
