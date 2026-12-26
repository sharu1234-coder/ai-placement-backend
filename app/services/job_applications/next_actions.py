"""TALVIORA AI M4 Phase 3 -- the deterministic Next Actions engine.

Which actions exist is decided here, by fixed rules over persisted rows, and nowhere else.
No model is consulted for whether to recommend something, and the explanation text is
assembled only from facts the rule itself established (counts, statuses, elapsed time), so
nothing in a response is invented. Explanations deliberately state elapsed time ("3 days ago")
rather than calendar dates: the server does not know the student's timezone, and
relevant_date carries the exact instant for the client to format locally.

Rules, in the order they are evaluated:

  complete_overdue_reminder  high    an active reminder whose effective due time has passed
  prepare_for_interview      high/medium  a pending interview in the next 7 days (high within
                                     48 hours), on an application that is still open
  review_offer               high    an application currently at offer
  follow_up_application      medium  an application at applied / assessment / interview with
                                     no activity for 7 days, no active reminder and no
                                     upcoming interview
  revisit_pipeline           low     open applications exist, and none of the profile's
                                     applications has had activity for 14 days
  start_pipeline             low     no open applications at all

"Activity" on an application is the latest of: its creation, its latest status change, its
latest completed reminder, and its latest past, non-cancelled interview.

Dismissal (app/models/next_action_dismissal.py). Each rule builds its fingerprint from exactly
the inputs its eligibility check reads for that subject, prefixed with a version. A dismissal
hides a recommendation only while a freshly computed fingerprint equals the stored one; the
moment an input changes (the reminder is snoozed to a new time, the interview is moved, the
application has new activity), the stored fingerprint no longer matches and the
recommendation returns. Time passing on its own never changes a fingerprint, so a dismissed
recommendation does not reappear merely because another day went by.
"""

import datetime
from dataclasses import dataclass
from typing import Optional

from sqlalchemy import case, func
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.models.application_interview import ApplicationInterview
from app.models.application_reminder import ApplicationReminder
from app.models.job_application import JobApplication, JobApplicationStatusEvent
from app.models.next_action_dismissal import NextActionDismissal
from app.schemas.job_applications import NextActionRead, NextActionsResponse
from app.services.job_applications import clock
from app.services.job_applications.exceptions import NextActionNotCurrentError
from app.services.job_applications.reminders import ACTIVE_STATUSES as ACTIVE_REMINDER_STATUSES
from app.services.job_applications.reminders import effective_due_at

FINGERPRINT_VERSION = "v1"

PRIORITY_RANK = {"high": 0, "medium": 1, "low": 2}

INTERVIEW_PREP_WINDOW = datetime.timedelta(days=7)
INTERVIEW_URGENT_WINDOW = datetime.timedelta(hours=48)
STALE_APPLICATION_AFTER = datetime.timedelta(days=7)
INACTIVE_PIPELINE_AFTER = datetime.timedelta(days=14)

FOLLOW_UP_STATUSES = ("applied", "assessment", "interview")
TERMINAL_APPLICATION_STATUSES = ("rejected", "withdrawn")

_STATUS_LABELS = {
    "saved": "saved",
    "interested": "interested",
    "preparing": "preparing",
    "applied": "applied",
    "assessment": "assessment",
    "interview": "interview",
    "offer": "offer",
    "rejected": "rejected",
    "withdrawn": "withdrawn",
    "on_hold": "on hold",
}
_INTERVIEW_TYPE_LABELS = {
    "phone_screen": "phone screen",
    "technical": "technical",
    "hr": "HR",
    "managerial": "managerial",
    "behavioral": "behavioral",
    "assessment": "assessment",
    "panel": "panel",
    "final": "final",
    "other": "",
}


@dataclass(frozen=True)
class Candidate:
    action_type: str
    priority: str
    title: str
    explanation: str
    subject_type: str
    subject_id: int
    fingerprint: str
    relevant_date: Optional[datetime.datetime] = None
    job_application_id: Optional[int] = None
    interview_id: Optional[int] = None
    reminder_id: Optional[int] = None

    @property
    def action_id(self) -> str:
        return f"{self.action_type}:{self.subject_type}:{self.subject_id}"

    @property
    def dismissal_key(self) -> tuple[str, str, int]:
        return (self.action_type, self.subject_type, self.subject_id)

    def to_read(self) -> NextActionRead:
        return NextActionRead(
            action_id=self.action_id,
            action_type=self.action_type,
            priority=self.priority,
            title=self.title,
            explanation=self.explanation,
            subject_type=self.subject_type,
            subject_id=self.subject_id,
            job_application_id=self.job_application_id,
            interview_id=self.interview_id,
            reminder_id=self.reminder_id,
            relevant_date=self.relevant_date,
            fingerprint=self.fingerprint,
        )


def _fingerprint(*parts: object) -> str:
    def render(part: object) -> str:
        if part is None:
            return "none"
        if isinstance(part, datetime.datetime):
            return part.isoformat()
        return str(part)

    return "|".join([FINGERPRINT_VERSION, *(render(part) for part in parts)])


def _elapsed(delta: datetime.timedelta) -> str:
    """'less than an hour', '5 hours', '3 days' -- deliberately coarse and never a date."""
    hours = int(delta.total_seconds() // 3600)
    if hours < 1:
        return "less than an hour"
    if hours < 48:
        return f"{hours} hour{'s' if hours != 1 else ''}"
    days = hours // 24
    return f"{days} days"


def _days(delta: datetime.timedelta) -> int:
    return int(delta.total_seconds() // 86400)


@dataclass
class _Snapshot:
    """Everything the rules read, loaded in a fixed handful of queries (no per-row queries)."""

    applications: dict[int, JobApplication]
    last_status_change: dict[int, datetime.datetime]
    offer_since: dict[int, datetime.datetime]
    last_reminder_completion: dict[int, datetime.datetime]
    last_past_interview: dict[int, datetime.datetime]
    active_reminders: list[ApplicationReminder]
    pending_interviews: list[ApplicationInterview]

    def last_activity(self, application: JobApplication) -> datetime.datetime:
        moments = [
            application.created_at,
            self.last_status_change.get(application.id),
            self.last_reminder_completion.get(application.id),
            self.last_past_interview.get(application.id),
        ]
        return max(moment for moment in moments if moment is not None)


def _load(db: Session, profile_id: int, now: datetime.datetime) -> _Snapshot:
    applications = {
        application.id: application
        for application in db.query(JobApplication).filter(JobApplication.profile_id == profile_id).all()
    }
    event = JobApplicationStatusEvent
    status_rows = (
        db.query(
            event.job_application_id,
            func.max(event.changed_at),
            func.max(case((event.to_status == "offer", event.changed_at))),
        )
        .join(JobApplication, JobApplication.id == event.job_application_id)
        .filter(JobApplication.profile_id == profile_id)
        .group_by(event.job_application_id)
        .all()
    )
    completion_rows = (
        db.query(ApplicationReminder.job_application_id, func.max(ApplicationReminder.completed_at))
        .filter(ApplicationReminder.profile_id == profile_id, ApplicationReminder.status == "completed")
        .group_by(ApplicationReminder.job_application_id)
        .all()
    )
    past_interview_rows = (
        db.query(ApplicationInterview.job_application_id, func.max(ApplicationInterview.scheduled_at))
        .filter(
            ApplicationInterview.profile_id == profile_id,
            ApplicationInterview.outcome != "cancelled",
            ApplicationInterview.scheduled_at.isnot(None),
            ApplicationInterview.scheduled_at <= now,
        )
        .group_by(ApplicationInterview.job_application_id)
        .all()
    )
    active_reminders = (
        db.query(ApplicationReminder)
        .filter(ApplicationReminder.profile_id == profile_id, ApplicationReminder.status.in_(ACTIVE_REMINDER_STATUSES))
        .all()
    )
    pending_interviews = (
        db.query(ApplicationInterview)
        .filter(ApplicationInterview.profile_id == profile_id, ApplicationInterview.outcome == "pending")
        .all()
    )
    return _Snapshot(
        applications=applications,
        last_status_change={row[0]: _dt(row[1]) for row in status_rows if row[1] is not None},
        offer_since={row[0]: _dt(row[2]) for row in status_rows if row[2] is not None},
        last_reminder_completion={row[0]: _dt(row[1]) for row in completion_rows if row[1] is not None},
        last_past_interview={row[0]: _dt(row[1]) for row in past_interview_rows if row[1] is not None},
        active_reminders=[r for r in active_reminders if r.job_application_id in applications],
        pending_interviews=[i for i in pending_interviews if i.job_application_id in applications],
    )


def _dt(value) -> datetime.datetime:
    """MAX() over a CASE may come back as ISO text on SQLite; see analytics._as_datetime."""
    if isinstance(value, datetime.datetime):
        return value
    return datetime.datetime.fromisoformat(str(value))


# ------------------------------------------------------------------------------------ rules


def _overdue_reminders(snapshot: _Snapshot, now: datetime.datetime) -> list[Candidate]:
    out = []
    for reminder in snapshot.active_reminders:
        due = effective_due_at(reminder)
        if due is None or due >= now:
            continue
        application = snapshot.applications[reminder.job_application_id]
        out.append(
            Candidate(
                action_type="complete_overdue_reminder",
                priority="high",
                title=f"Finish your reminder: {reminder.title}",
                explanation=(
                    f"This reminder for {application.role_title} at {application.company_name} was due "
                    f"{_elapsed(now - due)} ago and is still open. Complete it, or snooze it to a better time."
                ),
                subject_type="application_reminder",
                subject_id=reminder.id,
                fingerprint=_fingerprint(reminder.status, due),
                relevant_date=due,
                job_application_id=application.id,
                reminder_id=reminder.id,
            )
        )
    return out


def _upcoming_interviews(snapshot: _Snapshot, now: datetime.datetime) -> list[Candidate]:
    out = []
    for interview in snapshot.pending_interviews:
        if interview.scheduled_at is None:
            continue
        until = interview.scheduled_at - now
        if until < datetime.timedelta(0) or until > INTERVIEW_PREP_WINDOW:
            continue
        application = snapshot.applications[interview.job_application_id]
        if application.status in TERMINAL_APPLICATION_STATUSES:
            continue
        type_label = _INTERVIEW_TYPE_LABELS.get(interview.interview_type, "")
        noun = f"{type_label} interview" if type_label else "interview"
        explanation = (
            f"Round {interview.round} for {application.role_title} at {application.company_name} "
            f"starts in {_elapsed(until)}."
        )
        if not interview.prep_notes:
            explanation += " You haven't added any preparation notes for it yet."
        out.append(
            Candidate(
                action_type="prepare_for_interview",
                priority="high" if until <= INTERVIEW_URGENT_WINDOW else "medium",
                title=f"Prepare for your {noun} at {application.company_name}",
                explanation=explanation,
                subject_type="application_interview",
                subject_id=interview.id,
                fingerprint=_fingerprint(interview.outcome, interview.scheduled_at),
                relevant_date=interview.scheduled_at,
                job_application_id=application.id,
                interview_id=interview.id,
            )
        )
    return out


def _offers(snapshot: _Snapshot, now: datetime.datetime) -> list[Candidate]:
    out = []
    for application in snapshot.applications.values():
        if application.status != "offer":
            continue
        since = snapshot.offer_since.get(application.id, application.updated_at)
        out.append(
            Candidate(
                action_type="review_offer",
                priority="high",
                title=f"Decide on your offer from {application.company_name}",
                explanation=(
                    f"You recorded an offer for {application.role_title} at {application.company_name} "
                    f"{_elapsed(now - since)} ago. Review it, then record your decision on the application."
                ),
                subject_type="job_application",
                subject_id=application.id,
                fingerprint=_fingerprint(application.status, since),
                relevant_date=since,
                job_application_id=application.id,
            )
        )
    return out


def _stale_applications(snapshot: _Snapshot, now: datetime.datetime) -> list[Candidate]:
    with_active_reminder = {reminder.job_application_id for reminder in snapshot.active_reminders}
    with_upcoming_interview = {
        interview.job_application_id
        for interview in snapshot.pending_interviews
        if interview.scheduled_at is not None and interview.scheduled_at > now
    }
    out = []
    for application in snapshot.applications.values():
        if application.status not in FOLLOW_UP_STATUSES:
            continue
        if application.id in with_active_reminder or application.id in with_upcoming_interview:
            continue
        last = snapshot.last_activity(application)
        idle = now - last
        if idle < STALE_APPLICATION_AFTER:
            continue
        out.append(
            Candidate(
                action_type="follow_up_application",
                priority="medium",
                title=f"Follow up on {application.role_title} at {application.company_name}",
                explanation=(
                    f"Nothing has happened on this application for {_days(idle)} days, and it is still at the "
                    f"{_STATUS_LABELS[application.status]} stage. A short follow-up message, or a reminder "
                    "to send one, keeps it moving."
                ),
                subject_type="job_application",
                subject_id=application.id,
                fingerprint=_fingerprint(application.status, last),
                relevant_date=last,
                job_application_id=application.id,
            )
        )
    return out


def _pipeline(snapshot: _Snapshot, profile_id: int, now: datetime.datetime) -> list[Candidate]:
    applications = list(snapshot.applications.values())
    open_applications = [a for a in applications if a.status not in TERMINAL_APPLICATION_STATUSES]
    if not open_applications:
        total = len(applications)
        if total == 0:
            explanation = (
                "You aren't tracking any job applications yet. Add the roles you apply to so their follow-ups "
                "and interviews stay in one place."
            )
        else:
            explanation = (
                f"All {total} of your tracked application{'s are' if total != 1 else ' is'} closed. "
                "Add new applications to keep your search moving."
            )
        return [
            Candidate(
                action_type="start_pipeline",
                priority="low",
                title="Add your next application",
                explanation=explanation,
                subject_type="profile",
                subject_id=profile_id,
                fingerprint=_fingerprint("open=0", f"total={total}"),
            )
        ]
    latest = max(snapshot.last_activity(application) for application in applications)
    idle = now - latest
    if idle < INACTIVE_PIPELINE_AFTER:
        return []
    count = len(open_applications)
    return [
        Candidate(
            action_type="revisit_pipeline",
            priority="low",
            title="Revisit your job pipeline",
            explanation=(
                f"None of your applications has had any activity for {_days(idle)} days. You have {count} open "
                f"application{'s' if count != 1 else ''}: update where each one stands, or add new ones."
            ),
            subject_type="profile",
            subject_id=profile_id,
            fingerprint=_fingerprint(f"open={count}", latest),
            relevant_date=latest,
        )
    ]


def candidates(db: Session, profile_id: int, now: datetime.datetime) -> list[Candidate]:
    """Every recommendation that applies right now, dismissed or not, in display order."""
    snapshot = _load(db, profile_id, now)
    found = [
        *_overdue_reminders(snapshot, now),
        *_upcoming_interviews(snapshot, now),
        *_offers(snapshot, now),
        *_stale_applications(snapshot, now),
        *_pipeline(snapshot, profile_id, now),
    ]
    far_future = datetime.datetime.max
    found.sort(key=lambda c: (PRIORITY_RANK[c.priority], c.relevant_date or far_future, c.action_id))
    return found


def _live_dismissals(db: Session, profile_id: int) -> dict[tuple[str, str, int], str]:
    return {
        (row.rule_key, row.subject_type, row.subject_id): row.input_fingerprint
        for row in db.query(NextActionDismissal).filter(NextActionDismissal.profile_id == profile_id).all()
    }


def list_actions(db: Session, profile_id: int, *, limit: int = 20) -> NextActionsResponse:
    now = clock.utcnow()
    found = candidates(db, profile_id, now)
    dismissed = _live_dismissals(db, profile_id)
    visible = [c for c in found if dismissed.get(c.dismissal_key) != c.fingerprint]
    return NextActionsResponse(
        generated_at=now,
        actions=[c.to_read() for c in visible[:limit]],
        total_available=len(visible),
        dismissed_count=len(found) - len(visible),
    )


def dismiss(
    db: Session, profile_id: int, *, action_type: str, subject_type: str, subject_id: int, fingerprint: str
) -> None:
    """Hide one recommendation until its inputs change.

    The recommendation is recomputed here and must currently exist with exactly the fingerprint
    the client saw; otherwise NextActionNotCurrentError, so a stale screen can never dismiss a
    recommendation whose facts have since changed. What gets stored is the server's own
    fingerprint, never anything the client computed. Re-dismissing updates the one row the
    unique constraint allows per (profile, rule, subject).
    """
    now = clock.utcnow()
    match = next(
        (
            c
            for c in candidates(db, profile_id, now)
            if c.action_type == action_type and c.subject_type == subject_type and c.subject_id == subject_id
        ),
        None,
    )
    if match is None or match.fingerprint != fingerprint:
        raise NextActionNotCurrentError("This recommendation has changed. Refresh and try again.")
    if _update_existing(db, profile_id, match, now):
        db.commit()
        return
    try:
        with db.begin_nested():
            db.add(
                NextActionDismissal(
                    profile_id=profile_id,
                    rule_key=match.action_type,
                    subject_type=match.subject_type,
                    subject_id=match.subject_id,
                    input_fingerprint=match.fingerprint,
                    dismissed_at=now,
                )
            )
            db.flush()
        db.commit()
    except IntegrityError:
        # A concurrent dismissal of the same recommendation inserted first. End this
        # transaction so the re-read sees the committed row, then overwrite it with this one.
        db.rollback()
        _update_existing(db, profile_id, match, now)
        db.commit()


def _update_existing(db: Session, profile_id: int, match: Candidate, now: datetime.datetime) -> bool:
    existing = (
        db.query(NextActionDismissal)
        .filter(
            NextActionDismissal.profile_id == profile_id,
            NextActionDismissal.rule_key == match.action_type,
            NextActionDismissal.subject_type == match.subject_type,
            NextActionDismissal.subject_id == match.subject_id,
        )
        .first()
    )
    if existing is None:
        return False
    existing.input_fingerprint = match.fingerprint
    existing.dismissed_at = now
    return True
