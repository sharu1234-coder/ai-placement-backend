"""Direct tests for app/services/ats_scoring/checks/structure.py::check_structure.

Category B -- Resume Structure & Sections (15% weight). `check_structure(raw_text,
extracted_counts)` calls `split_into_sections` itself, so fixtures here are real resume-text
blocks with heading lines `section_split.py`'s regex recognizes, not pre-built section dicts.
It returns a `(CategoryResult, List[SectionFinding])` tuple -- both halves are asserted.

Every section body below the Skills heading is deliberately >= 15 words (the module's own
`_MIN_SUBSTANTIVE_WORDS`): `extracted_counts` has no "skills" key in production (`score_resume`
only ever builds education/experience/projects/certifications counts), so the Skills section's
thinness is decided by word count alone, with no AI-extracted-count override possible --
unlike the other three core sections. A short, comma-only skills line would therefore always
be flagged thin regardless of how many real skills it lists; every fixture here accounts for
that rather than fighting it, since this phase does not change production behavior.
"""

from app.services.ats_scoring.checks.structure import check_structure

COMPLETE_RESUME = """SUMMARY
Backend developer with several years of experience building REST APIs and
optimizing database queries for high traffic production systems.

SKILLS
Python, SQL, Docker, Git, FastAPI, PostgreSQL, Redis, Kubernetes, AWS, Linux, React, TypeScript, GraphQL, Terraform, Jenkins

EXPERIENCE
Software Engineering Intern at Acme Corp, built internal tooling used by every engineering team across the company.

PROJECTS
Resume analyzer that parsed and scored thousands of uploaded PDF resumes for ATS compatibility automatically and reliably.

EDUCATION
BSc Computer Science, XYZ University, graduated with honors after four years of coursework and research.

CERTIFICATIONS
AWS Certified Cloud Practitioner

ACHIEVEMENTS
Won first place in the university hackathon for a data pipeline project built over one weekend.

LANGUAGES
English, Hindi
"""

NOTHING_BUT_A_NAME = "Jordan Lee"


def _counts(**overrides):
    base = {"education": 0, "experience": 0, "projects": 0, "certifications": 0}
    base.update(overrides)
    return base


class TestACompleteResumeHasNoIssues:
    def test_no_issues_when_every_section_is_present_and_substantive(self):
        result, _findings = check_structure(
            COMPLETE_RESUME, _counts(education=1, experience=1, projects=1, certifications=1)
        )
        assert result.issues == []

    def test_a_complete_resume_scores_100(self):
        result, _findings = check_structure(
            COMPLETE_RESUME, _counts(education=1, experience=1, projects=1, certifications=1)
        )
        assert result.score == 100

    def test_every_present_section_is_recorded_as_a_strength(self):
        result, _findings = check_structure(
            COMPLETE_RESUME, _counts(education=1, experience=1, projects=1, certifications=1)
        )
        joined = " ".join(result.strengths)
        for key in ("Skills", "Education", "Summary", "Experience", "Projects"):
            assert key in joined

    def test_every_findable_section_has_a_non_missing_finding(self):
        _result, findings = check_structure(
            COMPLETE_RESUME, _counts(education=1, experience=1, projects=1, certifications=1)
        )
        assert all(f.status != "missing" for f in findings)
        assert len(findings) == 8


class TestMissingCoreSections:
    def test_missing_everything_deducts_every_core_and_bonus_and_nice_to_have_penalty(self):
        # skills(25) + education(20) + summary(10) + experience(5, gentle) + projects(10) +
        # nice-to-have(5) = 75 deducted.
        result, _findings = check_structure(NOTHING_BUT_A_NAME, _counts())
        assert result.score == 25

    def test_missing_skills_is_a_high_severity_twenty_five_point_issue(self):
        result, _findings = check_structure(NOTHING_BUT_A_NAME, _counts())
        issue = next(i for i in result.issues if i.title == "Missing Skills section")
        assert issue.severity == "high"
        assert issue.points_recoverable == 25
        assert issue.category == "structure"

    def test_missing_education_is_high_severity_with_twenty_points(self):
        result, _findings = check_structure(NOTHING_BUT_A_NAME, _counts())
        issue = next(i for i in result.issues if i.title == "Missing Education section")
        assert issue.severity == "high"
        assert issue.points_recoverable == 20

    def test_missing_summary_is_medium_severity_with_ten_points(self):
        result, _findings = check_structure(NOTHING_BUT_A_NAME, _counts())
        issue = next(i for i in result.issues if i.title == "Missing Summary section")
        assert issue.severity == "medium"
        assert issue.points_recoverable == 10

    def test_missing_section_finding_has_no_content(self):
        _result, findings = check_structure(NOTHING_BUT_A_NAME, _counts())
        skills_finding = next(f for f in findings if f.section == "skills")
        assert skills_finding.status == "missing"
        assert skills_finding.content is None

    def test_four_issues_are_raised_for_a_name_only_resume(self):
        # skills, education, summary, projects -- experience is exempt (gently optional).
        result, _findings = check_structure(NOTHING_BUT_A_NAME, _counts())
        titles = {i.title for i in result.issues}
        assert titles == {
            "Missing Skills section",
            "Missing Education section",
            "Missing Summary section",
            "Missing Projects section",
        }


class TestExperienceIsGentlyOptional:
    """The one core section the product deliberately never scolds a student about."""

    NO_EXPERIENCE = COMPLETE_RESUME.replace(
        "EXPERIENCE\nSoftware Engineering Intern at Acme Corp, built internal tooling used by "
        "every engineering team across the company.\n\n",
        "",
    )

    def test_missing_experience_still_lowers_the_score_by_five(self):
        result, _findings = check_structure(
            self.NO_EXPERIENCE, _counts(education=1, projects=1, certifications=1)
        )
        assert result.score == 95

    def test_missing_experience_raises_no_issue_at_all(self):
        result, _findings = check_structure(
            self.NO_EXPERIENCE, _counts(education=1, projects=1, certifications=1)
        )
        assert result.issues == []

    def test_missing_experience_raises_no_improvement_note_either(self):
        result, _findings = check_structure(
            self.NO_EXPERIENCE, _counts(education=1, projects=1, certifications=1)
        )
        assert result.improvements == []

    def test_missing_experience_still_produces_a_missing_section_finding(self):
        _result, findings = check_structure(
            self.NO_EXPERIENCE, _counts(education=1, projects=1, certifications=1)
        )
        exp_finding = next(f for f in findings if f.section == "experience")
        assert exp_finding.status == "missing"


class TestMissingBonusSection:
    NO_PROJECTS = COMPLETE_RESUME.replace(
        "PROJECTS\nResume analyzer that parsed and scored thousands of uploaded PDF resumes for "
        "ATS compatibility automatically and reliably.\n\n",
        "",
    )

    def test_missing_projects_deducts_ten_points_as_medium(self):
        result, _findings = check_structure(
            self.NO_PROJECTS, _counts(education=1, experience=1, certifications=1)
        )
        issue = next(i for i in result.issues if i.title == "Missing Projects section")
        assert issue.severity == "medium"
        assert issue.points_recoverable == 10
        assert result.score == 90


class TestThinSectionDetection:
    """Thin requires BOTH a short heading body (<15 words) AND zero already-extracted
    items for that category -- the AI-parsed count can override a short raw-text body,
    for the three sections where that override is reachable at all (see module docstring
    above for why Skills can never receive it in production)."""

    THIN_RESUME = """SUMMARY
Developer.

SKILLS
Python, SQL, Docker, Git, FastAPI, PostgreSQL, Redis, Kubernetes, AWS, Linux, React, TypeScript, GraphQL, Terraform, Jenkins

EXPERIENCE
Intern.

EDUCATION
XYZ University
"""

    def test_a_short_body_with_zero_extracted_items_is_flagged_thin(self):
        result, findings = check_structure(self.THIN_RESUME, _counts(education=1))
        issue = next(i for i in result.issues if i.title == "Summary section is thin")
        assert issue.severity == "low"
        assert issue.points_recoverable == 5
        finding = next(f for f in findings if f.section == "summary")
        assert finding.status == "needs_improvement"

    def test_exactly_fifteen_words_is_not_thin(self):
        # The Skills body above is exactly 15 words; _MIN_SUBSTANTIVE_WORDS=15 is a strict
        # "<", so the boundary value itself must not be flagged.
        result, _findings = check_structure(self.THIN_RESUME, _counts(education=1))
        assert not any("Skills section is thin" in i.title for i in result.issues)

    def test_a_short_experience_body_is_not_thin_when_items_were_already_extracted(self):
        result, _findings = check_structure(self.THIN_RESUME, _counts(education=1, experience=3))
        assert not any("Experience section is thin" in i.title for i in result.issues)

    def test_the_extracted_count_override_does_not_reach_skills(self):
        # Confirms the module docstring's claim directly: even a very high skills count
        # cannot rescue a short Skills body, because extracted_counts has no "skills" key
        # anywhere this function is actually called from.
        short_skills = self.THIN_RESUME.replace(
            "Python, SQL, Docker, Git, FastAPI, PostgreSQL, Redis, Kubernetes, AWS, Linux, "
            "React, TypeScript, GraphQL, Terraform, Jenkins",
            "Python, SQL, Docker",
        )
        result, _findings = check_structure(short_skills, _counts(education=1, experience=3))
        assert any("Skills section is thin" in i.title for i in result.issues)

    def test_a_thin_section_description_names_the_section(self):
        result, _findings = check_structure(self.THIN_RESUME, _counts(education=1))
        issue = next(i for i in result.issues if i.title == "Experience section is thin")
        assert "experience" in issue.description.lower()


class TestNiceToHaveSections:
    """The -5 penalty only fires when certifications, achievements AND languages are ALL
    absent -- any one of the three present must suppress it entirely."""

    BASE = """SUMMARY
Backend developer with experience building REST APIs and optimizing queries for production systems end to end.

SKILLS
Python, SQL, Docker, Git, FastAPI, PostgreSQL, Redis, Kubernetes, AWS, Linux, React, TypeScript, GraphQL, Terraform, Jenkins

EXPERIENCE
Built internal tooling at Acme Corp during a summer internship focused on backend reliability improvements.

EDUCATION
XYZ University, BSc Computer Science degree completed over four full years of study and coursework.
"""

    def test_all_three_missing_deducts_five_points(self):
        result, _findings = check_structure(self.BASE, _counts(education=1, experience=1))
        assert any(
            "certifications, achievements, or languages" in note.lower()
            for note in result.improvements
        )

    def test_one_present_suppresses_the_penalty_entirely(self):
        with_certs = self.BASE + "\nCERTIFICATIONS\nAWS Certified Cloud Practitioner\n"
        result, _findings = check_structure(with_certs, _counts(education=1, experience=1))
        assert not any(
            "certifications, achievements, or languages" in note.lower()
            for note in result.improvements
        )

    def test_a_missing_nice_to_have_section_never_raises_an_issue_object(self):
        # Only an `improvements` note is produced for this penalty -- no IssueDraft at all,
        # even though the score is lowered. Distinct from every core/bonus section above.
        result, _findings = check_structure(self.BASE, _counts(education=1, experience=1))
        assert not any(
            "certif" in i.title.lower() or "achievement" in i.title.lower() or "language" in i.title.lower()
            for i in result.issues
        )

    def test_present_nice_to_have_sections_get_good_status_findings(self):
        with_certs = self.BASE + "\nCERTIFICATIONS\nAWS Certified Cloud Practitioner\n"
        _result, findings = check_structure(with_certs, _counts(education=1, experience=1))
        cert_finding = next(f for f in findings if f.section == "certifications")
        assert cert_finding.status == "good"
        assert cert_finding.content is not None

    def test_absent_nice_to_have_sections_get_missing_status_findings(self):
        _result, findings = check_structure(self.BASE, _counts(education=1, experience=1))
        for key in ("certifications", "achievements", "languages"):
            finding = next(f for f in findings if f.section == key)
            assert finding.status == "missing"


class TestEmptyAndMalformedInput:
    def test_empty_string_does_not_crash_and_misses_everything_detectable(self):
        result, findings = check_structure("", _counts())
        assert result.score == 25
        assert len(result.issues) == 4
        assert len(findings) == 8
        assert all(f.status == "missing" for f in findings)

    def test_whitespace_only_input_behaves_like_empty(self):
        result, _findings = check_structure("   \n\n   \n", _counts())
        assert result.score == 25

    def test_a_heading_word_appearing_mid_sentence_is_not_mistaken_for_a_section(self):
        # "skills" here is not a standalone heading line, so this must still count as missing.
        prose = "I have many skills including communication and a strong work ethic overall."
        result, _findings = check_structure(prose, _counts())
        assert any(i.title == "Missing Skills section" for i in result.issues)
