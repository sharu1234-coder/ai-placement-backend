"""add job hunt os m4 tables

TALVIORA AI M4 -- Phase 1 design, approved Revision 2. Additive only: seven new tables
(companies, recruiter_contacts, job_applications, job_application_status_events,
application_reminders, application_interviews, next_action_dismissals) plus one nullable,
indexed column on the existing shared notification_events table (reference_id -- Revision 2
correction 2). No existing table is altered beyond that single column, and no existing row is
touched.

uq_job_application_active_per_listing is a partial unique index on
(profile_id, job_listing_id), live only while status is neither 'rejected' nor 'withdrawn' --
see app/models/job_application.py's class docstring. This is a brand-new table, so unlike
c9e2f5a71b04 (which added a comparable partial index to an existing, already-populated table)
there is no pre-existing data to reconcile first.

Revision ID: 6f21b3f26124
Revises: 63db6bbd0fc1
Create Date: 2026-12-13
"""
from typing import Sequence, Union

import sqlalchemy as sa

from alembic import op

revision: str = "6f21b3f26124"
down_revision: Union[str, None] = "63db6bbd0fc1"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_ACTIVE_APPLICATION_PREDICATE = "status NOT IN ('rejected', 'withdrawn')"


def upgrade() -> None:
    op.create_table(
        "companies",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("profile_id", sa.Integer(), nullable=False),
        sa.Column("name", sa.String(length=300), nullable=False),
        sa.Column("website", sa.String(length=1000), nullable=True),
        sa.Column("industry", sa.String(length=200), nullable=True),
        sa.Column("notes", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(["profile_id"], ["student_profiles.id"]),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_companies_profile_id", "companies", ["profile_id"], unique=False)

    op.create_table(
        "recruiter_contacts",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("profile_id", sa.Integer(), nullable=False),
        sa.Column("company_id", sa.Integer(), nullable=True),
        sa.Column("name", sa.String(length=300), nullable=False),
        sa.Column("email", sa.String(length=255), nullable=True),
        sa.Column("phone", sa.String(length=50), nullable=True),
        sa.Column("role_title", sa.String(length=200), nullable=True),
        sa.Column("linkedin_url", sa.String(length=1000), nullable=True),
        sa.Column("notes", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(["company_id"], ["companies.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["profile_id"], ["student_profiles.id"]),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_recruiter_contacts_profile_id", "recruiter_contacts", ["profile_id"], unique=False)
    op.create_index("ix_recruiter_contacts_company_id", "recruiter_contacts", ["company_id"], unique=False)

    op.create_table(
        "job_applications",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("profile_id", sa.Integer(), nullable=False),
        sa.Column("job_listing_id", sa.Integer(), nullable=True),
        sa.Column("job_description_id", sa.Integer(), nullable=True),
        sa.Column("job_resume_analysis_id", sa.Integer(), nullable=True),
        sa.Column("resume_id", sa.Integer(), nullable=True),
        sa.Column("company_id", sa.Integer(), nullable=True),
        sa.Column("role_title", sa.String(length=300), nullable=False),
        sa.Column("company_name", sa.String(length=300), nullable=False),
        sa.Column("location", sa.String(length=300), nullable=True),
        sa.Column("work_mode", sa.String(length=20), nullable=True),
        sa.Column("job_url", sa.String(length=1000), nullable=True),
        sa.Column("status", sa.String(length=20), nullable=False),
        sa.Column("source", sa.String(length=20), nullable=False),
        sa.Column("applied_at", sa.DateTime(), nullable=True),
        sa.Column("notes", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(["company_id"], ["companies.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["job_description_id"], ["job_descriptions.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["job_listing_id"], ["job_listings.id"]),
        sa.ForeignKeyConstraint(["job_resume_analysis_id"], ["job_resume_analyses.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["profile_id"], ["student_profiles.id"]),
        sa.ForeignKeyConstraint(["resume_id"], ["resumes.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_job_applications_profile_id", "job_applications", ["profile_id"], unique=False)
    op.create_index("ix_job_applications_job_listing_id", "job_applications", ["job_listing_id"], unique=False)
    op.create_index(
        "ix_job_applications_job_description_id", "job_applications", ["job_description_id"], unique=False
    )
    op.create_index(
        "ix_job_applications_job_resume_analysis_id",
        "job_applications",
        ["job_resume_analysis_id"],
        unique=False,
    )
    op.create_index("ix_job_applications_resume_id", "job_applications", ["resume_id"], unique=False)
    op.create_index("ix_job_applications_company_id", "job_applications", ["company_id"], unique=False)
    op.create_index("ix_job_applications_created_at", "job_applications", ["created_at"], unique=False)
    op.create_index(
        "uq_job_application_active_per_listing",
        "job_applications",
        ["profile_id", "job_listing_id"],
        unique=True,
        sqlite_where=sa.text(_ACTIVE_APPLICATION_PREDICATE),
        postgresql_where=sa.text(_ACTIVE_APPLICATION_PREDICATE),
    )

    op.create_table(
        "job_application_status_events",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("job_application_id", sa.Integer(), nullable=False),
        sa.Column("from_status", sa.String(length=20), nullable=True),
        sa.Column("to_status", sa.String(length=20), nullable=False),
        sa.Column("note", sa.Text(), nullable=True),
        sa.Column("changed_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(["job_application_id"], ["job_applications.id"]),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_job_application_status_events_job_application_id",
        "job_application_status_events",
        ["job_application_id"],
        unique=False,
    )
    op.create_index(
        "ix_job_application_status_events_changed_at", "job_application_status_events", ["changed_at"], unique=False
    )

    op.create_table(
        "application_reminders",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("job_application_id", sa.Integer(), nullable=False),
        sa.Column("profile_id", sa.Integer(), nullable=False),
        sa.Column("kind", sa.String(length=20), nullable=False),
        sa.Column("title", sa.String(length=300), nullable=False),
        sa.Column("notes", sa.Text(), nullable=True),
        sa.Column("due_at", sa.DateTime(), nullable=False),
        sa.Column("status", sa.String(length=20), nullable=False),
        sa.Column("snoozed_until", sa.DateTime(), nullable=True),
        sa.Column("completed_at", sa.DateTime(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(["job_application_id"], ["job_applications.id"]),
        sa.ForeignKeyConstraint(["profile_id"], ["student_profiles.id"]),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_application_reminders_job_application_id", "application_reminders", ["job_application_id"], unique=False
    )
    op.create_index("ix_application_reminders_profile_id", "application_reminders", ["profile_id"], unique=False)
    op.create_index("ix_application_reminders_due_at", "application_reminders", ["due_at"], unique=False)
    op.create_index("ix_application_reminders_updated_at", "application_reminders", ["updated_at"], unique=False)
    op.create_index(
        "ix_application_reminders_profile_status_due",
        "application_reminders",
        ["profile_id", "status", "due_at"],
        unique=False,
    )

    op.create_table(
        "application_interviews",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("job_application_id", sa.Integer(), nullable=False),
        sa.Column("profile_id", sa.Integer(), nullable=False),
        sa.Column("recruiter_contact_id", sa.Integer(), nullable=True),
        sa.Column("round", sa.Integer(), nullable=False),
        sa.Column("interview_type", sa.String(length=20), nullable=False),
        sa.Column("mode", sa.String(length=20), nullable=False),
        sa.Column("scheduled_at", sa.DateTime(), nullable=True),
        sa.Column("duration_minutes", sa.Integer(), nullable=True),
        sa.Column("location_or_link", sa.String(length=1000), nullable=True),
        sa.Column("interviewer_name", sa.String(length=200), nullable=True),
        sa.Column("prep_notes", sa.Text(), nullable=True),
        sa.Column("outcome", sa.String(length=20), nullable=False),
        sa.Column("feedback", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(["job_application_id"], ["job_applications.id"]),
        sa.ForeignKeyConstraint(["profile_id"], ["student_profiles.id"]),
        sa.ForeignKeyConstraint(["recruiter_contact_id"], ["recruiter_contacts.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_application_interviews_job_application_id",
        "application_interviews",
        ["job_application_id"],
        unique=False,
    )
    op.create_index("ix_application_interviews_profile_id", "application_interviews", ["profile_id"], unique=False)
    op.create_index(
        "ix_application_interviews_recruiter_contact_id",
        "application_interviews",
        ["recruiter_contact_id"],
        unique=False,
    )
    op.create_index(
        "ix_application_interviews_scheduled_at", "application_interviews", ["scheduled_at"], unique=False
    )

    op.create_table(
        "next_action_dismissals",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("profile_id", sa.Integer(), nullable=False),
        sa.Column("rule_key", sa.String(length=50), nullable=False),
        sa.Column("subject_type", sa.String(length=30), nullable=False),
        sa.Column("subject_id", sa.Integer(), nullable=True),
        sa.Column("input_fingerprint", sa.String(length=300), nullable=False),
        sa.Column("dismissed_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(["profile_id"], ["student_profiles.id"]),
        sa.PrimaryKeyConstraint("id"),
        # Declared at table-creation time, not via a later op.create_unique_constraint --
        # SQLite cannot ALTER a table to add a constraint outside batch mode.
        sa.UniqueConstraint(
            "profile_id", "rule_key", "subject_type", "subject_id", name="uq_next_action_dismissal"
        ),
    )
    op.create_index("ix_next_action_dismissals_profile_id", "next_action_dismissals", ["profile_id"], unique=False)

    # Phase 1 Revision 2 correction 2 -- the one existing table this revision touches.
    op.add_column("notification_events", sa.Column("reference_id", sa.Integer(), nullable=True))
    op.create_index("ix_notification_events_reference_id", "notification_events", ["reference_id"], unique=False)


def downgrade() -> None:
    op.drop_index("ix_notification_events_reference_id", table_name="notification_events")
    op.drop_column("notification_events", "reference_id")

    op.drop_index("ix_next_action_dismissals_profile_id", table_name="next_action_dismissals")
    op.drop_table("next_action_dismissals")

    op.drop_index("ix_application_interviews_scheduled_at", table_name="application_interviews")
    op.drop_index("ix_application_interviews_recruiter_contact_id", table_name="application_interviews")
    op.drop_index("ix_application_interviews_profile_id", table_name="application_interviews")
    op.drop_index("ix_application_interviews_job_application_id", table_name="application_interviews")
    op.drop_table("application_interviews")

    op.drop_index("ix_application_reminders_profile_status_due", table_name="application_reminders")
    op.drop_index("ix_application_reminders_updated_at", table_name="application_reminders")
    op.drop_index("ix_application_reminders_due_at", table_name="application_reminders")
    op.drop_index("ix_application_reminders_profile_id", table_name="application_reminders")
    op.drop_index("ix_application_reminders_job_application_id", table_name="application_reminders")
    op.drop_table("application_reminders")

    op.drop_index("ix_job_application_status_events_changed_at", table_name="job_application_status_events")
    op.drop_index(
        "ix_job_application_status_events_job_application_id", table_name="job_application_status_events"
    )
    op.drop_table("job_application_status_events")

    op.drop_index("uq_job_application_active_per_listing", table_name="job_applications")
    op.drop_index("ix_job_applications_created_at", table_name="job_applications")
    op.drop_index("ix_job_applications_company_id", table_name="job_applications")
    op.drop_index("ix_job_applications_resume_id", table_name="job_applications")
    op.drop_index("ix_job_applications_job_resume_analysis_id", table_name="job_applications")
    op.drop_index("ix_job_applications_job_description_id", table_name="job_applications")
    op.drop_index("ix_job_applications_job_listing_id", table_name="job_applications")
    op.drop_index("ix_job_applications_profile_id", table_name="job_applications")
    op.drop_table("job_applications")

    op.drop_index("ix_recruiter_contacts_company_id", table_name="recruiter_contacts")
    op.drop_index("ix_recruiter_contacts_profile_id", table_name="recruiter_contacts")
    op.drop_table("recruiter_contacts")

    op.drop_index("ix_companies_profile_id", table_name="companies")
    op.drop_table("companies")
