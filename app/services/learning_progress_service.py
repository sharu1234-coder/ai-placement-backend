"""M5.2 -- a student's learning progress, and the roadmap tasks it hangs off.

Everything in this module is profile-scoped. There is no function here that can read or write
another student's progress, and the two lookups that accept an id a client supplied -- a
resource and a roadmap task -- both re-derive ownership from the authenticated profile rather
than trusting the id. A task that belongs to someone else is reported as not found, never as
forbidden, so the response cannot be used to discover which task ids exist. That is the
behaviour `roadmap_service.update_task_status` already had, reused rather than reinvented.

The boundary with the roadmap
-----------------------------
Learning progress and `RoadmapTask.status` are deliberately independent. Opening a link is not
evidence of finishing a day's work, so nothing here writes to a roadmap task. A student who
has read every linked resource still has to mark the task done themselves, and a student who
marks the task done has not implicitly completed the resources. Collapsing the two would make
the roadmap claim something the platform cannot observe.
"""

import datetime
from typing import List, Optional, Sequence, Tuple

from sqlalchemy.orm import Session
from sqlalchemy.orm.attributes import flag_modified

from app.models.learning_progress import (
    PROGRESS_COMPLETED,
    PROGRESS_IN_PROGRESS,
    PROGRESS_NOT_STARTED,
    PROGRESS_STATES,
    LearningProgress,
)
from app.models.learning_resource import VERIFICATION_INACTIVE, LearningResource
from app.models.roadmap import Roadmap
from app.models.roadmap_task import RoadmapTask
from app.services import learning_resources


class ResourceNotFoundError(Exception):
    """The resource does not exist, or is no longer offered. Maps to 404."""


class RoadmapTaskNotFoundError(Exception):
    """The task does not exist, or belongs to another profile. Maps to 404, never 403."""


class InvalidProgressStateError(Exception):
    """A state outside the stored vocabulary. Maps to 422."""


def _now() -> datetime.datetime:
    return datetime.datetime.now(datetime.timezone.utc)


def _owned_task(db: Session, profile_id: int, task_id: int) -> RoadmapTask:
    """A roadmap task, proven to belong to this profile.

    `roadmap_tasks` carries no profile_id of its own, so ownership is only establishable by
    joining through `roadmaps`. A query that filtered on the task alone would not be
    account-isolated at all.
    """
    task = (
        db.query(RoadmapTask)
        .join(Roadmap, Roadmap.id == RoadmapTask.roadmap_id)
        .filter(RoadmapTask.id == task_id, Roadmap.profile_id == profile_id)
        .first()
    )
    if task is None:
        # Identical message for "not yours" and "not there".
        raise RoadmapTaskNotFoundError("Task not found")
    return task


def offered_resource(db: Session, resource_id: int) -> LearningResource:
    """A resource that may still be shown to a student.

    A row the checker found gone, or a maintainer disabled, is treated as absent for every
    *new* interaction -- while progress already recorded against it keeps working, so a student
    does not lose their history when a publisher moves a page.
    """
    resource = db.get(LearningResource, resource_id)
    if resource is None or not resource.is_active or resource.verification_status == VERIFICATION_INACTIVE:
        raise ResourceNotFoundError("Resource not found")
    return resource


def get_progress(db: Session, profile_id: int, resource_id: int) -> Optional[LearningProgress]:
    """This student's row for a resource, or None. Never another student's."""
    return (
        db.query(LearningProgress)
        .filter(LearningProgress.profile_id == profile_id, LearningProgress.resource_id == resource_id)
        .first()
    )


def progress_for_resources(
    db: Session, profile_id: int, resource_ids: Sequence[int]
) -> dict:
    """Progress for a batch of resources, keyed by resource id.

    Batched because every list screen needs it for every row it renders; one query per card
    would be an N+1 on the main read path.
    """
    if not resource_ids:
        return {}
    rows = (
        db.query(LearningProgress)
        .filter(
            LearningProgress.profile_id == profile_id,
            LearningProgress.resource_id.in_(list(resource_ids)),
        )
        .all()
    )
    return {row.resource_id: row for row in rows}


def set_progress(
    db: Session,
    profile_id: int,
    resource_id: int,
    state: str,
    *,
    roadmap_task_id: Optional[int] = None,
) -> LearningProgress:
    """Record what the student says about their own work on a resource.

    Explicit only. Nothing in the platform infers a state change from behaviour, because the
    platform cannot see how much of an external page anybody read.
    """
    if state not in PROGRESS_STATES:
        raise InvalidProgressStateError(f"Unknown progress state: {state!r}")

    offered_resource(db, resource_id)
    if roadmap_task_id is not None:
        # Proven before it is stored. A foreign key would happily accept a stranger's task id.
        _owned_task(db, profile_id, roadmap_task_id)

    row = get_progress(db, profile_id, resource_id)
    if row is None:
        row = LearningProgress(
            profile_id=profile_id,
            resource_id=resource_id,
            roadmap_task_id=roadmap_task_id,
            state=PROGRESS_NOT_STARTED,
        )
        db.add(row)

    row.state = state
    if roadmap_task_id is not None:
        # Context is updated, never cleared by an update that omits it: a student who last
        # opened this from a task should keep seeing the link back to that task.
        row.roadmap_task_id = roadmap_task_id
    # The completion timestamp is evidence for the claim, so it is written and withdrawn with
    # it. A leftover completed_at on a row the student has moved back to IN_PROGRESS would
    # outlive the only thing that made it true.
    row.completed_at = _now() if state == PROGRESS_COMPLETED else None
    # Both halves of the pair go into every UPDATE, even when one of them is the value already
    # loaded. The unit of work omits an unchanged attribute, so a save could otherwise send one
    # column without the other: `SET state=...` alone leaves behind a timestamp a concurrent
    # request committed after this one read the row, and `SET completed_at=...` alone writes a
    # completion time over a state someone else has since moved off COMPLETED. Either way the
    # row breaks the check constraint and the student gets a 500 from a double-tapped control.
    # Writing them together makes every save a consistent pair, whichever writer lands last.
    flag_modified(row, "state")
    flag_modified(row, "completed_at")
    row.updated_at = _now()
    db.commit()
    db.refresh(row)
    return row


def record_access(
    db: Session,
    profile_id: int,
    resource_id: int,
    *,
    roadmap_task_id: Optional[int] = None,
) -> LearningProgress:
    """Note that the student opened the resource.

    Opening something is weak evidence: it shows the student started, and nothing more. So this
    moves NOT_STARTED to IN_PROGRESS and otherwise leaves the state alone -- it will not revive
    a PAUSED row, will not undo a COMPLETED one, and never touches the roadmap task's status.
    """
    offered_resource(db, resource_id)
    if roadmap_task_id is not None:
        _owned_task(db, profile_id, roadmap_task_id)

    row = get_progress(db, profile_id, resource_id)
    if row is None:
        row = LearningProgress(
            profile_id=profile_id,
            resource_id=resource_id,
            roadmap_task_id=roadmap_task_id,
            state=PROGRESS_IN_PROGRESS,
        )
        db.add(row)
    else:
        if row.state == PROGRESS_NOT_STARTED:
            row.state = PROGRESS_IN_PROGRESS
        if roadmap_task_id is not None:
            row.roadmap_task_id = roadmap_task_id

    row.last_accessed_at = _now()
    row.updated_at = _now()
    db.commit()
    db.refresh(row)
    return row


def list_activity(
    db: Session,
    profile_id: int,
    *,
    state: Optional[str] = None,
    limit: int = 50,
    offset: int = 0,
) -> Tuple[List[Tuple[LearningProgress, LearningResource]], int]:
    """This student's learning activity, most recently touched first, with its total.

    Joined rather than fetched per row: the screen shows the resource's title and publisher
    beside each entry, so the alternative is an N+1 over the student's whole history.
    """
    if state is not None and state not in PROGRESS_STATES:
        raise InvalidProgressStateError(f"Unknown progress state: {state!r}")

    query = (
        db.query(LearningProgress, LearningResource)
        .join(LearningResource, LearningResource.id == LearningProgress.resource_id)
        .filter(LearningProgress.profile_id == profile_id)
    )
    if state is not None:
        query = query.filter(LearningProgress.state == state)

    total = query.count()
    rows = (
        query.order_by(LearningProgress.updated_at.desc(), LearningProgress.id.desc())
        .limit(max(1, min(limit, 100)))
        .offset(max(0, offset))
        .all()
    )
    return rows, total


def resources_for_task(
    db: Session,
    profile_id: int,
    task_id: int,
    *,
    limit: int = learning_resources.DEFAULT_LIMIT_PER_SKILL,
) -> Tuple[RoadmapTask, List[learning_resources.ResourceMatch], dict]:
    """The resources that support one of this student's roadmap tasks, with their progress.

    Returns the task as well, because the caller needs its skill tag and type to explain what
    the list is for, and re-reading it would mean a second ownership check.
    """
    task = _owned_task(db, profile_id, task_id)
    matches = learning_resources.resources_for_task_skill(
        db, task.skill_tag, task_type=task.task_type, limit=limit
    )
    progress = progress_for_resources(db, profile_id, [match.resource.id for match in matches])
    return task, matches, progress
