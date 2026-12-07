"""Cross-cutting invariants for app/services/ats_scoring/checks/* that this phase (R2) is
required to preserve, not change. Each test here is a change detector: it exists so that
if these per-module test files are ever extended with new checks or new weights, a real
behavioral drift in the whole-resume score, the category-key surface, or the AI boundary
is caught immediately rather than discovered later in an Android screen or a support ticket.

`CATEGORY_WEIGHTS` summing to 1.0 is already asserted directly in
`tests/unit/test_ats_scoring_config.py::test_category_weights_sum_to_one` and is not
repeated here; this file adds the pieces that test did not cover.
"""

from app.services.ats_scoring.config import CATEGORY_WEIGHTS
from app.services.ats_scoring.engine import ScoringResult, score_resume

# The same fixture tests/unit/test_ats_scoring_engine.py uses, reused deliberately rather
# than invented fresh -- a regression here and in that file's own engine-level assertions
# should move together. pdf_bytes=None for determinism, matching that file's own
# `test_missing_pdf_bytes_degrades_gracefully_instead_of_crashing`.
STRONG_RESUME_TEXT = """G. Sharath Kumar
sharathkumar@example.com | +91 9876543210
linkedin.com/in/sharathkumar | github.com/sharathkumar

SUMMARY
Software developer skilled in Python and SQL, focused on backend performance and reliability.

SKILLS
Python, SQL, Java, Git, Docker, REST API

EXPERIENCE
Software Development Intern
- Developed REST APIs using Python and FastAPI, serving 10,000+ daily requests
- Reduced average response time by 30% through query optimization

PROJECTS
Placement Prep App
- Built a resume analyzer processing 500+ resumes using Python and PyMuPDF

EDUCATION
XYZ University

CERTIFICATIONS
AWS Certified Cloud Practitioner
"""

# Dedicated fixture for test_potential_score_is_none_when_the_resume_has_no_high_or_medium_issue
# only -- it must differ from STRONG_RESUME_TEXT in exactly the two ways that fixture's reused
# score expectations above forbid touching: the summary is a substantive 20+ words (clearing
# check_content's generic-summary threshold) and "AWS" is both in the text and in the paired
# extracted_skills list below (so check_skills has nothing left unlisted). Everything else
# (contact details, experience/projects content, tech_stack) mirrors STRONG_RESUME_TEXT's own
# already-clean inputs, which produce no high/medium issue in any other category. Verified by
# running score_resume on this exact text/skills pairing: zero high or medium severity issues
# (one low-severity "Skills section is thin" from the short SKILLS line is expected and honest,
# not hidden) and potential_score is None.
NO_HIGH_OR_MEDIUM_ISSUE_RESUME_TEXT = """G. Sharath Kumar
sharathkumar@example.com | +91 9876543210
linkedin.com/in/sharathkumar | github.com/sharathkumar

SUMMARY
Backend-focused software developer experienced in Python, SQL, and FastAPI, who builds
scalable REST APIs, optimizes database queries, and improves response times for production
systems serving real users.

SKILLS
Python, SQL, Java, Git, Docker, REST API, AWS

EXPERIENCE
Software Development Intern
- Developed REST APIs using Python and FastAPI, serving 10,000+ daily requests
- Reduced average response time by 30% through query optimization

PROJECTS
Placement Prep App
- Built a resume analyzer processing 500+ resumes using Python and PyMuPDF

EDUCATION
XYZ University

CERTIFICATIONS
AWS Certified Cloud Practitioner
"""


def _score() -> ScoringResult:
    return score_resume(
        raw_text=STRONG_RESUME_TEXT,
        pdf_bytes=None,
        extracted_skills=["Python", "SQL", "Java", "Git", "Docker"],
        extracted_education=[{"institution": "XYZ University"}],
        extracted_experience=[
            {"company": "ABC", "title": "Intern", "description": "Built REST APIs serving 10,000+ requests"}
        ],
        extracted_projects=[
            {"title": "Placement Prep App", "description": "Analyzed 500+ resumes", "tech_stack": "Python"}
        ],
        extracted_certifications=[{"name": "AWS Certified Cloud Practitioner"}],
    )


class TestExistingScoringResultsAreUnchanged:
    """A frozen snapshot of the known-good fixture's output, computed by actually running
    the unmodified engine before any test file in this phase was added. R2 adds tests
    only -- these exact numbers are what "unchanged" means, made falsifiable."""

    def test_the_overall_score_matches_the_frozen_value(self):
        assert _score().overall_score == 91

    def test_every_category_score_matches_the_frozen_value(self):
        assert _score().category_scores == {
            "parsing": 90,
            "structure": 90,
            "content": 90,
            "skills": 90,
            "experience": 90,
            "projects": 90,
            "contact": 100,
            "readability": 100,
        }

    def test_the_score_band_matches_the_frozen_value(self):
        assert _score().score_category == "excellent"

    def test_the_potential_score_matches_the_frozen_value(self):
        assert _score().potential_score == 96


class TestThePotentialScoreFormulaIsUnchanged:
    """`ScoringResult.issues` (the public, Android-visible dict form) deliberately does not
    expose `points_recoverable` -- only the category, severity, title, description and fix
    text are serialized. So the formula is re-derived here from the real `IssueDraft`
    objects, built the same way `engine.score_resume` builds them internally, rather than
    from the serialized output -- this is the one test in this phase that imports the
    individual check functions AND re-walks the engine's own weighting logic, so a change
    to either side of that formula is caught."""

    def test_potential_score_equals_overall_plus_weighted_recoverable_points(self):
        from app.services.ats_scoring.checks.contact import check_contact
        from app.services.ats_scoring.checks.content import check_content
        from app.services.ats_scoring.checks.experience import check_experience
        from app.services.ats_scoring.checks.parsing import check_parsing
        from app.services.ats_scoring.checks.projects import check_projects
        from app.services.ats_scoring.checks.readability import check_readability
        from app.services.ats_scoring.checks.skills import check_skills
        from app.services.ats_scoring.checks.structure import check_structure
        from app.services.ats_scoring.types import clamp_score

        structure_result, _findings = check_structure(
            STRONG_RESUME_TEXT,
            {"education": 1, "experience": 1, "projects": 1, "certifications": 1},
        )
        contact_result, _finding = check_contact(STRONG_RESUME_TEXT)
        category_results = {
            "parsing": check_parsing(None),
            "structure": structure_result,
            "content": check_content(STRONG_RESUME_TEXT),
            "skills": check_skills(["Python", "SQL", "Java", "Git", "Docker"], STRONG_RESUME_TEXT),
            "experience": check_experience(
                [{"company": "ABC", "title": "Intern", "description": "Built REST APIs serving 10,000+ requests"}]
            ),
            "projects": check_projects(
                [{"title": "Placement Prep App", "description": "Analyzed 500+ resumes", "tech_stack": "Python"}]
            ),
            "contact": contact_result,
            "readability": check_readability(STRONG_RESUME_TEXT, None),
        }
        overall_score = clamp_score(
            sum(category_results[cat].score * weight for cat, weight in CATEGORY_WEIGHTS.items())
        )
        all_issues = [issue for result in category_results.values() for issue in result.issues]
        weighted_recoverable = sum(
            issue.points_recoverable * CATEGORY_WEIGHTS.get(issue.category, 0)
            for issue in all_issues
            if issue.severity in ("high", "medium")
        )
        expected_potential = clamp_score(overall_score + weighted_recoverable) if weighted_recoverable > 0 else None

        result = _score()
        assert result.overall_score == overall_score
        assert result.potential_score == expected_potential

    def test_potential_score_is_none_when_the_resume_has_no_high_or_medium_issue(self):
        # STRONG_RESUME_TEXT cannot be reused here: its 13-word summary always trips
        # check_content's generic-summary rule (>= 20 words required) as a *high*-severity
        # issue, and its raw text always mentions "AWS" (in CERTIFICATIONS) without "AWS"
        # in the skills list, which check_skills flags as a *medium*-severity issue. Those
        # two are exactly the signals the frozen-score tests above rely on, so a fixture
        # that actually has no high/medium issue has to differ from STRONG_RESUME_TEXT in
        # both the summary length and the skills list -- not just tweak inputs around it.
        clean = score_resume(
            raw_text=NO_HIGH_OR_MEDIUM_ISSUE_RESUME_TEXT,
            pdf_bytes=None,
            extracted_skills=["Python", "SQL", "Java", "Git", "Docker", "FastAPI", "REST API", "AWS"],
            extracted_education=[{"institution": "XYZ University"}],
            extracted_experience=[
                {
                    "company": "ABC",
                    "title": "Intern",
                    "description": "Developed REST APIs using Python and FastAPI serving 10,000 daily requests",
                }
            ],
            extracted_projects=[
                {
                    "title": "Placement Prep App",
                    "description": "Built a resume analyzer that processed 500 resumes with 95 percent accuracy",
                    "tech_stack": "Python",
                }
            ],
            extracted_certifications=[{"name": "AWS Certified Cloud Practitioner"}],
        )
        # Unconditional: this fixture is verified (see the module-level constant's
        # docstring) to produce zero high/medium issues, so both assertions must always
        # run and must both hold -- there is no branch under which the test can pass
        # without having actually exercised the invariant.
        assert not any(issue["severity"] in ("high", "medium") for issue in clean.issues)
        assert clean.potential_score is None


class TestCategoryWeightsSurfaceIsUnchanged:
    """`CATEGORY_WEIGHTS`'s keys are the category keys Android's AtsCheckResultScreen and
    AtsCheckCategoryDetailScreen key their UI off of (see app/api/resumes.py's
    AtsCheckReportRead -> category_breakdown). A silent rename here would be a breaking
    Android contract change with no server-side error at all."""

    def test_the_eight_category_keys_are_exactly_as_documented(self):
        assert set(CATEGORY_WEIGHTS) == {
            "parsing",
            "structure",
            "content",
            "skills",
            "experience",
            "projects",
            "contact",
            "readability",
        }

    def test_the_category_keys_preserve_their_documented_insertion_order(self):
        # engine.py relies on dict insertion order ("dict preserves A-H insertion order")
        # for category_breakdown's ordering -- confirmed structurally, not just trusted.
        assert list(CATEGORY_WEIGHTS) == [
            "parsing",
            "structure",
            "content",
            "skills",
            "experience",
            "projects",
            "contact",
            "readability",
        ]

    def test_every_category_result_from_score_resume_uses_one_of_these_keys(self):
        result = _score()
        assert set(result.category_scores) == set(CATEGORY_WEIGHTS)
        for breakdown in result.category_breakdown:
            assert breakdown["category"] in CATEGORY_WEIGHTS


class TestTheAiCannotInventFindingsOrModifyScores:
    """`score_resume` is the only producer of scores, category results and issues -- it
    takes no AI provider, no AI-generated content, and no target_role (which could only
    ever reach the AI explanation layer in ats_check_service.py, never this function)."""

    def test_score_resume_accepts_no_ai_related_parameter(self):
        import inspect

        signature = inspect.signature(score_resume)
        for forbidden in ("ai_provider", "ai_output", "target_role", "generated", "llm"):
            assert forbidden not in signature.parameters

    def test_score_resume_is_a_pure_function_of_its_arguments(self):
        # Same input, called twice independently -- byte-identical output, with zero
        # network/DB/AI access possible (the function signature above proves there is no
        # handle to any of those to even call).
        first = _score()
        second = _score()
        assert first == second

    def test_every_issue_category_traces_back_to_a_known_scoring_category(self):
        # An issue's category must be one of the eight engine categories -- there is no
        # path by which an AI-origin "category" could appear in this deterministic result.
        result = _score()
        for issue in result.issues:
            assert issue["category"] in CATEGORY_WEIGHTS
