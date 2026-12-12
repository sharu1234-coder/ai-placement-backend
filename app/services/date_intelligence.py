"""Deterministic (non-AI) interpretation of resume date text -- TALVIORA AI M3 Feature C.

The AI extraction layer (ResumeExperience.dates_text / ResumeEducation.dates_text, see
app/ai/schemas/resume.py) only ever copies verbatim date text it finds in the resume; it
never splits, normalizes, or judges it. Every normalized value, every "missing" vs
"ambiguous" vs "invalid" verdict, and every duration is produced here instead, so:

- a missing end date is never assumed to mean current employment (it is reported as
  "missing", current only when the text itself says "Present"/"Current"/etc.)
- an unparseable or self-contradictory date is reported as "invalid", never silently dropped
  or guessed at
- a date that could be read more than one way (e.g. "03/04/2022", day/month order unknown)
  is reported as "ambiguous" and never resolved by picking one reading
- a duration is computed only when both ends of a range are concretely known
"""

from __future__ import annotations

import itertools
import re
from dataclasses import dataclass
from typing import List, Literal, Optional

DateInterpretationStatus = Literal["ok", "missing", "incomplete", "ambiguous", "invalid"]

_CURRENT_WORDS = {"present", "current", "currently", "ongoing", "now", "today"}

_MONTHS = {
    "jan": 1, "january": 1, "feb": 2, "february": 2, "mar": 3, "march": 3,
    "apr": 4, "april": 4, "may": 5, "jun": 6, "june": 6, "jul": 7, "july": 7,
    "aug": 8, "august": 8, "sep": 9, "sept": 9, "september": 9, "oct": 10, "october": 10,
    "nov": 11, "november": 11, "dec": 12, "december": 12,
}
_SEASONS = {"spring", "summer", "fall", "autumn", "winter"}

_MONTH_YEAR_RE = re.compile(r"^([A-Za-z]+)\.?\s+(\d{4})$")
_SEASON_YEAR_RE = re.compile(r"^([A-Za-z]+)\s+(\d{4})$")
_NUMERIC_MONTH_YEAR_RE = re.compile(r"^(\d{1,2})[/-](\d{4})$")
# ISO-ish year-first order ("2022-05"). The month side is 1-2 digits, which a tight
# year-year range's 4-digit second group never satisfies, so this never collides with
# _TIGHT_YEAR_RANGE_RE below.
_ISO_YEAR_MONTH_RE = re.compile(r"^(\d{4})-(\d{1,2})$")
_YEAR_ONLY_RE = re.compile(r"^(\d{4})$")
# Two numeric groups joined by a bare hyphen with no separating space is only ever a tight
# year range in practice ("2021-2023") -- anything shaped like a single numeric month/year
# date ("05-2022") has a 1-2 digit side, which this pattern's 4-digit groups exclude, so the
# two never collide.
_TIGHT_YEAR_RANGE_RE = re.compile(r"^(\d{4})-(\d{4})$")
# A full D/M/Y (or M/D/Y) numeric date with no locale information to say which side is the
# day and which is the month -- e.g. "03/04/2022" is 3 April or 4 March depending on
# convention. Resumes essentially never need day-level precision, so this is treated as
# genuinely ambiguous rather than guessed at either way.
_AMBIGUOUS_FULL_DATE_RE = re.compile(r"^(\d{1,2})[/-](\d{1,2})[/-](\d{4})$")
# A range delimiter must be a dash with whitespace on both sides, an en/em dash (which never
# appears inside a single date token), or " to "/" until " -- never a bare ASCII hyphen with
# no surrounding space, which is how a numeric date like "2022-05" is written.
_RANGE_SPLIT_RE = re.compile(r"\s*[–—]\s*|\s+-\s+|\s+to\s+|\s+until\s+", re.IGNORECASE)

_FAR_FUTURE = 10**9


@dataclass(frozen=True)
class ParsedDatePoint:
    normalized: Optional[str]  # "YYYY-MM" or "YYYY"; None only when is_current is True
    is_current: bool = False


@dataclass(frozen=True)
class _PointOutcome:
    point: Optional[ParsedDatePoint]
    ambiguous: bool = False


@dataclass(frozen=True)
class DateInterpretation:
    entry_index: int
    raw_text: Optional[str]
    normalized_start: Optional[str]
    normalized_end: Optional[str]
    is_current: bool
    status: DateInterpretationStatus
    notes: str


@dataclass(frozen=True)
class OverlapFinding:
    """Deliberately has no computed overlap window: the two entries being compared may
    differ in precision (one month-level, one year-only), and projecting an exact start/end
    for the overlap itself would state more precision than the resume text actually gives."""

    first_entry_index: int
    second_entry_index: int
    note: str


def _parse_date_point(text: str) -> _PointOutcome:
    stripped = text.strip().rstrip(".")
    if not stripped:
        return _PointOutcome(point=None)

    lowered = stripped.lower()
    if lowered in _CURRENT_WORDS:
        return _PointOutcome(point=ParsedDatePoint(normalized=None, is_current=True))

    if _AMBIGUOUS_FULL_DATE_RE.match(stripped):
        return _PointOutcome(point=None, ambiguous=True)

    m = _MONTH_YEAR_RE.match(stripped)
    if m:
        month = _MONTHS.get(m.group(1).lower())
        if month:
            return _PointOutcome(point=ParsedDatePoint(normalized=f"{m.group(2)}-{month:02d}"))

    m = _NUMERIC_MONTH_YEAR_RE.match(stripped)
    if m:
        month = int(m.group(1))
        if 1 <= month <= 12:
            return _PointOutcome(point=ParsedDatePoint(normalized=f"{m.group(2)}-{month:02d}"))

    m = _ISO_YEAR_MONTH_RE.match(stripped)
    if m:
        month = int(m.group(2))
        if 1 <= month <= 12:
            return _PointOutcome(point=ParsedDatePoint(normalized=f"{m.group(1)}-{month:02d}"))

    m = _SEASON_YEAR_RE.match(stripped)
    if m and m.group(1).lower() in _SEASONS:
        return _PointOutcome(point=ParsedDatePoint(normalized=m.group(2)))

    m = _YEAR_ONLY_RE.match(stripped)
    if m:
        return _PointOutcome(point=ParsedDatePoint(normalized=m.group(1)))

    return _PointOutcome(point=None)


def interpret_entry_dates(entry_index: int, raw_text: Optional[str]) -> DateInterpretation:
    """One verdict for one resume experience/education entry's date text. Never raises --
    every input, however malformed, resolves to a status rather than an exception, since a
    bad date on one entry must never abort analysis of the rest of the resume."""
    if raw_text is None or not raw_text.strip():
        return DateInterpretation(
            entry_index=entry_index,
            raw_text=raw_text,
            normalized_start=None,
            normalized_end=None,
            is_current=False,
            status="missing",
            notes="No date information was found for this entry.",
        )

    stripped = raw_text.strip()

    # Try the whole string as a single date point first -- this is what lets a tight
    # single-token numeric date like "2022-05" resolve immediately, before any range-split
    # logic (which exists only for two-sided ranges) ever sees it.
    whole = _parse_date_point(stripped)
    if whole.ambiguous:
        return DateInterpretation(
            entry_index, stripped, None, None, False, "ambiguous",
            "This date could be read more than one way and was not auto-resolved.",
        )
    if whole.point is not None:
        if whole.point.is_current:
            return DateInterpretation(
                entry_index, stripped, None, None, True, "incomplete",
                "Marked as current, but no start date was found.",
            )
        return DateInterpretation(
            entry_index, stripped, whole.point.normalized, None, False, "incomplete",
            "Only one date was found; no end date or range was stated.",
        )

    m = _TIGHT_YEAR_RANGE_RE.match(stripped)
    if m:
        return DateInterpretation(
            entry_index, stripped, m.group(1), m.group(2), False, "ok", "",
        )

    parts = [p for p in _RANGE_SPLIT_RE.split(stripped) if p.strip()]
    if len(parts) != 2:
        return DateInterpretation(
            entry_index, stripped, None, None, False, "invalid",
            f'Could not interpret "{stripped}" as a date or date range.',
        )

    start_outcome = _parse_date_point(parts[0])
    end_outcome = _parse_date_point(parts[1])

    if start_outcome.ambiguous or end_outcome.ambiguous:
        return DateInterpretation(
            entry_index, stripped, None, None, False, "ambiguous",
            "One of the dates in this range could be read more than one way and was not "
            "auto-resolved.",
        )
    if start_outcome.point is None or end_outcome.point is None:
        return DateInterpretation(
            entry_index, stripped, None, None, False, "invalid",
            f'Could not interpret one or both dates in "{stripped}".',
        )
    if start_outcome.point.is_current:
        return DateInterpretation(
            entry_index, stripped, None, None, False, "invalid",
            'The start of this range reads as "present", which is not a valid start date.',
        )

    is_current = end_outcome.point.is_current
    return DateInterpretation(
        entry_index=entry_index,
        raw_text=stripped,
        normalized_start=start_outcome.point.normalized,
        normalized_end=None if is_current else end_outcome.point.normalized,
        is_current=is_current,
        status="ok",
        notes="",
    )


def _month_index(date_str: str, *, as_end: bool) -> int:
    """A "YYYY" value has no stated month, so it is treated as the earliest possible month
    (January) when used as a range start and the latest possible (December) when used as a
    range end -- the widest honest interval the text supports, never a guessed exact month."""
    if len(date_str) == 4:
        return int(date_str) * 12 + (12 if as_end else 1)
    year_str, month_str = date_str.split("-")
    return int(year_str) * 12 + int(month_str)


def _start_bound(entry: DateInterpretation) -> int:
    assert entry.normalized_start is not None
    return _month_index(entry.normalized_start, as_end=False)


def _end_bound(entry: DateInterpretation) -> int:
    if entry.normalized_end is None:  # current / ongoing -- open-ended
        return _FAR_FUTURE
    return _month_index(entry.normalized_end, as_end=True)


def detect_overlaps(interpretations: List[DateInterpretation]) -> List[OverlapFinding]:
    """Compares only status=="ok" entries with a resolvable start. An ambiguous, invalid,
    missing, or incomplete entry has no reliable range to compare, and treating it as either
    "overlaps" or "does not overlap" would assert more than the text actually supports."""
    usable = [i for i in interpretations if i.status == "ok" and i.normalized_start is not None]
    findings: List[OverlapFinding] = []
    for a, b in itertools.combinations(usable, 2):
        if _start_bound(a) <= _end_bound(b) and _start_bound(b) <= _end_bound(a):
            findings.append(
                OverlapFinding(
                    first_entry_index=a.entry_index,
                    second_entry_index=b.entry_index,
                    note=f"Entries {a.entry_index} and {b.entry_index} have overlapping date ranges.",
                )
            )
    return findings


def duration_months(entry: DateInterpretation, *, as_of: Optional[str] = None) -> Optional[int]:
    """Whole months spanned by this entry, or None when the evidence is insufficient to
    compute one. as_of (a "YYYY-MM" string) is required to size a still-current role --
    this module never calls into wall-clock time itself, since that would make the same
    stored entry's computed duration silently change every time it is re-read."""
    if entry.status != "ok" or entry.normalized_start is None:
        return None
    end = entry.normalized_end
    if end is None:
        if as_of is None:
            return None
        end = as_of
    start_idx = _month_index(entry.normalized_start, as_end=False)
    end_idx = _month_index(end, as_end=True)
    if end_idx < start_idx:
        return None
    return end_idx - start_idx + 1
