from app.services.date_intelligence import (
    DateInterpretation,
    detect_overlaps,
    duration_months,
    interpret_entry_dates,
)


def test_month_year_range():
    result = interpret_entry_dates(0, "Jan 2022 - Mar 2023")
    assert result.status == "ok"
    assert result.normalized_start == "2022-01"
    assert result.normalized_end == "2023-03"
    assert result.is_current is False


def test_month_year_range_en_dash_no_spaces():
    result = interpret_entry_dates(0, "Jan 2022–Mar 2023")
    assert result.status == "ok"
    assert result.normalized_start == "2022-01"
    assert result.normalized_end == "2023-03"


def test_numeric_month_year_range():
    result = interpret_entry_dates(0, "06/2020 - 08/2021")
    assert result.status == "ok"
    assert result.normalized_start == "2020-06"
    assert result.normalized_end == "2021-08"


def test_current_role_with_present():
    result = interpret_entry_dates(0, "Jan 2022 - Present")
    assert result.status == "ok"
    assert result.is_current is True
    assert result.normalized_start == "2022-01"
    assert result.normalized_end is None


def test_current_role_case_insensitive_and_synonyms():
    for word in ["present", "PRESENT", "Current", "ongoing", "Now"]:
        result = interpret_entry_dates(0, f"2021 - {word}")
        assert result.status == "ok"
        assert result.is_current is True


def test_tight_year_range_no_spaces():
    result = interpret_entry_dates(0, "2021-2023")
    assert result.status == "ok"
    assert result.normalized_start == "2021"
    assert result.normalized_end == "2023"


def test_year_only_range_with_spaces():
    result = interpret_entry_dates(0, "2021 - 2023")
    assert result.status == "ok"
    assert result.normalized_start == "2021"
    assert result.normalized_end == "2023"


def test_single_numeric_month_year_date_not_split_as_range():
    # "2022-05" must resolve as ONE date (May 2022), never be mistaken for a "2022"-"05" range.
    result = interpret_entry_dates(0, "2022-05")
    assert result.status == "incomplete"
    assert result.normalized_start == "2022-05"
    assert result.normalized_end is None


def test_missing_date_text_is_missing_not_current():
    result = interpret_entry_dates(0, None)
    assert result.status == "missing"
    assert result.is_current is False
    assert result.normalized_end is None


def test_blank_date_text_is_missing():
    result = interpret_entry_dates(0, "   ")
    assert result.status == "missing"


def test_bare_present_with_no_start_is_incomplete_not_current_guess():
    result = interpret_entry_dates(0, "Present")
    assert result.status == "incomplete"
    assert result.is_current is True
    assert result.normalized_start is None


def test_single_bare_year_with_no_range_is_incomplete():
    result = interpret_entry_dates(0, "2022")
    assert result.status == "incomplete"
    assert result.normalized_start == "2022"
    assert result.normalized_end is None


def test_ambiguous_full_numeric_date_in_range():
    result = interpret_entry_dates(0, "03/04/2022 - 05/06/2023")
    assert result.status == "ambiguous"
    assert result.normalized_start is None
    assert result.normalized_end is None


def test_ambiguous_full_numeric_date_standalone():
    result = interpret_entry_dates(0, "03/04/2022")
    assert result.status == "ambiguous"


def test_invalid_unparseable_text():
    result = interpret_entry_dates(0, "TBD - N/A")
    assert result.status == "invalid"


def test_invalid_range_starting_with_present():
    result = interpret_entry_dates(0, "Present - Jan 2022")
    assert result.status == "invalid"


def test_invalid_too_many_range_parts():
    result = interpret_entry_dates(0, "Jan 2022 - Feb 2023 - Mar 2024")
    assert result.status == "invalid"


def test_season_year_is_year_precision_only():
    result = interpret_entry_dates(0, "Summer 2022 - Fall 2023")
    assert result.status == "ok"
    assert result.normalized_start == "2022"
    assert result.normalized_end == "2023"


def test_never_raises_on_garbage_input():
    for garbage in ["", " ", "----", "to", "- - -", "Jan Jan Jan 9999999"]:
        result = interpret_entry_dates(0, garbage)
        assert isinstance(result, DateInterpretation)


# --- overlap detection -------------------------------------------------------------------


def _ok(entry_index, start, end=None, current=False):
    return DateInterpretation(
        entry_index=entry_index,
        raw_text="x",
        normalized_start=start,
        normalized_end=end,
        is_current=current,
        status="ok",
        notes="",
    )


def _not_ok(entry_index, status):
    return DateInterpretation(
        entry_index=entry_index, raw_text="x", normalized_start=None, normalized_end=None,
        is_current=False, status=status, notes="",
    )


def test_detect_overlaps_finds_genuine_overlap():
    a = _ok(0, "2022-01", "2022-12")
    b = _ok(1, "2022-06", "2023-06")
    findings = detect_overlaps([a, b])
    assert len(findings) == 1
    assert findings[0].first_entry_index == 0
    assert findings[0].second_entry_index == 1


def test_detect_overlaps_no_overlap_for_sequential_roles():
    a = _ok(0, "2021-01", "2021-12")
    b = _ok(1, "2022-01", "2022-12")
    assert detect_overlaps([a, b]) == []


def test_detect_overlaps_current_role_is_open_ended():
    a = _ok(0, "2023-01", current=True)
    b = _ok(1, "2024-01", "2024-06")
    findings = detect_overlaps([a, b])
    assert len(findings) == 1


def test_detect_overlaps_ignores_non_ok_entries():
    a = _ok(0, "2022-01", "2022-12")
    b = _not_ok(1, "ambiguous")
    assert detect_overlaps([a, b]) == []


def test_detect_overlaps_year_precision_treated_as_full_year_span():
    # "2022" (year-only) vs "2023-01": the year-only entry's widest honest span runs through
    # December 2022, so it does not overlap a role starting January 2023.
    a = _ok(0, "2022", "2022")
    b = _ok(1, "2023-01", "2023-06")
    assert detect_overlaps([a, b]) == []


# --- duration ------------------------------------------------------------------------------


def test_duration_months_for_closed_range():
    entry = _ok(0, "2022-01", "2022-06")
    assert duration_months(entry) == 6


def test_duration_months_none_for_missing_evidence():
    entry = _not_ok(0, "missing")
    assert duration_months(entry) is None


def test_duration_months_none_for_current_without_as_of():
    entry = _ok(0, "2022-01", current=True)
    assert duration_months(entry) is None


def test_duration_months_for_current_with_as_of():
    entry = _ok(0, "2022-01", current=True)
    assert duration_months(entry, as_of="2022-06") == 6
