"""TALVIORA AI M4 Phase 3 -- deterministic application analytics.

Every number is recomputed at request time from persisted rows: job_applications for the
cohort and the current pipeline, job_application_status_events (append-only, the analytics'
source of truth per app/models/job_application.py) for what happened to each application.
Nothing is cached or stored, so a status change is reflected on the very next read.

Two separate views, never mixed:

* historical -- a cohort: the applications whose applied_at falls in [start, end). Outcomes are
  whatever the status history records for those applications up to the moment of the request,
  including responses that arrived after `end`. A cohort read today and next week can differ,
  but only because more employers answered.
* current_pipeline -- where every application stands right now, regardless of period.

Definitions (also returned verbatim in the response, so the client shows the same words):

* submitted: distinct applications with applied_at in the period.
* employer response: the first status event after applied_at whose to_status is assessment,
  interview, offer or rejected. A rejection is a response. on_hold is not (it may be either
  side's decision), and neither is withdrawn (always the candidate's).
* withdrawn before response: a withdrawn event after applied_at with no employer response
  before it. These leave the denominator; an application withdrawn after a response stays in
  it and counts as responded.
* eligible = submitted - withdrawn before response. Every rate below uses this denominator.
* response rate = eligible applications with an employer response / eligible.
* interview conversion = eligible applications that reached the interview stage (a to_status
  of interview, or offer, which is later in the same funnel) / eligible.
* offer rate = eligible applications that reached offer / eligible.
* mean time to first response = arithmetic mean (never the median) of
  first_response_at - applied_at over eligible applications with a response, in hours.

Each application is one row of one grouped query, so no application can be counted twice.
"""

import datetime
from dataclasses import dataclass
from typing import Optional

from sqlalchemy import and_, case, func
from sqlalchemy.orm import Session

from app.models.job_application import (
    JOB_APPLICATION_SOURCES,
    JOB_APPLICATION_STATUSES,
    JobApplication,
    JobApplicationStatusEvent,
)
from app.schemas.job_applications import (
    AnalyticsPeriod,
    ApplicationAnalyticsRead,
    CurrentPipeline,
    HistoricalAnalytics,
    MeanDurationMetric,
    RateMetric,
    SourcePerformance,
    StatusCount,
)
from app.services.job_applications import clock
from app.services.job_applications.exceptions import InvalidPeriodError

RESPONSE_STATUSES = ("assessment", "interview", "offer", "rejected")
INTERVIEW_STAGE_STATUSES = ("interview", "offer")
TERMINAL_STATUSES = ("rejected", "withdrawn")

DEFAULT_PERIOD = datetime.timedelta(days=90)
MAX_PERIOD = datetime.timedelta(days=5 * 366)
# Below this many eligible applications a rate is reported, but flagged as not conclusive.
SMALL_SAMPLE_THRESHOLD = 10

DEFINITIONS = {
    "period": (
        "Applications whose applied date falls from the start of the period up to, but not including, its end (UTC)."
    ),
    "applications_submitted": "Distinct applications with an applied date inside the period.",
    "employer_response": (
        "The first status change after applying to assessment, interview, offer or rejected. "
        "A rejection counts as a response."
    ),
    "withdrawn_before_response": (
        "Applications you withdrew before any employer response. They are left out of every rate below."
    ),
    "eligible_applications": "Applications submitted minus those withdrawn before a response.",
    "response_rate": "Eligible applications with an employer response, divided by eligible applications.",
    "interview_conversion": (
        "Eligible applications that reached the interview stage (interview or offer), divided by eligible applications."
    ),
    "offer_rate": "Eligible applications that reached an offer, divided by eligible applications.",
    "mean_time_to_first_response": (
        "The average (mean) time from applying to the first employer response, over eligible applications "
        "that received one."
    ),
    "active_applications": "Applications currently in any status other than rejected or withdrawn.",
}


@dataclass(frozen=True)
class CohortRow:
    application_id: int
    source: str
    applied_at: datetime.datetime
    first_response_at: Optional[datetime.datetime]
    withdrawn_at: Optional[datetime.datetime]
    reached_interview: bool
    reached_offer: bool

    @property
    def withdrawn_before_response(self) -> bool:
        if self.withdrawn_at is None:
            return False
        return self.first_response_at is None or self.withdrawn_at < self.first_response_at


def resolve_period(
    start: Optional[datetime.datetime], end: Optional[datetime.datetime], now: datetime.datetime
) -> tuple[datetime.datetime, datetime.datetime]:
    """Aware request bounds to naive UTC, defaulting to the 90 days ending now."""
    end_utc = clock.to_naive_utc(end) if end is not None else now
    start_utc = clock.to_naive_utc(start) if start is not None else end_utc - DEFAULT_PERIOD
    if start_utc >= end_utc:
        raise InvalidPeriodError("The start of the period must be before its end.")
    if end_utc - start_utc > MAX_PERIOD:
        raise InvalidPeriodError("Choose a period of at most 5 years.")
    return start_utc, end_utc


def load_cohort(db: Session, profile_id: int, start: datetime.datetime, end: datetime.datetime) -> list[CohortRow]:
    """One grouped query: every application applied in [start, end) with its first response,
    its withdrawal, and whether it reached the interview and offer stages. Events before
    applied_at are ignored (the on_hold path can reach assessment before applying)."""
    app = JobApplication
    event = JobApplicationStatusEvent
    after_applied = event.changed_at >= app.applied_at
    first_response = func.min(case((and_(event.to_status.in_(RESPONSE_STATUSES), after_applied), event.changed_at)))
    withdrawn = func.min(case((and_(event.to_status == "withdrawn", after_applied), event.changed_at)))
    reached_interview = func.max(case((and_(event.to_status.in_(INTERVIEW_STAGE_STATUSES), after_applied), 1), else_=0))
    reached_offer = func.max(case((and_(event.to_status == "offer", after_applied), 1), else_=0))
    rows = (
        db.query(app.id, app.source, app.applied_at, first_response, withdrawn, reached_interview, reached_offer)
        .outerjoin(event, event.job_application_id == app.id)
        .filter(
            app.profile_id == profile_id,
            app.applied_at.isnot(None),
            app.applied_at >= start,
            app.applied_at < end,
        )
        .group_by(app.id, app.source, app.applied_at)
        .all()
    )
    return [
        CohortRow(
            application_id=row[0],
            source=row[1],
            applied_at=row[2],
            first_response_at=_as_datetime(row[3]),
            withdrawn_at=_as_datetime(row[4]),
            reached_interview=bool(row[5]),
            reached_offer=bool(row[6]),
        )
        for row in rows
    ]


def _as_datetime(value) -> Optional[datetime.datetime]:
    """MIN() over a CASE comes back typed on PostgreSQL, and as the stored ISO text on SQLite
    when the dialect cannot infer the expression's type."""
    if value is None or isinstance(value, datetime.datetime):
        return value
    return datetime.datetime.fromisoformat(str(value))


def _rate(numerator: int, denominator: int) -> RateMetric:
    return RateMetric(
        numerator=numerator,
        denominator=denominator,
        rate=round(numerator / denominator, 4) if denominator else None,
    )


@dataclass(frozen=True)
class CohortSummary:
    submitted: int
    withdrawn_before_response: int
    eligible: int
    responded: int
    reached_interview: int
    reached_offer: int
    mean_response_hours: Optional[float]


def summarise(rows: list[CohortRow]) -> CohortSummary:
    eligible = [row for row in rows if not row.withdrawn_before_response]
    responded = [row for row in eligible if row.first_response_at is not None]
    hours = [(row.first_response_at - row.applied_at).total_seconds() / 3600 for row in responded]
    return CohortSummary(
        submitted=len(rows),
        withdrawn_before_response=len(rows) - len(eligible),
        eligible=len(eligible),
        responded=len(responded),
        reached_interview=sum(1 for row in eligible if row.reached_interview),
        reached_offer=sum(1 for row in eligible if row.reached_offer),
        mean_response_hours=round(sum(hours) / len(hours), 1) if hours else None,
    )


def _sample_note(submitted: int, eligible: int) -> Optional[str]:
    if submitted == 0:
        return "No applications were submitted in this period, so there is nothing to measure yet."
    if eligible == 0:
        return "Every application in this period was withdrawn before an employer responded, so there is nothing to measure."
    if eligible < SMALL_SAMPLE_THRESHOLD:
        plural = "application" if eligible == 1 else "applications"
        return f"Based on {eligible} {plural}. That is too few to treat these rates as reliable."
    return None


def current_pipeline(db: Session, profile_id: int) -> CurrentPipeline:
    counts = dict(
        db.query(JobApplication.status, func.count(JobApplication.id))
        .filter(JobApplication.profile_id == profile_id)
        .group_by(JobApplication.status)
        .all()
    )
    total = sum(counts.values())
    terminal = sum(counts.get(status, 0) for status in TERMINAL_STATUSES)
    return CurrentPipeline(
        total_applications=total,
        active_applications=total - terminal,
        status_distribution=[StatusCount(status=status, count=counts.get(status, 0)) for status in JOB_APPLICATION_STATUSES],
    )


def compute(
    db: Session,
    profile_id: int,
    *,
    start: Optional[datetime.datetime] = None,
    end: Optional[datetime.datetime] = None,
) -> ApplicationAnalyticsRead:
    now = clock.utcnow()
    period_start, period_end = resolve_period(start, end, now)
    rows = load_cohort(db, profile_id, period_start, period_end)
    overall = summarise(rows)
    by_source = []
    for source in JOB_APPLICATION_SOURCES:
        summary = summarise([row for row in rows if row.source == source])
        by_source.append(
            SourcePerformance(
                source=source,
                applications_submitted=summary.submitted,
                eligible_applications=summary.eligible,
                response_rate=_rate(summary.responded, summary.eligible),
                interview_conversion=_rate(summary.reached_interview, summary.eligible),
                offer_rate=_rate(summary.reached_offer, summary.eligible),
            )
        )
    historical = HistoricalAnalytics(
        applications_submitted=overall.submitted,
        withdrawn_before_response=overall.withdrawn_before_response,
        eligible_applications=overall.eligible,
        response_rate=_rate(overall.responded, overall.eligible),
        interview_conversion=_rate(overall.reached_interview, overall.eligible),
        offer_rate=_rate(overall.reached_offer, overall.eligible),
        mean_time_to_first_response=MeanDurationMetric(mean_hours=overall.mean_response_hours, sample_size=overall.responded),
        by_source=by_source,
        is_small_sample=overall.eligible < SMALL_SAMPLE_THRESHOLD,
        sample_note=_sample_note(overall.submitted, overall.eligible),
    )
    return ApplicationAnalyticsRead(
        generated_at=now,
        period=AnalyticsPeriod(start=period_start, end=period_end),
        historical=historical,
        current_pipeline=current_pipeline(db, profile_id),
        definitions=DEFINITIONS,
    )
