"""Direct tests for app/services/ats_scoring/checks/readability.py::check_readability.

Category H -- Readability & Consistency (5% weight), the other module flagged in the
earlier audit as having no direct coverage at all. `check_readability(raw_text, layout)`
combines a raw-text heading-style scan with an optional `LayoutSignals` re-check of a
different signal (font-size variance) than parsing.py uses -- fixtures here are real
heading text (for `heading_lines`, from section_split.py) plus directly-constructed
`LayoutSignals` where the font-size branch is under test.
"""

import dataclasses

from app.services.ats_scoring.checks.readability import check_readability
from app.services.ats_scoring.layout import LayoutSignals

CONSISTENT_LAYOUT = LayoutSignals(
    page_count=1,
    is_multi_column=False,
    has_tables=False,
    distinct_font_count=1,
    distinct_size_count=2,
    small_text_ratio=0.0,
    has_images=False,
    image_count=0,
)


class TestACleanResumeHasNoIssues:
    THREE_UPPER_HEADINGS = """SUMMARY
Some text here that is reasonably long for a summary section overall.

SKILLS
Python, SQL

EXPERIENCE
Built things.
"""

    def test_three_consistently_styled_headings_score_100(self):
        result = check_readability(self.THREE_UPPER_HEADINGS, CONSISTENT_LAYOUT)
        assert result.score == 100
        assert result.issues == []

    def test_consistent_layout_earns_both_strengths(self):
        result = check_readability(self.THREE_UPPER_HEADINGS, CONSISTENT_LAYOUT)
        assert set(result.strengths) == {
            "Section headings are consistently styled",
            "Text sizing is consistent",
        }


class TestHeadingStyleConsistency:
    """The penalty needs BOTH >=3 real headings AND more than one non-"other" style among
    them -- either condition failing alone must not fire it."""

    def test_three_headings_mixing_upper_and_title_case_is_penalized(self):
        text = """Summary
Some text here.

SKILLS
Python, SQL

Experience
Built things.
"""
        result = check_readability(text, CONSISTENT_LAYOUT)
        issue = next(i for i in result.issues if i.title == "Inconsistent heading style")
        assert issue.severity == "low"
        assert issue.points_recoverable == 10

    def test_three_headings_all_upper_is_not_penalized(self):
        text = """SUMMARY
Some text here.

SKILLS
Python, SQL

EXPERIENCE
Built things.
"""
        result = check_readability(text, CONSISTENT_LAYOUT)
        assert not any(i.title == "Inconsistent heading style" for i in result.issues)

    def test_only_two_headings_is_below_the_gate_even_if_styles_differ(self):
        # len(headings) >= 3 is required; 2 mixed-style headings must not fire the
        # penalty, regardless of how inconsistent they look.
        text = """Summary
Some text here.

SKILLS
Python, SQL
"""
        result = check_readability(text, CONSISTENT_LAYOUT)
        assert not any(i.title == "Inconsistent heading style" for i in result.issues)

    def test_two_headings_still_earns_the_consistency_strength(self):
        # The `elif headings:` branch only requires a non-empty list, independent of the
        # count-3 gate on the penalty above it -- a real asymmetry worth pinning.
        text = """Summary
Some text here.

SKILLS
Python, SQL
"""
        result = check_readability(text, CONSISTENT_LAYOUT)
        assert "Section headings are consistently styled" in result.strengths

    def test_lowercase_other_style_headings_do_not_count_as_a_second_real_style(self):
        # "other" (neither isupper() nor istitle()) is excluded from the style set before
        # the >1 check, so two "other" headings plus one "upper" heading is still only one
        # REAL style and must not be penalized, despite three headings being present.
        text = """skills
Python, SQL, Java

education
XYZ University

PROJECTS
Built a thing
"""
        result = check_readability(text, CONSISTENT_LAYOUT)
        assert not any(i.title == "Inconsistent heading style" for i in result.issues)

    def test_no_headings_at_all_raises_neither_the_issue_nor_the_strength(self):
        result = check_readability("Just some plain prose with no recognizable heading line.", CONSISTENT_LAYOUT)
        assert not any(i.title == "Inconsistent heading style" for i in result.issues)
        assert "Section headings are consistently styled" not in result.strengths


class TestExcessiveBlankLines:
    """`_EXCESS_BLANK_LINES_RE` requires four or more consecutive newline characters --
    i.e. at least three fully blank lines in a row."""

    def test_four_consecutive_newlines_triggers_the_penalty(self):
        text = "Line one.\n\n\n\n\nLine two."  # 5 \n in a row
        result = check_readability(text, None)
        issue = next(i for i in result.issues if i.title == "Uneven spacing")
        assert issue.severity == "low"
        assert issue.points_recoverable == 5

    def test_ordinary_paragraph_spacing_does_not_trigger_it(self):
        text = "Line one.\n\nLine two.\n\nLine three."
        result = check_readability(text, None)
        assert not any(i.title == "Uneven spacing" for i in result.issues)

    def test_three_consecutive_newlines_is_not_enough(self):
        # Exactly 3 \n (two blank lines) is below the 4-newline threshold.
        text = "Line one.\n\n\nLine two."
        result = check_readability(text, None)
        assert not any(i.title == "Uneven spacing" for i in result.issues)


class TestFontSizeVariance:
    """_MAX_BODY_FONT_SIZES is 3 -- the boundary value itself is not penalized, and the
    whole branch is skipped (no strength, no penalty) when layout is unavailable."""

    def test_exactly_three_distinct_sizes_is_not_penalized(self):
        layout = dataclasses.replace(CONSISTENT_LAYOUT, distinct_size_count=3)
        result = check_readability("irrelevant text", layout)
        assert result.score == 100
        assert "Text sizing is consistent" in result.strengths

    def test_four_distinct_sizes_crosses_the_threshold(self):
        layout = dataclasses.replace(CONSISTENT_LAYOUT, distinct_size_count=4)
        result = check_readability("irrelevant text", layout)
        issue = next(i for i in result.issues if i.title == "Inconsistent text sizing")
        assert issue.severity == "low"
        assert issue.points_recoverable == 10
        assert "4 different text sizes" in issue.description

    def test_four_distinct_sizes_does_not_also_claim_the_consistency_strength(self):
        layout = dataclasses.replace(CONSISTENT_LAYOUT, distinct_size_count=4)
        result = check_readability("irrelevant text", layout)
        assert "Text sizing is consistent" not in result.strengths

    def test_missing_layout_skips_the_check_entirely_rather_than_guessing(self):
        result = check_readability("irrelevant text", None)
        assert not any(i.title == "Inconsistent text sizing" for i in result.issues)
        assert "Text sizing is consistent" not in result.strengths


class TestPenaltiesCombine:
    def test_heading_inconsistency_and_blank_lines_and_size_variance_stack(self):
        text = "Summary\nText.\n\nSKILLS\nPython\n\n\n\n\nExperience\nThing."
        layout = dataclasses.replace(CONSISTENT_LAYOUT, distinct_size_count=5)
        result = check_readability(text, layout)
        assert result.score == 100 - 10 - 5 - 10
        assert len(result.issues) == 3


class TestEmptyAndMalformedInput:
    def test_empty_string_with_no_layout_scores_100(self):
        result = check_readability("", None)
        assert result.score == 100
        assert result.issues == []

    def test_whitespace_only_input_does_not_crash(self):
        result = check_readability("   \n\n\n\n\n   \n", CONSISTENT_LAYOUT)
        assert 0 <= result.score <= 100
