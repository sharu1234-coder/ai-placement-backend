"""Direct tests for app/services/ats_scoring/checks/projects.py::check_projects.

Category F -- Projects & Achievements (10% weight). Mirrors experience.py's content
checks on empty/short/unquantified descriptions, plus a tech-stack-population check
experience.py has no equivalent of. Two deliberate differences from experience.py worth
testing explicitly rather than assuming symmetry: a high weak-opener ratio here produces
NEITHER a score deduction NOR an issue (experience.py deducts silently but issues
nothing; this module does neither), and the tech-stack penalty is a flat -10 regardless
of how many projects are missing it, not scaled per entry like the description penalty.
"""

from app.services.ats_scoring.checks.projects import check_projects


class TestNoProjectsIsSupportiveNotPunitive:
    def test_an_empty_list_scores_sixty_five(self):
        result = check_projects([])
        assert result.score == 65

    def test_an_empty_list_raises_no_issues(self):
        result = check_projects([])
        assert result.issues == []

    def test_the_summary_encourages_adding_projects(self):
        result = check_projects([])
        assert "project" in result.summary.lower()


class TestMissingDescriptions:
    def test_one_empty_description_deducts_ten_points(self):
        result = check_projects([{"description": "", "tech_stack": "Python"}])
        issue = next(i for i in result.issues if i.title == "Missing project descriptions")
        assert issue.severity == "high"
        assert issue.points_recoverable == 10

    def test_a_none_description_is_treated_the_same_as_empty(self):
        result = check_projects([{"description": None, "tech_stack": "Python"}])
        assert any(i.title == "Missing project descriptions" for i in result.issues)

    def test_two_empty_descriptions_deduct_twenty_points(self):
        result = check_projects(
            [{"description": "", "tech_stack": ""}, {"description": None, "tech_stack": ""}]
        )
        issue = next(i for i in result.issues if i.title == "Missing project descriptions")
        assert issue.points_recoverable == 20

    def test_the_penalty_is_capped_at_twenty_even_with_three_or_more_empty(self):
        result = check_projects([{"description": "", "tech_stack": ""}] * 3)
        issue = next(i for i in result.issues if i.title == "Missing project descriptions")
        assert issue.points_recoverable == 20


class TestShortDescriptions:
    """_MIN_DESCRIPTION_WORDS is 8, same constant value as experience.py but its own
    independent copy -- a change to one module must not silently affect the other."""

    def test_a_description_under_eight_words_is_flagged(self):
        result = check_projects([{"description": "Built it.", "tech_stack": "Python"}])
        issue = next(i for i in result.issues if i.title == "Very short project descriptions")
        assert issue.severity == "medium"
        assert issue.points_recoverable == 10

    def test_exactly_eight_words_is_not_flagged(self):
        eight_words = "Built a resume parser for the whole class"
        assert len(eight_words.split()) == 8
        result = check_projects([{"description": eight_words, "tech_stack": "Python"}])
        assert not any(i.title == "Very short project descriptions" for i in result.issues)


class TestLowQuantification:
    """The threshold here is 0.25, intentionally looser than experience.py's 0.34 --
    student projects are judged a little more gently."""

    def test_an_unquantified_description_is_flagged(self):
        result = check_projects(
            [{
                "description": "Built a tool that helps students prepare their resumes more effectively overall",
                "tech_stack": "Python",
            }]
        )
        issue = next(i for i in result.issues if i.title == "Add measurable detail to your projects")
        assert issue.severity == "medium"
        assert issue.points_recoverable == 15

    def test_a_quantified_description_earns_the_concrete_detail_strength(self):
        result = check_projects(
            [{
                "description": "Built a parser that processed 500 resumes with 95 percent accuracy overall",
                "tech_stack": "Python",
            }]
        )
        assert "Project descriptions include concrete detail" in result.strengths
        assert not any(i.title == "Add measurable detail to your projects" for i in result.issues)


class TestWeakOpenersAreNeitherPenalizedNorFlagged:
    """The genuine asymmetry this module has, distinct from both content.py (penalizes AND
    issues) and experience.py (penalizes, no issue): projects.py does neither. A high weak
    ratio only withholds the one positive strength line."""

    _WEAK_BUT_OTHERWISE_STRONG = {
        "description": "Responsible for building a system that processed 100 requests per minute reliably",
        "tech_stack": "Python",
    }

    def test_a_fully_weak_opened_description_is_not_penalized_in_score(self):
        result = check_projects([self._WEAK_BUT_OTHERWISE_STRONG])
        assert result.score == 100

    def test_a_fully_weak_opened_description_raises_no_weak_opener_issue(self):
        result = check_projects([self._WEAK_BUT_OTHERWISE_STRONG])
        assert not any("weak" in i.title.lower() or "action verb" in i.title.lower() for i in result.issues)

    def test_a_fully_weak_opened_description_withholds_only_the_action_verb_strength(self):
        result = check_projects([self._WEAK_BUT_OTHERWISE_STRONG])
        assert "Uses action verbs to describe your projects" not in result.strengths
        # The other two strengths (quantified, tech stack) are earned independently.
        assert "Project descriptions include concrete detail" in result.strengths
        assert "Every project lists the technologies used" in result.strengths

    def test_a_low_weak_ratio_earns_the_action_verb_strength(self):
        result = check_projects(
            [{
                "description": "Built a parser that processed 500 resumes with 95 percent accuracy overall",
                "tech_stack": "Python",
            }]
        )
        assert "Uses action verbs to describe your projects" in result.strengths


class TestTechStackIsAFlatPenaltyNotScaled:
    """Confirmed against experience.py's description penalty, which DOES scale with count
    (min(20, empty_count*10)) -- tech-stack does not: missing it on one project costs
    exactly the same ten points as missing it on every project."""

    GOOD = {"description": "Built a chatbot that answered 200 student questions per day accurately", "tech_stack": "Python"}
    NO_TECH = {"description": "Built a resume parser that processed 500 files reliably and accurately", "tech_stack": ""}

    def test_one_project_missing_tech_stack_of_two_costs_ten_points(self):
        result = check_projects([self.NO_TECH, self.GOOD])
        issue = next(i for i in result.issues if i.title == "Missing tech stack")
        assert issue.points_recoverable == 10
        assert "1" in issue.description

    def test_every_project_missing_tech_stack_still_costs_only_ten_points(self):
        result = check_projects([self.NO_TECH, {**self.NO_TECH}])
        issue = next(i for i in result.issues if i.title == "Missing tech stack")
        assert issue.points_recoverable == 10
        assert "2" in issue.description

    def test_a_none_tech_stack_is_treated_the_same_as_empty_string(self):
        result = check_projects([{"description": self.GOOD["description"], "tech_stack": None}])
        assert any(i.title == "Missing tech stack" for i in result.issues)

    def test_every_project_naming_a_tech_stack_earns_the_strength_with_no_penalty(self):
        result = check_projects([self.GOOD, self.GOOD])
        assert "Every project lists the technologies used" in result.strengths
        assert not any(i.title == "Missing tech stack" for i in result.issues)


class TestACleanEntryHasNoIssuesAndEveryStrength:
    def test_a_well_written_tech_stacked_entry_scores_100(self):
        result = check_projects(
            [{
                "description": "Built a parser that processed 500 resumes with 95 percent accuracy overall",
                "tech_stack": "Python, PyMuPDF",
            }]
        )
        assert result.score == 100
        assert result.issues == []

    def test_it_earns_all_three_available_strengths(self):
        result = check_projects(
            [{
                "description": "Built a parser that processed 500 resumes with 95 percent accuracy overall",
                "tech_stack": "Python, PyMuPDF",
            }]
        )
        assert set(result.strengths) == {
            "Project descriptions include concrete detail",
            "Uses action verbs to describe your projects",
            "Every project lists the technologies used",
        }
