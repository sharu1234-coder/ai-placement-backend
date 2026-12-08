"""add resume_slot_claims table (Phase R1.4 per-profile resume cap)

Revision ID: 11e05e7b72ac
Revises: b2e7f14ac903
Create Date: 2026-12-07 00:00:00.000000

Backfills one claim row per existing resume so the new cap applies to resumes uploaded before
it existed, not just to new uploads -- without this, a profile that already has more resumes
than settings.resume_max_per_profile would otherwise be able to claim up to that many MORE on
top of what it already has, since claim occupancy (not a plain COUNT of resumes) is what the
new cap actually reads. Slot numbers are assigned per profile, ordered by resume id, so a
profile already over the cap ends up with claims in slots 1..N (N > max): every one of its
existing resumes is preserved untouched, and its next upload is correctly refused until it
deletes enough of them to free a slot number within 1..max again.
"""
import datetime
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "11e05e7b72ac"
down_revision: Union[str, None] = "b2e7f14ac903"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "resume_slot_claims",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("profile_id", sa.Integer(), nullable=False),
        sa.Column("slot_number", sa.Integer(), nullable=False),
        sa.Column("resume_id", sa.Integer(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(["profile_id"], ["student_profiles.id"]),
        sa.ForeignKeyConstraint(["resume_id"], ["resumes.id"]),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("profile_id", "slot_number", name="uq_resume_slot_claims_profile_slot"),
        sa.UniqueConstraint("resume_id", name="uq_resume_slot_claims_resume_id"),
    )
    op.create_index(
        op.f("ix_resume_slot_claims_profile_id"), "resume_slot_claims", ["profile_id"], unique=False
    )

    # Backfill: one claim per existing resume, numbered per profile in id order.
    conn = op.get_bind()
    rows = conn.execute(
        sa.text("SELECT id, profile_id FROM resumes ORDER BY profile_id, id")
    ).fetchall()

    now = datetime.datetime.utcnow()
    claims = []
    next_slot: dict[int, int] = {}
    for resume_id, profile_id in rows:
        slot_number = next_slot.get(profile_id, 0) + 1
        next_slot[profile_id] = slot_number
        claims.append(
            {
                "profile_id": profile_id,
                "slot_number": slot_number,
                "resume_id": resume_id,
                "created_at": now,
            }
        )

    if claims:
        op.bulk_insert(
            sa.table(
                "resume_slot_claims",
                sa.column("profile_id", sa.Integer()),
                sa.column("slot_number", sa.Integer()),
                sa.column("resume_id", sa.Integer()),
                sa.column("created_at", sa.DateTime()),
            ),
            claims,
        )


def downgrade() -> None:
    # Plain, unconditional drop -- this table is a derived occupancy cache (every row is
    # reconstructible from `resumes` itself), not an obligation ledger, so it does not need
    # app/database/downgrade_guard.py's protection (see that module's own docstring for the
    # distinction: it guards tables that are the only record of something owed to a person).
    op.drop_index(op.f("ix_resume_slot_claims_profile_id"), table_name="resume_slot_claims")
    op.drop_table("resume_slot_claims")
