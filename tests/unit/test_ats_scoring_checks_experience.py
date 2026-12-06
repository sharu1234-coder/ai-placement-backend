"""Direct tests for app/services/ats_scoring/checks/experience.py::check_experience.

Category E -- Experience Quality (15% weight). Takes the already-extracted
`extracted_experience` list (each a dict with a "description" key) -- no raw text, no AI
call. `tests/unit/test_ats_scoring_engine.py::test_zero_experience_does_not_produce_harsh_penalty`
already covers the empty-list case end to end through `score_resume`; this file adds the
direct call and every other branch.
"""

from app.services.ats_scoring.checks.experience import check_experience


class TestNoExperienceIsSupportiveNotPunitive:
    def test_an_empty_list_scores_seventy_five(self):
        result = check_experience([])
        assert result.score == 75

    def test_an_empty_list_raises_no_issues(self):
        result = check_experience([])
        assert result.issues == []

    def test_the_summary_mentions_projects_as_an_alternative(self):
        result = check_experience([])
        assert "project" in result.summary.lower()


class TestMissingDescriptions:
    def test_one_empty_description_deducts_ten_points(self):
        result = check_experience([{"description": ""}])
        issue = next(i for i in result.issues if i.title == "Missing experience descriptions")
        assert issue.severity == "high"
        assert issue.points_recoverable == 10
        assert result.score == 90

    def test_a_none_description_is_treated_the_same_as_empty(self):
        result = check_experience([{"description": None}])
        assert result.score == 90

    def test_two_empty_descriptions_deduct_twenty_points(self):
        result = check_experience([{"description": ""}, {"description": ""}])
        issue = next(i for i in result.issues if i.title == "Missing experience descriptions")
        assert issue.points_recoverable == 20
        assert result.score == 80

    def test_the_penalty_is_capped_at_twenty_even_with_three_or_more_empty(self):
        result = check_experience([{"description": ""}, {"description": ""}, {"description": ""}])
        issue = next(i for i in result.issues if i.title == "Missing experience descriptions")
        assert issue.points_recoverable == 20
        assert result.score == 80

    def test_the_description_names_the_exact_count(self):
        result = check_experience([{"description": ""}, {"description": ""}])
        issue = next(i for i in result.issues if i.title == "Missing experience descriptions")
        assert "2" in issue.description

    def test_singular_wording_for_exactly_one(self):
        result = check_experience([{"description": ""}])
        assert any("1 experience entry" in note for note in result.improvements)

    def test_plural_wording_for_more_than_one(self):
        result = check_experience([{"description": ""}, {"description": ""}])
        assert any("2 experience entries" in note for note in result.improvements)

    def test_no_empty_descriptions_earns_the_completeness_strength(self):
        result = check_experience([{"description": "Did real, substantive, well-described work here"}])
        assert "Every experience entry has a description" in result.strengths

    def test_any_empty_description_suppresses_the_completeness_strength(self):
        result = check_experience([{"description": "Did real work"}, {"description": ""}])
        assert "Every experience entry has a description" not in result.strengths


class TestShortDescriptions:
    """_MIN_DESCRIPTION_WORDS is 8 -- the boundary itself does not fire."""

    def test_a_description_under_eight_words_is_flagged(self):
        result = check_experience([{"description": "Built stuff."}])
        issue = next(i for i in result.issues if i.title == "Very short experience descriptions")
        assert issue.severity == "medium"
        assert issue.points_recoverable == 10

    def test_exactly_eight_words_is_not_flagged(self):
        result = check_experience([{"description": "Built a backend service for the whole team"}])
        assert len("Built a backend service for the whole team".split()) == 8
        assert not any(i.title == "Very short experience descriptions" for i in result.issues)

    def test_a_short_description_can_still_also_fail_quantification(self):
        result = check_experience([{"description": "Built stuff."}])
        assert result.score == 100 - 10 - 15  # short AND unquantified
        titles = {i.title for i in result.issues}
        assert "Very short experience descriptions" in titles
        assert "Add measurable achievements to your experience" in titles

    def test_short_check_is_skipped_when_every_entry_is_empty(self):
        # non_empty is empty, so the short/quantification/weak-opener block never runs at
        # all -- only the missing-description issue should appear.
        result = check_experience([{"description": ""}])
        assert not any("short" in i.title.lower() for i in result.issues)


class TestQuantificationThreshold:
    """The ratio threshold is 0.34, computed over non-empty descriptions only."""

    def test_one_third_quantified_is_below_the_threshold_and_penalized(self):
        entries = [
            {"description": "Reduced latency by 20 percent through careful optimization work completed"},
            {"description": "Collaborated with designers to improve the overall user experience greatly"},
            {"description": "Mentored two junior engineers on backend architecture and testing practices"},
        ]
        result = check_experience(entries)
        issue = next(i for i in result.issues if i.title == "Add measurable achievements to your experience")
        assert issue.severity == "high"
        assert issue.points_recoverable == 15

    def test_two_thirds_quantified_clears_the_threshold(self):
        entries = [
            {"description": "Reduced latency by 20 percent through careful optimization work completed"},
            {"description": "Increased test coverage by 40 percent across the backend codebase overall"},
            {"description": "Mentored two junior engineers on backend architecture and testing practices"},
        ]
        result = check_experience(entries)
        assert not any(i.title == "Add measurable achievements to your experience" for i in result.issues)
        assert "Includes measurable impact in your experience" in result.strengths

    def test_a_rupee_sign_counts_as_quantified(self):
        result = check_experience([{"description": "Managed a budget of ₹2 lakh for the whole department"}])
        assert not any("measurable achievements" in i.title.lower() for i in result.issues)


class TestWeakOpenersDeductSilently:
    """The one real asymmetry in this module: a high weak-opener ratio lowers the score and
    adds an `improvements` note, but -- unlike content.py's equivalent check -- raises NO
    IssueDraft at all. A test that only looked at `result.issues` would miss this entirely."""

    def test_a_majority_weak_opener_ratio_deducts_ten_points(self):
        result = check_experience(
            [{"description": "Responsible for managing the backend systems and increasing throughput by 20 percent"}]
        )
        assert result.score == 90

    def test_the_weak_opener_deduction_produces_no_issue_object(self):
        result = check_experience(
            [{"description": "Responsible for managing the backend systems and increasing throughput by 20 percent"}]
        )
        assert result.issues == []

    def test_the_weak_opener_deduction_still_leaves_an_improvement_note(self):
        result = check_experience(
            [{"description": "Responsible for managing the backend systems and increasing throughput by 20 percent"}]
        )
        assert any("weak phrases" in note for note in result.improvements)

    def test_a_low_weak_opener_ratio_earns_the_action_verb_strength(self):
        result = check_experience(
            [{"description": "Reduced latency by 20 percent through careful query optimization work completed"}]
        )
        assert "Uses action verbs to describe your work" in result.strengths


class TestACleanEntryHasNoIssuesAndEveryStrength:
    def test_a_well_written_single_entry_scores_100(self):
        result = check_experience(
            [{"description": "Reduced latency by 30 percent through careful query optimization work overall"}]
        )
        assert result.score == 100
        assert result.issues == []

    def test_it_earns_all_three_available_strengths(self):
        result = check_experience(
            [{"description": "Reduced latency by 30 percent through careful query optimization work overall"}]
        )
        assert set(result.strengths) == {
            "Includes measurable impact in your experience",
            "Uses action verbs to describe your work",
            "Every experience entry has a description",
        }


class TestNoDateCheckingIsAttempted:
    """The module's own comment is explicit that date-order checking is deliberately out of
    scope because ResumeExperience carries no date fields -- confirmed structurally rather
    than merely trusted, so a future change that silently added date logic would be caught."""

    def test_entries_with_wildly_out_of_order_or_future_dates_are_scored_identically(self):
        no_dates = check_experience([{"description": "Reduced latency by 30 percent through solid optimization work"}])
        with_dates = check_experience(
            [{"description": "Reduced latency by 30 percent through solid optimization work", "start_date": "2099-01-01"}]
        )
        assert no_dates.score == with_dates.score
