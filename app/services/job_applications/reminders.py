"""TALVIORA AI M4 Phase 3 -- the ApplicationReminder lifecycle.

States (app/models/application_reminder.py) and the only moves between them:

    pending  --snooze-->            snoozed   snoozed_until set; due_at keeps the original time
    snoozed  --snooze-->            snoozed   re-snooze
    pending  --update(due_at)-->    pending   reschedule
    snoozed  --update(due_at)-->    pending   a reschedule clears the snooze
    pending/snoozed --complete-->   completed completed_at set; emits reminder_completed
    pending/snoozed --cancel-->     cancelled emits reminder_cancelled

completed and cancelled are terminal: they are the reminder's history. Completing a completed
reminder, or cancelling a cancelled one, succeeds without doing anything (a retry, or a second
device arriving second); any other action on a terminal reminder is ReminderNotActiveError.
Delete is allowed from every state and returns the id so the caller can cancel its alarm.

"Overdue" is never stored: it is effective_due_at < now, decided at read time.

Concurrency. Every move out of an active state is one conditional statement,
UPDATE ... WHERE status IN ('pending', 'snoozed'), and its rowcount decides the winner. Two
devices completing the same reminder at once therefore yield one transition and one
reminder_completed event on both engines: SQLite admits one writer at a time, and PostgreSQL
re-checks the WHERE clause against the committed row when the second UPDATE gets the lock. A
read-then-write would let both requests see "pending" and both emit. The event row is added in
the same transaction as the UPDATE that justified it, so neither exists without the other.
"""

import datetime
from typing import NoReturn, Optional

from sqlalchemy import func, update
from sqlalchemy.orm import Session

from app.models.application_reminder import ApplicationReminder
from app.models.job_application import JobApplication
from app.schemas.job_applications import ActiveRemindersResponse, ApplicationReminderRead, ApplicationSummary
from app.services import notification_service
from app.services.job_applications import clock
from app.services.job_applications.exceptions import (
    InvalidScheduleError,
    ReminderNotActiveError,
    ReminderNotFoundError,
    TooManyActiveRemindersError,
)
from app.services.job_applications.service import get_job_application

ACTIVE_STATUSES = ("pending", "snoozed")

# A product limit that also protects the device: Android refuses more than 500 concurrent
# alarms per app, and every active reminder is one alarm on every signed-in device.
MAX_ACTIVE_REMINDERS_PER_PROFILE = 100

# A due time slightly in the past is accepted (the request took a while, or the phone's clock
# is a little behind the server's); anything earlier is almost certainly a timezone mistake.
DUE_AT_PAST_GRACE = datetime.timedelta(minutes=5)
DUE_AT_MAX_AHEAD = datetime.timedelta(days=3 * 366)

SNOOZE_MIN_AHEAD = datetime.timedelta(minutes=1)
SNOOZE_MAX_AHEAD = datetime.timedelta(days=30)


def effective_due_at(reminder: ApplicationReminder) -> Optional[datetime.datetime]:
    """When the reminder should next alert, or None once it is finished."""
    if reminder.status == "snoozed":
        return reminder.snoozed_until or reminder.due_at
    if reminder.status == "pending":
        return reminder.due_at
    return None


def is_overdue(reminder: ApplicationReminder, now: datetime.datetime) -> bool:
    due = effective_due_at(reminder)
    return due is not None and due < now


def to_read(reminder: ApplicationReminder, application: JobApplication, now: datetime.datetime) -> ApplicationReminderRead:
    due = effective_due_at(reminder)
    return ApplicationReminderRead(
        id=reminder.id,
        job_application_id=reminder.job_application_id,
        kind=reminder.kind,
        title=reminder.title,
        notes=reminder.notes,
        due_at=reminder.due_at,
        status=reminder.status,
        snoozed_until=reminder.snoozed_until,
        completed_at=reminder.completed_at,
        effective_due_at=due,
        is_active=reminder.status in ACTIVE_STATUSES,
        is_overdue=due is not None and due < now,
        created_at=reminder.created_at,
        updated_at=reminder.updated_at,
        application=ApplicationSummary.model_validate(application),
    )


def _validated_due_at(due_at: datetime.datetime, now: datetime.datetime) -> datetime.datetime:
    due = clock.to_naive_utc(due_at)
    if due < now - DUE_AT_PAST_GRACE:
        raise InvalidScheduleError("Choose a time in the future for this reminder.")
    if due > now + DUE_AT_MAX_AHEAD:
        raise InvalidScheduleError("A reminder can be set up to 3 years ahead.")
    return due


def get_with_application(
    db: Session, profile_id: int, reminder_id: int
) -> tuple[ApplicationReminder, JobApplication]:
    """The reminder and its parent application, or ReminderNotFoundError.

    Ownership is checked on both rows. reminder.profile_id is denormalized from the parent and
    is what the composite index serves, but the parent's own profile_id is the source of truth
    the denormalized copy came from, so a row where the two ever disagreed would read as absent
    rather than as belonging to either profile.
    """
    row = (
        db.query(ApplicationReminder, JobApplication)
        .join(JobApplication, JobApplication.id == ApplicationReminder.job_application_id)
        .filter(
            ApplicationReminder.id == reminder_id,
            ApplicationReminder.profile_id == profile_id,
            JobApplication.profile_id == profile_id,
        )
        .first()
    )
    if row is None:
        raise ReminderNotFoundError(f"Reminder {reminder_id} not found")
    return row[0], row[1]


def read_reminder(db: Session, profile_id: int, reminder_id: int) -> Optional[ApplicationReminderRead]:
    """The current state of one reminder, or None. Used as an idempotent replay's read-back."""
    try:
        reminder, application = get_with_application(db, profile_id, reminder_id)
    except ReminderNotFoundError:
        return None
    return to_read(reminder, application, clock.utcnow())


def list_active(db: Session, profile_id: int) -> ActiveRemindersResponse:
    """Every pending or snoozed reminder for the profile, soonest first. Served by
    ix_application_reminders_profile_status_due; at most MAX_ACTIVE_REMINDERS_PER_PROFILE rows
    in normal use, so the ordering by effective time is done here rather than in SQL."""
    rows = (
        db.query(ApplicationReminder, JobApplication)
        .join(JobApplication, JobApplication.id == ApplicationReminder.job_application_id)
        .filter(
            ApplicationReminder.profile_id == profile_id,
            JobApplication.profile_id == profile_id,
            ApplicationReminder.status.in_(ACTIVE_STATUSES),
        )
        .all()
    )
    now = clock.utcnow()
    reads = [to_read(reminder, application, now) for reminder, application in rows]
    reads.sort(key=lambda read: (read.effective_due_at, read.id))
    return ActiveRemindersResponse(generated_at=now, reminders=reads)


def list_for_application(db: Session, profile_id: int, application_id: int) -> list[ApplicationReminderRead]:
    """Every reminder on one application, active and finished, in due-time order -- the
    application's reminder history."""
    application = get_job_application(db, profile_id, application_id)
    reminders = (
        db.query(ApplicationReminder)
        .filter(
            ApplicationReminder.job_application_id == application.id,
            ApplicationReminder.profile_id == profile_id,
        )
        .order_by(ApplicationReminder.due_at, ApplicationReminder.id)
        .all()
    )
    now = clock.utcnow()
    return [to_read(reminder, application, now) for reminder in reminders]


def create(
    db: Session,
    profile_id: int,
    application_id: int,
    *,
    kind: str,
    title: str,
    notes: Optional[str],
    due_at: datetime.datetime,
) -> ApplicationReminderRead:
    application = get_job_application(db, profile_id, application_id)
    now = clock.utcnow()
    due = _validated_due_at(due_at, now)
    active_count = (
        db.query(func.count(ApplicationReminder.id))
        .filter(ApplicationReminder.profile_id == profile_id, ApplicationReminder.status.in_(ACTIVE_STATUSES))
        .scalar()
    )
    if active_count >= MAX_ACTIVE_REMINDERS_PER_PROFILE:
        raise TooManyActiveRemindersError(
            f"You already have {MAX_ACTIVE_REMINDERS_PER_PROFILE} active reminders. "
            "Complete or cancel some before adding more."
        )
    reminder = ApplicationReminder(
        job_application_id=application.id,
        profile_id=profile_id,
        kind=kind,
        title=title,
        notes=notes or None,
        due_at=due,
        status="pending",
        created_at=now,
        updated_at=now,
    )
    db.add(reminder)
    db.flush()  # assigns reminder.id for the event's reference_id, inside the same transaction
    notification_service.enqueue_reminder_event(
        db,
        kind=notification_service.REMINDER_CREATED,
        profile_id=profile_id,
        reminder_id=reminder.id,
        reminder_title=reminder.title,
        role_title=application.role_title,
        company_name=application.company_name,
    )
    db.commit()
    return _reread(db, profile_id, reminder.id)


def update_reminder(
    db: Session,
    profile_id: int,
    reminder_id: int,
    *,
    kind: Optional[str] = None,
    title: Optional[str] = None,
    notes: Optional[str] = None,
    due_at: Optional[datetime.datetime] = None,
    clear_notes: bool = False,
) -> ApplicationReminderRead:
    """Edit an active reminder; a new due_at reschedules it (and ends any snooze). Emits no
    event: other devices pick the change up when they reconcile."""
    reminder, application = get_with_application(db, profile_id, reminder_id)
    now = clock.utcnow()
    values: dict = {}
    if kind is not None:
        values["kind"] = kind
    if title is not None:
        values["title"] = title
    if notes is not None:
        values["notes"] = notes or None
    elif clear_notes:
        values["notes"] = None
    if due_at is not None:
        values.update(due_at=_validated_due_at(due_at, now), status="pending", snoozed_until=None)
    if not values:
        return to_read(reminder, application, now)
    values["updated_at"] = now
    if not _transition_from_active(db, profile_id, reminder.id, values):
        db.rollback()
        _raise_missing_or_inactive(db, profile_id, reminder_id, action="edited")
    db.commit()
    return _reread(db, profile_id, reminder.id)


def snooze(
    db: Session,
    profile_id: int,
    reminder_id: int,
    *,
    snooze_minutes: Optional[int] = None,
    snoozed_until: Optional[datetime.datetime] = None,
) -> ApplicationReminderRead:
    """Exactly one of the two arguments (the schema enforces it). Emits no event."""
    get_with_application(db, profile_id, reminder_id)  # 404 before any validation can leak
    now = clock.utcnow()
    if snooze_minutes is not None:
        until = now + datetime.timedelta(minutes=snooze_minutes)
    elif snoozed_until is not None:
        until = clock.to_naive_utc(snoozed_until)
        if until < now + SNOOZE_MIN_AHEAD:
            raise InvalidScheduleError("Snooze until a time at least a minute from now.")
    else:  # pragma: no cover -- ReminderSnooze guarantees one of them
        raise InvalidScheduleError("Choose how long to snooze this reminder.")
    if until > now + SNOOZE_MAX_AHEAD:
        raise InvalidScheduleError("A reminder can be snoozed for up to 30 days.")
    values = {"status": "snoozed", "snoozed_until": until, "updated_at": now}
    if not _transition_from_active(db, profile_id, reminder_id, values):
        db.rollback()
        _raise_missing_or_inactive(db, profile_id, reminder_id, action="snoozed")
    db.commit()
    return _reread(db, profile_id, reminder_id)


def complete(db: Session, profile_id: int, reminder_id: int) -> ApplicationReminderRead:
    return _finish(db, profile_id, reminder_id, to_status="completed", event_kind=notification_service.REMINDER_COMPLETED)


def cancel(db: Session, profile_id: int, reminder_id: int) -> ApplicationReminderRead:
    return _finish(db, profile_id, reminder_id, to_status="cancelled", event_kind=notification_service.REMINDER_CANCELLED)


def delete(db: Session, profile_id: int, reminder_id: int) -> int:
    """Delete from any state. The reminder's past notification_events rows are left alone:
    they are the feed's record of what already happened, and reference_id is deliberately not
    a foreign key (app/models/notification_event.py)."""
    reminder, _ = get_with_application(db, profile_id, reminder_id)
    db.delete(reminder)
    db.commit()
    return reminder_id


# ------------------------------------------------------------------------------- internals


def _finish(db: Session, profile_id: int, reminder_id: int, *, to_status: str, event_kind: str) -> ApplicationReminderRead:
    reminder, application = get_with_application(db, profile_id, reminder_id)
    now = clock.utcnow()
    values = {"status": to_status, "snoozed_until": None, "updated_at": now}
    if to_status == "completed":
        values["completed_at"] = now
    if _transition_from_active(db, profile_id, reminder.id, values):
        notification_service.enqueue_reminder_event(
            db,
            kind=event_kind,
            profile_id=profile_id,
            reminder_id=reminder.id,
            reminder_title=reminder.title,
            role_title=application.role_title,
            company_name=application.company_name,
        )
        db.commit()
        return _reread(db, profile_id, reminder.id)
    # Lost the race, or a retry of a request that already succeeded. Look at the committed row.
    db.rollback()
    current = _current_status(db, profile_id, reminder_id)
    if current is None:
        raise ReminderNotFoundError(f"Reminder {reminder_id} not found")
    if current != to_status:
        raise ReminderNotActiveError(f"This reminder is already {current}.")
    return _reread(db, profile_id, reminder_id)  # already in the requested state: no new event


def _transition_from_active(db: Session, profile_id: int, reminder_id: int, values: dict) -> bool:
    """Apply `values` only if the reminder is still pending or snoozed. True if it was."""
    result = db.execute(
        update(ApplicationReminder)
        .where(
            ApplicationReminder.id == reminder_id,
            ApplicationReminder.profile_id == profile_id,
            ApplicationReminder.status.in_(ACTIVE_STATUSES),
        )
        .values(**values)
        .execution_options(synchronize_session=False)
    )
    return result.rowcount == 1


def _current_status(db: Session, profile_id: int, reminder_id: int) -> Optional[str]:
    row = (
        db.query(ApplicationReminder.status)
        .filter(ApplicationReminder.id == reminder_id, ApplicationReminder.profile_id == profile_id)
        .first()
    )
    return row[0] if row is not None else None


def _raise_missing_or_inactive(db: Session, profile_id: int, reminder_id: int, *, action: str) -> NoReturn:
    current = _current_status(db, profile_id, reminder_id)
    if current is None:
        raise ReminderNotFoundError(f"Reminder {reminder_id} not found")
    raise ReminderNotActiveError(f"This reminder is already {current}, so it can't be {action}.")


def _reread(db: Session, profile_id: int, reminder_id: int) -> ApplicationReminderRead:
    """A fresh read after a commit. The conditional UPDATEs above bypass the session's identity
    map, so an instance loaded before them must never be used to build a response."""
    db.expire_all()
    reminder, application = get_with_application(db, profile_id, reminder_id)
    return to_read(reminder, application, clock.utcnow())
