"""Direct tests for app/services/ats_scoring/checks/content.py::check_content.

Category C -- Content Quality (15% weight). This module was flagged in the earlier audit as
having NO direct test coverage at all -- only `tests/unit/test_ats_scoring_engine.py`'s
whole-resume fixtures touched it indirectly. These tests isolate each of its five
independent signals: weak bullet openers, low quantification, long bullets, filler
buzzwords, and a generic summary -- plus the bullet-extraction fallback and the
`_MIN_BULLETS_FOR_RATIO_CHECKS` gate that the three bullet-ratio checks share.
"""

from app.services.ats_scoring.checks.content import _extract_bullets, check_content

CLEAN_BULLETS = """EXPERIENCE
- Built a REST API serving 10,000+ requests per day using Python and FastAPI
- Reduced query latency by 40% through index optimization on PostgreSQL
- Automated deployment pipeline, cutting release time from 2 hours to 15 minutes

PROJECTS
- Designed a resume parser that processed 500+ PDF files with 95% accuracy
"""


class TestACleanBulletedResumeHasNoIssues:
    def test_no_issues_for_quantified_strong_bullets(self):
        result = check_content(CLEAN_BULLETS)
        assert result.issues == []

    def test_clean_bullets_score_100(self):
        result = check_content(CLEAN_BULLETS)
        assert result.score == 100

    def test_clean_bullets_earn_both_strengths(self):
        result = check_content(CLEAN_BULLETS)
        assert "Uses action verbs" in result.strengths
        assert "Several bullets include measurable results" in result.strengths


class TestWeakBulletOpeners:
    WEAK = """EXPERIENCE
- Responsible for managing the backend systems and database infrastructure daily
- Worked on improving performance of the main application across several services
- Helped with testing and quality assurance for the release pipeline overall
"""

    def test_a_majority_of_weak_openers_deducts_fifteen_points(self):
        result = check_content(self.WEAK)
        issue = next(i for i in result.issues if i.title == "Weak bullet openers")
        assert issue.severity == "medium"
        assert issue.points_recoverable == 15
        assert issue.category == "content"

    def test_weak_openers_also_trip_the_low_quantification_check(self):
        # None of these three sentences contain a number, so both fire together -- a real
        # interaction the two checks have, not an isolated unit.
        result = check_content(self.WEAK)
        assert result.score == 100 - 15 - 20

    def test_weak_opener_match_is_a_prefix_not_a_substring(self):
        # str.startswith on a tuple is an exact-prefix match. A sentence that merely
        # MENTIONS a weak phrase mid-sentence must not be flagged -- confirmed against the
        # real regex/str behaviour, not assumed.
        mid_sentence = """EXPERIENCE
- I am not responsible for the whole system but contributed significantly to it
- Reduced latency by 30 percent through careful profiling and targeted optimization work
- Automated testing which cut manual QA time by roughly half across the team
"""
        result = check_content(mid_sentence)
        assert not any(i.title == "Weak bullet openers" for i in result.issues)

    def test_a_minority_of_weak_openers_earns_the_action_verb_strength(self):
        # 1 weak opener out of 4 bullets = 0.25, at/under the 0.3 threshold.
        mostly_strong = """EXPERIENCE
- Built a caching layer that reduced load on the primary database significantly
- Automated the release pipeline, cutting deployment time by half across teams
- Reduced latency by 20 percent through careful query optimization overall
- Responsible for on-call rotation scheduling across the engineering organization
"""
        result = check_content(mostly_strong)
        assert "Uses action verbs" in result.strengths


class TestLowQuantification:
    UNQUANTIFIED = """EXPERIENCE
- Built a backend service that helps customers track their orders reliably
- Improved the user interface to make it easier for people to navigate
- Collaborated with designers to create a better overall product experience
"""

    def test_bullets_with_no_numbers_deduct_twenty_points(self):
        result = check_content(self.UNQUANTIFIED)
        issue = next(i for i in result.issues if i.title == "Add measurable achievements")
        assert issue.severity == "high"
        assert issue.points_recoverable == 20
        assert result.score == 80

    def test_the_fix_names_concrete_examples(self):
        result = check_content(self.UNQUANTIFIED)
        issue = next(i for i in result.issues if i.title == "Add measurable achievements")
        assert "percentage" in issue.how_to_fix.lower() or "number" in issue.how_to_fix.lower()

    def test_a_rupee_or_dollar_sign_counts_as_quantified(self):
        # _QUANTIFIED_RE matches digits, %, $ and ₹ -- not only digits.
        currency_only = """EXPERIENCE
- Managed a budget of $50k for the quarterly marketing campaign across three channels
- Negotiated vendor contracts saving ₹2 lakh annually for the department overall
- Oversaw spend tracking across every active project without a single overrun this year
"""
        result = check_content(currency_only)
        assert not any(i.title == "Add measurable achievements" for i in result.issues)


class TestLongBullets:
    _LONG_SENTENCE = (
        "Built and maintained a comprehensive backend service architecture that handled "
        "authentication, authorization, billing, notifications, and reporting for over "
        "fifty thousand active users across three regions with strict uptime requirements"
    )

    def test_two_or_more_long_bullets_deduct_five_points(self):
        assert len(self._LONG_SENTENCE) > 220
        text = f"""EXPERIENCE
- {self._LONG_SENTENCE} and processed 1000 requests daily
- {self._LONG_SENTENCE} while improving reliability by 20 percent
- Reduced latency by 10 percent
"""
        result = check_content(text)
        issue = next(i for i in result.issues if i.title == "Some bullets are too long")
        assert issue.severity == "low"
        assert issue.points_recoverable == 5
        assert "2" in issue.description

    def test_a_single_long_bullet_is_not_enough_to_trigger_it(self):
        text = f"""EXPERIENCE
- {self._LONG_SENTENCE} and processed 1000 requests daily
- Reduced latency by 10 percent through careful query optimization work
- Automated testing which cut manual QA time by roughly half this year
"""
        result = check_content(text)
        assert not any(i.title == "Some bullets are too long" for i in result.issues)


class TestFillerBuzzwords:
    def test_three_or_more_filler_phrases_anywhere_deduct_ten_points(self):
        text = """I am a team player and a hard worker who is detail-oriented and
self-motivated with excellent communication skills.

EXPERIENCE
- Built an API serving 10000 requests using Python and reduced latency by 20 percent
- Automated the deployment pipeline reducing release time by 50 percent for the team
- Designed a caching layer that improved throughput by 30 percent across services
"""
        result = check_content(text)
        issue = next(i for i in result.issues if i.title == "Generic buzzwords")
        assert issue.severity == "low"
        assert issue.points_recoverable == 10

    def test_two_filler_phrases_alone_is_below_the_threshold(self):
        text = """I am a team player and a hard worker.

EXPERIENCE
- Built an API serving 10000 requests using Python and reduced latency by 20 percent
- Automated the deployment pipeline reducing release time by 50 percent for the team
- Designed a caching layer that improved throughput by 30 percent across services
"""
        result = check_content(text)
        assert not any(i.title == "Generic buzzwords" for i in result.issues)

    def test_filler_detection_is_case_insensitive(self):
        text = (
            "TEAM PLAYER. HARD WORKER. DETAIL-ORIENTED.\n\n"
            "EXPERIENCE\n"
            "- Built an API serving 10000 requests using Python and reduced latency by 20 percent\n"
        )
        result = check_content(text)
        assert any(i.title == "Generic buzzwords" for i in result.issues)


class TestGenericSummary:
    def test_a_summary_under_twenty_words_is_flagged_generic(self):
        text = """SUMMARY
Hard worker.

EXPERIENCE
- Built an API serving 10000 requests using Python and reduced latency by 20 percent
- Automated the deployment pipeline reducing release time by 50 percent for the team
- Designed a caching layer that improved throughput by 30 percent across services
"""
        result = check_content(text)
        issue = next(i for i in result.issues if i.title == "Summary is too generic")
        assert issue.severity == "high"
        assert issue.points_recoverable == 10

    def test_a_long_specific_summary_is_not_flagged(self):
        text = """SUMMARY
Backend developer with three years of experience building Python and FastAPI
services, specializing in query optimization and reducing API latency for
high-traffic production systems.

EXPERIENCE
- Built an API serving 10000 requests using Python and reduced latency by 20 percent
- Automated the deployment pipeline reducing release time by 50 percent for the team
- Designed a caching layer that improved throughput by 30 percent across services
"""
        result = check_content(text)
        assert not any(i.title == "Summary is too generic" for i in result.issues)

    def test_no_summary_section_at_all_skips_the_check_rather_than_penalizing(self):
        text = """EXPERIENCE
- Built an API serving 10000 requests using Python and reduced latency by 20 percent
- Automated the deployment pipeline reducing release time by 50 percent for the team
- Designed a caching layer that improved throughput by 30 percent across services
"""
        result = check_content(text)
        assert not any(i.title == "Summary is too generic" for i in result.issues)

    def test_a_sufficiently_long_summary_full_of_filler_and_no_numbers_is_still_flagged(self):
        # >=20 words alone is not enough to pass: >=2 filler phrases AND no quantified
        # character also fails it, even if the word count clears the bar.
        text = """SUMMARY
I am a team player and a hard worker who is detail-oriented and a real
go-getter who thinks outside the box every single day at work.

EXPERIENCE
- Built an API serving 10000 requests using Python and reduced latency by 20 percent
- Automated the deployment pipeline reducing release time by 50 percent for the team
- Designed a caching layer that improved throughput by 30 percent across services
"""
        result = check_content(text)
        assert any(i.title == "Summary is too generic" for i in result.issues)


class TestTheBulletCountGate:
    """The three bullet-ratio checks (weak openers, quantification, long bullets) only run
    once there are at least `_MIN_BULLETS_FOR_RATIO_CHECKS` (3) bullets -- below that, a
    tiny sample is not trusted to judge a ratio from, no matter how the content looks."""

    def test_two_entirely_weak_unquantified_bullets_are_not_penalized_on_ratio(self):
        text = """EXPERIENCE
- Responsible for the backend
- Worked on the frontend
"""
        result = check_content(text)
        assert result.score == 100
        assert result.issues == []

    def test_three_bullets_is_enough_to_trigger_the_checks(self):
        text = """EXPERIENCE
- Responsible for the backend systems and infrastructure management overall
- Worked on the frontend components across several different product teams
- Helped with quality assurance testing for every major release this year
"""
        result = check_content(text)
        assert result.score < 100


class TestBulletExtractionFallback:
    """PDF-to-text extraction sometimes drops literal bullet glyphs; the fallback treats
    long lines inside Experience/Projects as candidate bullets instead of silently
    skipping content scoring."""

    NO_GLYPHS = """EXPERIENCE
Built a scalable backend service that processed thousands of transactions every single day
Reduced database query latency significantly through careful indexing and caching strategies
Automated the entire deployment pipeline across multiple environments reliably and consistently

PROJECTS
Developed a resume parsing tool used by hundreds of students to improve their resumes
"""

    def test_lines_without_bullet_glyphs_are_still_extracted_from_experience_and_projects(self):
        bullets = _extract_bullets(self.NO_GLYPHS)
        assert len(bullets) == 4

    def test_the_fallback_feeds_the_same_scoring_checks(self):
        result = check_content(self.NO_GLYPHS)
        # None of the four fallback lines contain a digit, %, $ or ₹.
        assert any(i.title == "Add measurable achievements" for i in result.issues)

    def test_a_short_candidate_line_is_not_picked_up_by_the_fallback(self):
        text = """EXPERIENCE
Built APIs
"""
        # "Built APIs" is only 2 words, below _MIN_CANDIDATE_LINE_WORDS (4).
        assert _extract_bullets(text) == []

    def test_literal_bullet_glyphs_take_priority_over_the_fallback(self):
        mixed = """EXPERIENCE
- A real bulleted line that starts with a glyph and has enough words in it

Some other paragraph text that is not a bullet and should be ignored entirely here
"""
        bullets = _extract_bullets(mixed)
        assert bullets == ["A real bulleted line that starts with a glyph and has enough words in it"]


class TestEmptyAndMalformedInput:
    def test_empty_string_scores_100_with_no_issues(self):
        result = check_content("")
        assert result.score == 100
        assert result.issues == []
        assert result.strengths == []

    def test_whitespace_only_input_does_not_crash(self):
        result = check_content("   \n\n\t  \n")
        assert result.score == 100

    def test_a_single_bullet_with_no_experience_or_projects_section_does_not_crash(self):
        result = check_content("- Just one lonely bullet point here with no section heading")
        assert 0 <= result.score <= 100
