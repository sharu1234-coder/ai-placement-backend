"""enforce one weight per role skill

TALVIORA AI M5.1 Phase A, final step. Adds the uniqueness guarantee role_skill_weights has
always assumed but never enforced: the table carries only a primary key, a foreign key and an
index on role_id, so two rows claiming different weights for the same skill on the same role
have always been insertable. Nothing in the reader
(skill_graph.get_role_skill_weights_by_role_id builds a dict) would report the conflict -- the
later row would simply win, non-deterministically.

A unique INDEX rather than a unique CONSTRAINT: SQLite supports CREATE UNIQUE INDEX directly,
so this needs no table rebuild on either dialect.

This is the one migration in the M5.1 sequence that can legitimately fail, because it asserts
something about data this repository cannot inspect everywhere. The pre-check below turns that
from an opaque IntegrityError into a message naming the exact offending rows.

Revision ID: e5082d64fa75
Revises: d4f71c53e964
Create Date: 2026-12-27
"""
from typing import Sequence, Union

import sqlalchemy as sa

from alembic import op

revision: str = "e5082d64fa75"
down_revision: Union[str, None] = "d4f71c53e964"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_INDEX_NAME = "uq_role_skill_weight_per_role_skill"


def upgrade() -> None:
    conn = op.get_bind()
    duplicates = conn.execute(
        sa.text(
            "SELECT role_id, skill, COUNT(*) AS n FROM role_skill_weights "
            "GROUP BY role_id, skill HAVING COUNT(*) > 1 ORDER BY role_id, skill"
        )
    ).fetchall()
    if duplicates:
        listed = "; ".join(f"role_id={row[0]} skill={row[1]!r} rows={row[2]}" for row in duplicates)
        raise RuntimeError(
            "role_skill_weights contains duplicate (role_id, skill) pairs, so "
            f"{_INDEX_NAME} cannot be created: {listed}. Resolve each by deciding which weight "
            "is correct and deleting the others, then re-run this migration. Nothing has been "
            "changed."
        )

    op.create_index(_INDEX_NAME, "role_skill_weights", ["role_id", "skill"], unique=True)


def downgrade() -> None:
    op.drop_index(_INDEX_NAME, table_name="role_skill_weights")
