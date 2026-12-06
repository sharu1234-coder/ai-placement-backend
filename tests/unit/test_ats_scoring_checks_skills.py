"""Direct tests for app/services/ats_scoring/checks/skills.py::check_skills.

Category D -- Skills & Technical Coverage (15% weight). Two regression tests already exist
in `tests/unit/test_ats_scoring_engine.py` for the blank-skill/alignment bug
(`test_a_blank_skill_entry_does_not_misalign_duplicate_detection` and
`test_genuine_duplicate_skills_are_still_detected_after_the_alignment_fix`) -- they are not
repeated here. This file covers the rest of the module's branches: the too-few-skills
threshold, the unlisted-common-term scan (including the alias false-positive guard), the
duplicate-group penalty's per-group scaling and its cap, the same-text-different-case
non-duplicate boundary, and the organized-section strength.
"""

from app.services.ats_scoring.checks.skills import check_skills


class TestTooFewSkills:
    """_MIN_SKILL_COUNT is 5; the check is strictly `<`, so 5 itself must not fire."""

    def test_four_skills_deducts_twenty_points(self):
        result = check_skills(["Python", "SQL", "Java", "Git"], "irrelevant text")
        assert result.score == 80

    def test_four_skills_raises_a_high_severity_issue_naming_the_count(self):
        result = check_skills(["Python", "SQL", "Java", "Git"], "irrelevant text")
        issue = next(i for i in result.issues if i.title == "Too few skills listed")
        assert issue.severity == "high"
        assert issue.points_recoverable == 20
        assert "Only 4 skill(s)" in issue.description

    def test_exactly_five_skills_is_not_penalized(self):
        result = check_skills(["Python", "SQL", "Java", "Git", "Docker"], "irrelevant text")
        assert result.score == 100
        assert not any(i.title == "Too few skills listed" for i in result.issues)

    def test_five_or_more_earns_the_count_strength(self):
        result = check_skills(["Python", "SQL", "Java", "Git", "Docker"], "irrelevant text")
        assert "5 skills listed" in result.strengths

    def test_an_empty_skills_list_is_the_worst_case_of_this_branch(self):
        result = check_skills([], "irrelevant text")
        issue = next(i for i in result.issues if i.title == "Too few skills listed")
        assert "Only 0 skill(s)" in issue.description


class TestUnlistedCommonTerms:
    """A term from the curated technical-term list that appears in raw_text but not in the
    skills list -- a real, checkable "you mentioned it but didn't list it" signal."""

    FIVE_SKILLS = ["Python", "SQL", "Java", "Git", "Docker"]

    def test_a_mentioned_but_unlisted_term_deducts_ten_points(self):
        text = "Experienced with Kubernetes and Docker in production environments daily."
        result = check_skills(self.FIVE_SKILLS, text)
        issue = next(i for i in result.issues if i.title == "Skills mentioned but not listed")
        assert issue.severity == "medium"
        assert issue.points_recoverable == 10
        assert "Kubernetes" in issue.description

    def test_a_term_already_listed_is_not_flagged_as_unlisted(self):
        # "Docker" is in both the text and the skills list -- must not double-count.
        text = "Experienced with Docker in production environments."
        result = check_skills(self.FIVE_SKILLS, text)
        assert not any(i.title == "Skills mentioned but not listed" for i in result.issues)

    def test_an_alias_match_suppresses_the_unlisted_flag(self):
        # Skill is "JS"; text says "javascript" -- _normalize maps both to the same key,
        # so this must NOT be reported as an unlisted term.
        result = check_skills(["Python", "SQL", "Java", "Git", "JS"], "I use javascript daily for frontend work.")
        assert not any(i.title == "Skills mentioned but not listed" for i in result.issues)
        assert result.score == 100

    def test_multiple_unlisted_terms_are_capped_at_three_examples_in_the_message(self):
        text = "I use react, angular, vue, docker daily for everything in my current job."
        result = check_skills(["Python"], text)
        unlisted_note = next(n for n in result.improvements if "mentioned in your resume" in n)
        # Exactly three comma-separated examples named, titled from the lowercase term list.
        assert unlisted_note.startswith("React, Angular, Vue")

    def test_matching_is_a_whole_word_boundary_not_a_substring(self):
        # "go" is in _COMMON_TECH_TERMS; "going" must not match it mid-word.
        result = check_skills(self.FIVE_SKILLS, "I am going to the office every day for work.")
        assert not any("Go" in n for n in result.improvements if "mentioned in your resume" in n)


class TestDuplicateDetection:
    """Separate from the blank-entry alignment regression tests already in
    test_ats_scoring_engine.py -- these cover the penalty's own scaling and cap, and the
    same-case-literal-repeat boundary the module explicitly does not treat as a duplicate."""

    def test_one_duplicate_group_deducts_five_points(self):
        result = check_skills(["Python", "JS", "JavaScript", "SQL", "Git"], "text")
        issue = next(i for i in result.issues if i.title == "Duplicate-looking skills")
        assert issue.severity == "low"
        assert issue.points_recoverable == 5

    def test_four_duplicate_groups_are_capped_at_ten_points_not_twenty(self):
        result = check_skills(
            ["JS", "JavaScript", "TS", "TypeScript", "py", "Python", "ML", "Machine Learning"], "text"
        )
        issue = next(i for i in result.issues if i.title == "Duplicate-looking skills")
        assert issue.points_recoverable == 10

    def test_the_same_text_repeated_in_a_different_case_is_not_a_duplicate(self):
        # "Python" and "python" normalize to the same key, but since the ORIGINAL text is
        # identical except for case, the module treats this as the same entry, not a
        # duplicate-looking pair -- distinct from "JS"/"JavaScript", which look genuinely
        # different to a human reader.
        result = check_skills(["Python", "python", "SQL", "Git", "Java"], "text")
        assert not any(i.title == "Duplicate-looking skills" for i in result.issues)
        assert result.score == 100

    def test_a_genuinely_distinct_spelling_pair_is_still_caught(self):
        result = check_skills(["Node.js", "nodejs", "SQL", "Git", "Java"], "text")
        assert any(i.title == "Duplicate-looking skills" for i in result.issues)


class TestSkillsSectionFormatting:
    def test_a_category_colon_formatted_section_earns_the_strength(self):
        text = "SKILLS\nLanguages: Python, SQL\nTools: Docker, Git\n\nOther unrelated content."
        result = check_skills(["Python", "SQL", "Docker", "Git", "Java"], text)
        assert "Skills are organized into clear categories" in result.strengths

    def test_a_plain_comma_list_does_not_earn_the_formatting_strength(self):
        text = "SKILLS\nPython, SQL, Docker, Git, Java"
        result = check_skills(["Python", "SQL", "Docker", "Git", "Java"], text)
        assert "Skills are organized into clear categories" not in result.strengths

    def test_no_skills_heading_at_all_does_not_crash(self):
        result = check_skills(["Python", "SQL", "Docker", "Git", "Java"], "No heading here at all.")
        assert "Skills are organized into clear categories" not in result.strengths


class TestACleanInputHasNoIssues:
    def test_five_well_covered_skills_with_no_unlisted_mentions_scores_100(self):
        result = check_skills(["Python", "SQL", "Docker", "Git", "Java"], "A plain resume with no extra tech terms.")
        assert result.score == 100
        assert result.issues == []


class TestEmptyAndMalformedInput:
    def test_empty_skills_and_empty_text_does_not_crash(self):
        result = check_skills([], "")
        assert 0 <= result.score <= 100
        assert any(i.title == "Too few skills listed" for i in result.issues)

    def test_the_too_few_check_counts_raw_entries_including_blanks(self):
        # Documented behaviour, not a desirable property: `len(extracted_skills) <
        # _MIN_SKILL_COUNT` runs against the RAW list, before `non_blank_skills` is
        # computed a few lines later for duplicate detection. So 2 blank entries plus 3
        # real ones (5 total) clears the minimum here, even though only 3 are real skills
        # -- unlike duplicate detection, which does filter blanks. Pinned as-is because
        # this phase changes no production source; a tightening of this check is outside
        # R2's scope.
        result = check_skills(["   ", "  ", "Python", "SQL", "Java"], "text")
        assert not any(i.title == "Too few skills listed" for i in result.issues)
        assert result.score == 100
