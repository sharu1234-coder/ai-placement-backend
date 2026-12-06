"""Direct tests for app/services/ats_scoring/checks/contact.py::check_contact.

Category G -- Contact/Professional Info (5% weight). Regex presence+format checks only.
`check_contact` returns a `(CategoryResult, SectionFinding)` tuple -- both halves are
asserted, including the `SectionFinding.content` string, which is the concatenation of
every matched contact pattern and is what the Android parsed-view screen would display.
"""

from app.services.ats_scoring.checks.contact import check_contact

# A phone number with no internal spacing -- see TestPhoneNumberFormatCoverage below for
# why a plausible, commonly-written format is deliberately NOT used as the "detected" case.
ALL_FOUR_PRESENT = (
    "John Doe\n"
    "john.doe@example.com | 9876543210\n"
    "linkedin.com/in/johndoe | github.com/johndoe\n"
)
NOTHING_DETECTABLE = "John Doe\nSoftware engineer with experience in backend systems."


class TestEveryContactDetailPresent:
    def test_all_four_detected_scores_100(self):
        result, _finding = check_contact(ALL_FOUR_PRESENT)
        assert result.score == 100

    def test_all_four_detected_raises_no_issues(self):
        result, _finding = check_contact(ALL_FOUR_PRESENT)
        assert result.issues == []

    def test_all_four_detected_earns_all_four_strengths(self):
        result, _finding = check_contact(ALL_FOUR_PRESENT)
        assert set(result.strengths) == {
            "Email address detected",
            "Phone number detected",
            "LinkedIn profile detected",
            "GitHub profile detected",
        }

    def test_the_section_finding_is_complete_with_all_matches_joined(self):
        _result, finding = check_contact(ALL_FOUR_PRESENT)
        assert finding.section == "contact"
        assert finding.status == "complete"
        assert finding.content == "john.doe@example.com\n9876543210\nlinkedin.com/in/johndoe\ngithub.com/johndoe"


class TestEverythingMissing:
    def test_nothing_detected_scores_thirty(self):
        result, _finding = check_contact(NOTHING_DETECTABLE)
        assert result.score == 100 - 30 - 25 - 15

    def test_three_issues_are_raised_github_is_never_one_of_them(self):
        result, _finding = check_contact(NOTHING_DETECTABLE)
        titles = {i.title for i in result.issues}
        assert titles == {"Missing email address", "Missing phone number", "Missing LinkedIn profile"}

    def test_missing_email_is_the_highest_point_high_severity_issue(self):
        result, _finding = check_contact(NOTHING_DETECTABLE)
        issue = next(i for i in result.issues if i.title == "Missing email address")
        assert issue.severity == "high"
        assert issue.points_recoverable == 30

    def test_missing_phone_is_high_severity_with_twenty_five_points(self):
        result, _finding = check_contact(NOTHING_DETECTABLE)
        issue = next(i for i in result.issues if i.title == "Missing phone number")
        assert issue.severity == "high"
        assert issue.points_recoverable == 25

    def test_missing_linkedin_is_medium_severity_with_fifteen_points(self):
        result, _finding = check_contact(NOTHING_DETECTABLE)
        issue = next(i for i in result.issues if i.title == "Missing LinkedIn profile")
        assert issue.severity == "medium"
        assert issue.points_recoverable == 15

    def test_the_section_finding_is_missing_with_no_content(self):
        _result, finding = check_contact(NOTHING_DETECTABLE)
        assert finding.status == "missing"
        assert finding.content is None


class TestPartialDetection:
    def test_only_an_email_scores_sixty(self):
        result, _finding = check_contact("John Doe\njohn.doe@example.com")
        assert result.score == 100 - 25 - 15  # phone and linkedin missing; email present

    def test_only_an_email_is_needs_improvement_not_missing(self):
        # detected_count (email+phone+linkedin) == 1, > 0 -- the finding status is the
        # middle tier, not "missing".
        _result, finding = check_contact("John Doe\njohn.doe@example.com")
        assert finding.status == "needs_improvement"

    def test_only_an_email_leaves_two_issues_not_three(self):
        result, _finding = check_contact("John Doe\njohn.doe@example.com")
        titles = {i.title for i in result.issues}
        assert titles == {"Missing phone number", "Missing LinkedIn profile"}


class TestGitHubNeverAffectsScore:
    """GitHub is a strength-only signal: present or absent, it changes nothing else."""

    WITHOUT_GITHUB = (
        "John Doe\njohn.doe@example.com | 9876543210\nlinkedin.com/in/johndoe\n"
    )

    def test_github_presence_adds_a_strength_but_no_score_change(self):
        with_github = self.WITHOUT_GITHUB + "github.com/johndoe\n"
        without_result, _f1 = check_contact(self.WITHOUT_GITHUB)
        with_result, _f2 = check_contact(with_github)
        assert without_result.score == with_result.score == 100

    def test_github_absence_raises_no_issue(self):
        result, _finding = check_contact(self.WITHOUT_GITHUB)
        assert not any("github" in i.title.lower() for i in result.issues)

    def test_github_absence_does_not_change_the_finding_status(self):
        # Three of three real signals (email/phone/linkedin) present -> "complete" either way.
        with_github = self.WITHOUT_GITHUB + "github.com/johndoe\n"
        _r1, f1 = check_contact(self.WITHOUT_GITHUB)
        _r2, f2 = check_contact(with_github)
        assert f1.status == f2.status == "complete"


class TestPhoneNumberFormatCoverage:
    """`_PHONE_RE` matches plain 10-digit runs, a leading `+<country><digits>` with no
    internal spaces, and bracket/dash US-style grouping -- but NOT a country code
    separated from the rest by a space, which is exactly how many Indian resumes write
    their number. This is a real, verified gap in the current regex. Pinned as a
    characterization test, not changed: production source is unmodified in this phase."""

    def test_a_ten_digit_run_with_no_separators_is_detected(self):
        result, _finding = check_contact("Contact: 9876543210")
        assert "Phone number detected" in result.strengths

    def test_a_us_style_dashed_number_is_detected(self):
        result, _finding = check_contact("Contact: 555-123-4567")
        assert "Phone number detected" in result.strengths

    def test_a_plus_country_code_with_no_internal_space_is_detected(self):
        result, _finding = check_contact("Contact: +919876543210")
        assert "Phone number detected" in result.strengths

    def test_a_plus_country_code_separated_by_a_space_is_not_detected(self):
        # +91 98765 43210 -- a very common way to write an Indian mobile number -- does not
        # match `_PHONE_RE`. Documented here so a future change to the regex has a test to
        # update deliberately rather than discovering this by accident.
        result, _finding = check_contact("Contact: +91 98765 43210")
        assert "Phone number detected" not in result.strengths
        assert any(i.title == "Missing phone number" for i in result.issues)


class TestEmptyAndMalformedInput:
    def test_empty_string_scores_thirty_and_does_not_crash(self):
        result, finding = check_contact("")
        assert result.score == 30
        assert finding.status == "missing"

    def test_an_email_like_string_with_no_real_tld_is_not_matched(self):
        result, _finding = check_contact("Contact me at john.doe@")
        assert "Email address detected" not in result.strengths
