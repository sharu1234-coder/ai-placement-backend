"""promote curated role weight versions

TALVIORA AI M5.3 Phase B1. Points every role that has a curated version at that version, by
setting `roles.active_weight_version`.

Why this migration has to exist at all. M5.1 Phase D wrote version 2 for thirteen roles and
said of itself: "No role's `active_weight_version` is changed, so this migration alters no live
calculation: every reader still sees version 1 until an owner promotes a role with a single
UPDATE." That UPDATE was never written -- not in the application, not in `scripts/`, not in any
later revision. Eighty-one curated weights have therefore been unreachable since the day they
landed, and the two roles that exist *only* in version 2 (UI/UX Designer, HR Recruiter) have
been reporting `insufficient_data` while their curated requirements sat in the same database.

Why promotion is safe for the eleven roles that already had weights. Version 2 was measured
against version 1 before this was written:

  * identical row counts, role by role -- 6/6, 6/6, 7/7, 7/7, 4/4, 6/6, 6/6, 6/6, 5/5, 5/5, 5/5
  * identical weight values throughout -- not one number moves
  * exactly four skill-name changes, all of them case or token normalisations:
        Cloud             -> Cloud Platforms     (Data Engineer 0.6, DevOps Engineer 0.8)
        Cloud platforms   -> Cloud Platforms     (Cloud Engineer 0.9, case only)
        Security fundamentals -> Security Fundamentals  (Cybersecurity 0.9, case only)

Each surviving rename keeps evidence matching intact under `skill_matching.skill_present`,
which matches when either token set contains the other: a resume recording "cloud" still
matches "Cloud Platforms" because {cloud} is a subset of {cloud, platforms}. The four renames
M5.1 explicitly refused -- DBMS, Networks, Security basics -- are still refused; they keep the
name they were measured under, so no student loses evidence they already earned.

**Data-driven, not a hard-coded id list.** The predicate is "every role that has rows at
version 2", so a later curation pass that adds or drops a role needs no edit here, and this
revision cannot promote a role to a version that has no rows -- the failure mode
`role_coverage.integrity_problems` reports.

Rollback. `downgrade` returns the same roles to version 1. That is a complete reversal rather
than a best effort, because nothing else in the schema writes this column: any role sitting at
version 2 is a role this revision promoted. No weight row is inserted, updated or deleted in
either direction, so a downgrade cannot lose curated content -- the structural hazard
`role_skill_weight_sources` was created to avoid.

Revision ID: b7c2f9e41d83
Revises: a7d1e4b96c25
Create Date: 2026-12-28
"""
from typing import Sequence, Union

import sqlalchemy as sa

from alembic import op

revision: str = "b7c2f9e41d83"
down_revision: Union[str, None] = "a7d1e4b96c25"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


#: The highest curated version wins. Written as a subquery rather than a literal so the
#: statement stays correct against any database, including one whose curation differs from the
#: repository's own seed data.
_PROMOTE = sa.text(
    """
    UPDATE roles
       SET active_weight_version = (
               SELECT MAX(s.version)
                 FROM role_skill_weight_sources s
                WHERE s.role_id = roles.id
           )
     WHERE EXISTS (
               SELECT 1
                 FROM role_skill_weight_sources s
                WHERE s.role_id = roles.id
                  AND s.version > roles.active_weight_version
           )
    """
)

_DEMOTE = sa.text("UPDATE roles SET active_weight_version = 1 WHERE active_weight_version <> 1")


def upgrade() -> None:
    op.get_bind().execute(_PROMOTE)


def downgrade() -> None:
    # Unconditional, and deliberately not guarded on "does version 1 exist for this role".
    # Version 1 is this column's documented default (server_default="1"), and
    # `skill_graph.get_versioned_role_skill_weights` falls back to the legacy
    # `role_skill_weights` table whenever the active version has no rows. So returning UI/UX
    # Designer and HR Recruiter -- which exist only at version 2 -- to version 1 restores
    # exactly the state they were in before this revision: measurable only through the legacy
    # table, which for those two is empty, hence `insufficient_data`. A guard that left them at
    # version 2 would survive a downgrade past f619bf75ab86, which deletes the version 2 rows,
    # and strand them pointing at a version that no longer exists.
    op.get_bind().execute(_DEMOTE)
