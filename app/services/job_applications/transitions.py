"""The JobApplication status transition graph (Phase 1 section 2).

Kept as a single explicit table, not inferred from field values, so the API schema, this
validator, and a human reading the approved design are all looking at the same thing. Where
each status can go next; "rejected" and "withdrawn" are both terminal, and they are kept
distinct everywhere (never merged into one "closed" status the way saved_jobs' pipeline uses)
because the M4 analytics formulas are built on telling an employer-ended outcome apart from a
candidate-ended one.
"""

from app.services.job_applications.exceptions import InvalidStatusTransitionError

JOB_APPLICATION_TRANSITIONS: dict[str, tuple[str, ...]] = {
    "saved": ("interested", "preparing", "applied", "withdrawn", "on_hold"),
    "interested": ("preparing", "applied", "withdrawn", "on_hold"),
    "preparing": ("applied", "withdrawn", "on_hold"),
    "applied": ("assessment", "interview", "offer", "rejected", "withdrawn", "on_hold"),
    "assessment": ("interview", "offer", "rejected", "withdrawn", "on_hold"),
    "interview": ("assessment", "offer", "rejected", "withdrawn", "on_hold"),
    "offer": ("rejected", "withdrawn", "on_hold"),
    "on_hold": ("interested", "preparing", "applied", "assessment", "interview", "offer", "rejected", "withdrawn"),
    "rejected": (),
    "withdrawn": (),
}


def assert_valid_transition(current_status: str, target_status: str) -> None:
    """Raise unless `current_status -> target_status` is an allowed move.

    `target_status == current_status` is deliberately not handled here -- the caller treats it
    as a no-op (200, no new job_application_status_events row) before ever reaching this
    check, so this function only ever sees a real attempted change.
    """
    allowed = JOB_APPLICATION_TRANSITIONS.get(current_status, ())
    if target_status not in allowed:
        raise InvalidStatusTransitionError(
            f"Cannot move a job application from '{current_status}' to '{target_status}'. "
            f"Valid next states from '{current_status}' are: {', '.join(allowed) or '(none -- terminal)'}."
        )
