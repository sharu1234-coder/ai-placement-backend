"""add pending_storage_key to resume_slot_claims (PR #21 remediation, Finding B)

Revision ID: 94f0b1c9aa43
Revises: 11e05e7b72ac
Create Date: 2026-12-08 00:00:00.000000

Closes the window in which an object is already durably saved to storage but the Resume row
that was supposed to point at it, and the claim's link to that row, had not yet landed -- see
app/models/resume_slot_claim.py's docstring and app/services/resume_service.py's
process_resume_upload. Nullable and additive: every existing claim row backfills to NULL, which
is exactly what "no upload is currently in flight for this claim" means for a row that already
existed before this column did.
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "94f0b1c9aa43"
down_revision: Union[str, None] = "11e05e7b72ac"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "resume_slot_claims",
        sa.Column("pending_storage_key", sa.String(length=500), nullable=True),
    )


def downgrade() -> None:
    # Plain column drop. This is derived, in-flight-upload bookkeeping, never the only record
    # of anything owed to a person (the object itself, if one exists, is still on storage and
    # still named by resumes.file_path once the upload finishes) -- same reasoning the previous
    # revision's downgrade gives for why this table does not need downgrade_guard.py.
    op.drop_column("resume_slot_claims", "pending_storage_key")
