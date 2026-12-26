"""The one place M4 Phase 3 reads the current time and normalises client timestamps.

Naive UTC throughout, matching every M4 column default (see service._utcnow): the database
stores naive UTC, responses carry naive UTC, and an offset-aware value arriving in a request is
converted to UTC and stripped of its tzinfo exactly once, here.

utcnow() is always called through the module (`clock.utcnow()`), never imported by name, so a
test can pin time with `monkeypatch.setattr(clock, "utcnow", ...)` and every lifecycle check,
read model and Next Actions rule sees the same instant.
"""

import datetime


def utcnow() -> datetime.datetime:
    return datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None)


def to_naive_utc(value: datetime.datetime) -> datetime.datetime:
    """Convert an offset-aware datetime to naive UTC.

    A naive value is refused rather than guessed at. The request schemas only admit aware
    datetimes (a naive "09:30" could be any of 38 offsets), so reaching here with one is a
    programming error, not a user error.
    """
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("expected an offset-aware datetime")
    return value.astimezone(datetime.timezone.utc).replace(tzinfo=None)
