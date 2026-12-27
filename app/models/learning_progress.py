"""M5.2 -- a student's own learning progress.

The counterpart to `learning_resources`, and deliberately a separate table rather than columns
on it: the catalogue is shared reference data identical for every student, while everything
here is profile-owned and private. Nothing in this table may ever be read back into the
catalogue, aggregated into shared role data, or used to re-rank resources for anyone else --
that is the same rule M5.0 settled for resumes and job descriptions, applied to the one new
behavioural signal M5.2 introduces.

What this model deliberately does not have
------------------------------------------
A percentage. The platform cannot observe how much of an external page a student has read, so
a "62% complete" here would be invented. The state machine below is what a student can
honestly assert about their own work, and nothing more is stored. It is also kept clear of
`RoadmapTask.status`: opening a resource is not evidence of completing a task, so progress and
task status move independently and only ever by explicit request.
"""

import datetime
from typing import Optional

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.database.base import Base

#: The four states a student can truthfully put a resource in. NOT_STARTED exists as a stored
#: value (rather than "no row") so that a student can explicitly reset something they had
#: started without losing the fact that they once engaged with it.
PROGRESS_NOT_STARTED = "NOT_STARTED"
PROGRESS_IN_PROGRESS = "IN_PROGRESS"
PROGRESS_COMPLETED = "COMPLETED"
PROGRESS_PAUSED = "PAUSED"
PROGRESS_STATES = (
    PROGRESS_NOT_STARTED,
    PROGRESS_IN_PROGRESS,
    PROGRESS_COMPLETED,
    PROGRESS_PAUSED,
)


class LearningProgress(Base):
    """One student's state on one resource.

    Keyed by (profile_id, resource_id) and not by roadmap task. A student who meets the same
    resource through two different roadmap tasks has not started it twice, and splitting the
    row per task would let the same resource show as both completed and not started. The task
    is recorded as the *context* the student arrived through, which is what the UI needs in
    order to link back, and is nullable because a resource can equally be found by browsing a
    skill directly.
    """

    __tablename__ = "learning_progress"

    id: Mapped[int] = mapped_column(primary_key=True)
    profile_id: Mapped[int] = mapped_column(ForeignKey("student_profiles.id"), nullable=False, index=True)
    resource_id: Mapped[int] = mapped_column(ForeignKey("learning_resources.id"), nullable=False, index=True)
    #: Nullable: progress can exist without a roadmap at all. When set, it is the task the
    #: student reached the resource from, and the API verifies that task belongs to the same
    #: profile before storing it -- a foreign key alone would happily point at a stranger's.
    roadmap_task_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("roadmap_tasks.id"), nullable=True, index=True
    )

    state: Mapped[str] = mapped_column(String(20), nullable=False, default=PROGRESS_NOT_STARTED)

    #: Set when the student opens the resource. Distinct from `updated_at`, which moves on any
    #: change including a state correction made without opening anything.
    last_accessed_at: Mapped[Optional[datetime.datetime]] = mapped_column(DateTime, nullable=True)
    #: Set only on the transition into COMPLETED, and cleared if the student moves back out of
    #: it, so it can never outlive the claim it is evidence for.
    completed_at: Mapped[Optional[datetime.datetime]] = mapped_column(DateTime, nullable=True)

    created_at: Mapped[datetime.datetime] = mapped_column(
        DateTime, nullable=False, default=lambda: datetime.datetime.now(datetime.timezone.utc)
    )
    updated_at: Mapped[datetime.datetime] = mapped_column(
        DateTime,
        nullable=False,
        default=lambda: datetime.datetime.now(datetime.timezone.utc),
        onupdate=lambda: datetime.datetime.now(datetime.timezone.utc),
    )

    __table_args__ = (
        UniqueConstraint("profile_id", "resource_id", name="uq_learning_progress_per_resource"),
        CheckConstraint(
            "state IN ('NOT_STARTED', 'IN_PROGRESS', 'COMPLETED', 'PAUSED')",
            name="ck_learning_progress_state",
        ),
        # COMPLETED and its timestamp stand or fall together, in both directions: a completion
        # with no time is unauditable, and a completion time on a row that is not complete is a
        # leftover from a state the student has since left.
        CheckConstraint(
            "(state = 'COMPLETED') = (completed_at IS NOT NULL)",
            name="ck_learning_progress_completed_implies_timestamp",
        ),
    )
