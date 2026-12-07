"""Direct tests for app/services/ats_scoring/checks/parsing.py::check_parsing.

Category A -- ATS Parsing & Formatting (20% weight). `check_parsing` takes an optional
`LayoutSignals` (app/services/ats_scoring/layout.py) and never touches raw text, a PDF, or
the database -- so every scenario here is a directly-constructed `LayoutSignals` instance,
not a real PDF. `tests/unit/test_ats_scoring_engine.py` already covers the real-PDF path
(multi-column detection, right-aligned-date false-positive guard) through `score_resume`;
this file is the one level down, against the check function itself, covering every
branch and penalty constant by name.
"""

from app.services.ats_scoring.checks.parsing import check_parsing
from app.services.ats_scoring.layout import LayoutSignals

CLEAN_LAYOUT = LayoutSignals(
    page_count=1,
    is_multi_column=False,
    has_tables=False,
    distinct_font_count=1,
    distinct_size_count=2,
    small_text_ratio=0.0,
    has_images=False,
    image_count=0,
)


def _layout(**overrides) -> LayoutSignals:
    import dataclasses

    return dataclasses.replace(CLEAN_LAYOUT, **overrides)


class TestWhenLayoutIsUnavailable:
    """storage.load() can fail; the check must degrade, not guess or crash."""

    def test_none_layout_is_a_neutral_unpenalized_score(self):
        result = check_parsing(None)
        assert result.score == 90
        assert result.category == "parsing"
        assert result.issues == []

    def test_none_layout_still_credits_text_extraction(self):
        result = check_parsing(None)
        assert "extracted cleanly" in result.strengths[0]


class TestACleanSingleColumnLayout:
    """The baseline: nothing here should ever produce a deduction or an issue."""

    def test_no_issues_for_a_clean_layout(self):
        result = check_parsing(CLEAN_LAYOUT)
        assert result.issues == []

    def test_clean_layout_scores_100(self):
        result = check_parsing(CLEAN_LAYOUT)
        assert result.score == 100

    def test_clean_layout_earns_every_expected_strength(self):
        result = check_parsing(CLEAN_LAYOUT)
        assert "single-column" in " ".join(result.strengths).lower()
        assert "standard fonts" in " ".join(result.strengths).lower()
        assert "no embedded images" in " ".join(result.strengths).lower()

    def test_clean_layout_summary_is_the_top_band_copy(self):
        result = check_parsing(CLEAN_LAYOUT)
        assert result.summary == "Your resume's layout is clean and highly compatible with ATS parsers."


class TestMultiColumnDetection:
    def test_multi_column_deducts_twenty_points(self):
        result = check_parsing(_layout(is_multi_column=True))
        assert result.score == 80

    def test_multi_column_raises_a_high_severity_issue(self):
        result = check_parsing(_layout(is_multi_column=True))
        issue = next(i for i in result.issues if i.category == "parsing")
        assert issue.severity == "high"
        assert issue.title == "Multi-column layout detected"
        assert issue.points_recoverable == 20

    def test_multi_column_issue_names_a_concrete_fix(self):
        result = check_parsing(_layout(is_multi_column=True))
        issue = result.issues[0]
        assert "single-column" in issue.how_to_fix.lower()

    def test_multi_column_does_not_also_claim_the_single_column_strength(self):
        result = check_parsing(_layout(is_multi_column=True))
        assert "single-column" not in " ".join(result.strengths).lower()


class TestTableDetection:
    def test_tables_deduct_fifteen_points(self):
        result = check_parsing(_layout(has_tables=True))
        assert result.score == 85

    def test_tables_raise_a_high_severity_issue(self):
        result = check_parsing(_layout(has_tables=True))
        issue = result.issues[0]
        assert issue.severity == "high"
        assert issue.title == "Table detected"
        assert issue.points_recoverable == 15


class TestFontCountThreshold:
    """_MAX_FONT_COUNT is 3: at the boundary itself nothing fires."""

    def test_exactly_three_fonts_is_not_penalized(self):
        result = check_parsing(_layout(distinct_font_count=3))
        assert result.score == 100
        assert result.issues == []
        assert "standard fonts" in " ".join(result.strengths).lower()

    def test_four_fonts_crosses_the_threshold(self):
        result = check_parsing(_layout(distinct_font_count=4))
        assert result.score == 90
        issue = result.issues[0]
        assert issue.severity == "medium"
        assert issue.title == "Inconsistent fonts"
        assert issue.points_recoverable == 10
        assert "4 different fonts" in issue.description


class TestSmallTextRatioThreshold:
    """_MAX_SMALL_TEXT_RATIO is 0.15: the boundary value itself does not fire."""

    def test_exactly_at_the_threshold_is_not_penalized(self):
        result = check_parsing(_layout(small_text_ratio=0.15))
        assert result.score == 100
        assert result.issues == []

    def test_just_over_the_threshold_fires(self):
        result = check_parsing(_layout(small_text_ratio=0.16))
        assert result.score == 90
        issue = result.issues[0]
        assert issue.severity == "medium"
        assert issue.title == "Very small text detected"
        assert issue.points_recoverable == 10


class TestImageDetection:
    def test_images_deduct_five_points(self):
        result = check_parsing(_layout(has_images=True))
        assert result.score == 95

    def test_images_raise_a_low_severity_issue(self):
        result = check_parsing(_layout(has_images=True))
        issue = result.issues[0]
        assert issue.severity == "low"
        assert issue.title == "Icons or images detected"
        assert issue.points_recoverable == 5

    def test_no_images_still_earns_the_strength(self):
        result = check_parsing(_layout(has_images=False))
        assert "no embedded images" in " ".join(result.strengths).lower()


class TestPageCountIsAnObservationNotAPenalty:
    """page_count > 2 is only ever an `improvements` note -- it never deducts and never
    raises an IssueDraft, unlike every other signal in this module."""

    def test_many_pages_does_not_lower_the_score(self):
        result = check_parsing(_layout(page_count=5))
        assert result.score == 100

    def test_many_pages_does_not_raise_an_issue(self):
        result = check_parsing(_layout(page_count=5))
        assert result.issues == []

    def test_many_pages_is_still_mentioned_as_an_improvement_note(self):
        result = check_parsing(_layout(page_count=5))
        assert any("5 pages" in note for note in result.improvements)

    def test_two_pages_is_not_mentioned_at_all(self):
        result = check_parsing(_layout(page_count=2))
        assert not any("pages" in note for note in result.improvements)


class TestMultiplePenaltiesCombine:
    def test_every_penalty_stacks_additively(self):
        result = check_parsing(
            _layout(
                is_multi_column=True,  # -20
                has_tables=True,  # -15
                distinct_font_count=5,  # -10
                small_text_ratio=0.5,  # -10
                has_images=True,  # -5
            )
        )
        assert result.score == 40
        assert len(result.issues) == 5

    def test_the_score_never_goes_below_zero(self):
        # Not reachable with real penalties today (they sum to 60), but clamp_score is the
        # safety net this module relies on -- confirmed directly rather than assumed.
        from app.services.ats_scoring.types import clamp_score

        assert clamp_score(-1) == 0


class TestSummaryBandBoundaries:
    def test_ninety_is_the_top_band_boundary(self):
        # distinct_font_count=4 alone costs exactly 10, landing precisely on 90.
        result = check_parsing(_layout(distinct_font_count=4))
        assert result.score == 90
        assert result.summary == "Your resume's layout is clean and highly compatible with ATS parsers."

    def test_just_below_ninety_drops_to_the_middle_band(self):
        result = check_parsing(_layout(has_images=True, distinct_font_count=4))
        assert result.score == 85
        assert "mostly ATS-friendly" in result.summary

    def test_below_seventy_is_the_bottom_band(self):
        result = check_parsing(_layout(is_multi_column=True, has_tables=True))
        assert result.score == 65
        assert "several issues" in result.summary
