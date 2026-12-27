"""apply role identity convergence

TALVIORA AI M5.1 Phase A, step 2. Data only: no table is created, altered or dropped, no role
id is reassigned, and no role row is deleted. Every statement is keyed on role NAME, not id,
because ids are environment-specific; a name this migration does not find is simply left
alone, so the migration is safe on a fresh or partially-seeded database.

Applies the approved product-owner decisions:

  D-8   devops_engineer maps to DevOps Engineer. Cloud Engineer stays a separate role --
        ROLE_FAMILIES labels that family "DevOps / Cloud Engineer" and its skill list spans
        both, but the list is DevOps-weighted and Cloud Engineer keeps its own five weights.
  D-9   HR Recruiter is added as a new canonical role. The nearest existing row, HR Analyst,
        is a different job (people analytics, not sourcing and hiring), so mapping the
        hr_recruiter family onto it would have invented an identity.
  D-10  Java / Python / C++ Developer stay separate selectable roles -- not deprecated into SDE.
  D-11  Investment Banking becomes not_a_role, the same industry-not-a-role pattern as
        Consulting and Finance.
  D-14  Cybersecurity stays a canonical role: it holds the only security weights in the
        taxonomy, and demoting it would strand them.

Category values are deliberately NOT touched (D-13): `roles.category` stays the canonical
source, and no category value is removed while rows still use it. In particular the category
"Core Engineering" remains in use by fifteen roles even though the *role* of the same name is
demoted below -- demoting a mis-seeded role row and deleting a category value in active use
are different operations, and only the first was approved.

Hierarchies are preserved rather than collapsed. Frontend/Backend/Full Stack remain distinct
from Web Developer, the four mobile specialisations remain distinct from Mobile App Developer,
and Automation Test Engineer and SDET remain distinct from QA/Test Engineer: these are
specialisations students genuinely choose between, not duplicate spellings.

Revision ID: d4f71c53e964
Revises: c3e60b42d853
Create Date: 2026-12-27
"""
from typing import Sequence, Union

import sqlalchemy as sa

from alembic import op

revision: str = "d4f71c53e964"
down_revision: Union[str, None] = "c3e60b42d853"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

# Seeded into roles as though they were job roles; they are a category and three
# industries/functions. Retained as rows -- a profile may already reference one -- but excluded
# from measurable listings and from role pickers that opt in.
_NOT_A_ROLE = (
    "Core Engineering",
    "Consulting",
    "Finance",
    "Investment Banking",
)

# (duplicate_name, canonical_name). Every duplicate here was verified to hold ZERO
# role_skill_weight rows, so no merge discards curated content and no role needs a weight
# arbitrated between two competing values.
_MERGES = (
    ("Machine Learning Engineer", "ML Engineer"),
    ("Software Developer", "SDE"),
    ("Security Engineer", "Cyber Security Engineer"),
    ("QA Engineer", "QA/Test Engineer"),
    ("Test Engineer", "QA/Test Engineer"),
)

# (family_key, role_name). Closes the two-namespace split recorded as M5.0 defect D-1.
_FAMILY_BINDINGS = (
    ("sde", "SDE"),
    ("data_analyst", "Data Analyst"),
    ("data_scientist", "Data Scientist"),
    ("ml_engineer", "ML Engineer"),
    ("ui_ux_designer", "UI/UX Designer"),
    ("business_analyst", "Business Analyst"),
    ("devops_engineer", "DevOps Engineer"),
    ("hr_recruiter", "HR Recruiter"),
)

_HR_RECRUITER_NAME = "HR Recruiter"
# Reuses an existing category value rather than introducing a new one, per D-13.
_HR_RECRUITER_CATEGORY = "Business"
_HR_RECRUITER_DESCRIPTION = (
    "Sources, screens and hires candidates. Distinct from HR Analyst, which is people "
    "analytics rather than recruitment."
)


def upgrade() -> None:
    conn = op.get_bind()

    # D-9: the role the hr_recruiter family needs. Guarded because roles.name is UNIQUE and
    # this migration must be safe to run against a database where it already exists.
    already_present = conn.execute(
        sa.text("SELECT id FROM roles WHERE name = :name"), {"name": _HR_RECRUITER_NAME}
    ).first()
    if already_present is None:
        conn.execute(
            sa.text(
                "INSERT INTO roles (name, category, description, status, active_weight_version) "
                "VALUES (:name, :category, :description, 'active', 1)"
            ),
            {
                "name": _HR_RECRUITER_NAME,
                "category": _HR_RECRUITER_CATEGORY,
                "description": _HR_RECRUITER_DESCRIPTION,
            },
        )

    # D-11 and the category/industry demotions.
    for name in _NOT_A_ROLE:
        conn.execute(
            sa.text("UPDATE roles SET status = 'not_a_role' WHERE name = :name"), {"name": name}
        )

    # Deprecate-and-redirect. canonical_role_id is resolved by name so a missing canonical
    # target leaves the duplicate untouched rather than pointing it at nothing.
    for duplicate_name, canonical_name in _MERGES:
        canonical_id = conn.execute(
            sa.text("SELECT id FROM roles WHERE name = :name"), {"name": canonical_name}
        ).scalar()
        if canonical_id is None:
            continue
        conn.execute(
            sa.text(
                "UPDATE roles SET status = 'deprecated', canonical_role_id = :canonical_id "
                "WHERE name = :name AND id <> :canonical_id"
            ),
            {"canonical_id": canonical_id, "name": duplicate_name},
        )

    for family_key, role_name in _FAMILY_BINDINGS:
        conn.execute(
            sa.text("UPDATE roles SET family_key = :family_key WHERE name = :name"),
            {"family_key": family_key, "name": role_name},
        )


def downgrade() -> None:
    conn = op.get_bind()
    # Returns every role to the defaults a1c4e9f20b31 established. The HR Recruiter row is
    # deliberately NOT deleted: by the time a downgrade runs, a profile may already reference
    # it, and removing it would break that reference to undo a classification change.
    for family_key, _role_name in _FAMILY_BINDINGS:
        conn.execute(
            sa.text("UPDATE roles SET family_key = NULL WHERE family_key = :family_key"),
            {"family_key": family_key},
        )
    for duplicate_name, _canonical_name in _MERGES:
        conn.execute(
            sa.text(
                "UPDATE roles SET status = 'active', canonical_role_id = NULL WHERE name = :name"
            ),
            {"name": duplicate_name},
        )
    for name in _NOT_A_ROLE:
        conn.execute(sa.text("UPDATE roles SET status = 'active' WHERE name = :name"), {"name": name})
