"""add role identity metadata

TALVIORA AI M5.1 Phase A, step 1 of the approved batch sequence. Purely additive: four
defaulted columns on `roles`. No row is touched, no id is reassigned, nothing is renamed, and
every existing read returns exactly what it returned before.

Why ids are never reassigned, here or in d4f71c53e964's convergence step: eight foreign-key
columns across seven tables reference roles.id, but the load-bearing reference is not a foreign
key at all -- ReadinessSnapshot.role_family_key is a String(60) holding the synthesized form
`role:{id}` (services/role_context.resolve_role_context). No referential action reaches that
column, so renumbering a role would leave every FK consistent while silently orphaning a
student's entire evidence-coverage history. `roles.name` is additionally UNIQUE, which rules
out renaming a duplicate into its canonical spelling while both rows exist. Deprecate and
redirect at read time is the only safe convergence available.

Revision ID: a1c4e9f20b31
Revises: 6f21b3f26124
Create Date: 2026-12-27
"""
from typing import Sequence, Union

import sqlalchemy as sa

from alembic import op

revision: str = "a1c4e9f20b31"
down_revision: Union[str, None] = "6f21b3f26124"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # batch_alter_table because SQLite cannot ADD CONSTRAINT: it recreates the table there and
    # issues plain ALTERs on PostgreSQL. Same pattern as 9a2f7be31c04.
    with op.batch_alter_table("roles", schema=None) as batch_op:
        # server_default on both NOT NULL columns so existing rows get a value without a
        # rewrite, and so code predating this migration still produces valid inserts.
        batch_op.add_column(sa.Column("status", sa.String(length=20), nullable=False, server_default="active"))
        batch_op.add_column(sa.Column("canonical_role_id", sa.Integer(), nullable=True))
        batch_op.add_column(sa.Column("family_key", sa.String(length=60), nullable=True))
        batch_op.add_column(
            sa.Column("active_weight_version", sa.Integer(), nullable=False, server_default="1")
        )
        # One family describes exactly one role. Multiple NULLs are permitted by both SQLite
        # and PostgreSQL, so the many roles with no Career Path family are unaffected.
        batch_op.create_unique_constraint("uq_roles_family_key", ["family_key"])
        # Self-referential: a deprecated duplicate points at its surviving canonical role. No
        # ondelete action, because M5.1 never deletes a role row -- if one is ever deleted by
        # hand, failing loudly is the correct outcome rather than silently unlinking history.
        batch_op.create_foreign_key(
            "fk_roles_canonical_role_id",
            "roles",
            ["canonical_role_id"],
            ["id"],
        )

    op.create_index("ix_roles_status", "roles", ["status"])


def downgrade() -> None:
    op.drop_index("ix_roles_status", table_name="roles")
    with op.batch_alter_table("roles", schema=None) as batch_op:
        batch_op.drop_constraint("fk_roles_canonical_role_id", type_="foreignkey")
        batch_op.drop_constraint("uq_roles_family_key", type_="unique")
        batch_op.drop_column("active_weight_version")
        batch_op.drop_column("family_key")
        batch_op.drop_column("canonical_role_id")
        batch_op.drop_column("status")
