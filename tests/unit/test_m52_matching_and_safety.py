"""M5.2 Batch 3 -- URL safety, deterministic matching, and the gate on outbound requests.

Two things are being protected here. The first is the student: a URL that reaches the
catalogue must be one a reviewer approved, over https, with no credentials, no odd port and no
IP literal. The second is the claim: ordering is decided by stored facts alone, so the same
data always produces the same list and every reason shown can be checked against the page.
"""

import datetime

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.database.base import Base
from app.models.learning_resource import (
    VERIFICATION_CURATED,
    VERIFICATION_INACTIVE,
    VERIFICATION_LINK_CHECKED,
    VERIFICATION_SOURCE_MAINTAINER_CHECK,
    LearningResource,
)
from app.models.role import Role
from app.models.role_skill_weight_source import RoleSkillWeightSource
from app.models.skill_vocabulary import SkillAlias, SkillVocabulary
from app.services import learning_resources, resource_verification
from app.services.resource_verification import ResourceUrlRejected


@pytest.fixture()
def db():
    engine = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(bind=engine)
    session = sessionmaker(bind=engine)()
    yield session
    session.close()


def _resource(db, **overrides) -> LearningResource:
    defaults = dict(
        canonical_skill_id=None,
        skill_name="Python",
        skill_name_folded="python",
        title="The Python Tutorial",
        provider="Python",
        url="https://docs.python.org/3/tutorial/index.html",
        url_host="docs.python.org",
        resource_type="official_tutorial",
        difficulty="beginner",
        language="en",
        estimated_minutes=None,
        pricing="free",
        description=None,
        verification_status=VERIFICATION_CURATED,
        verification_source="official_domain_allowlist",
        last_verified_at=None,
        provenance="seeded",
        is_active=True,
    )
    defaults.update(overrides)
    row = LearningResource(**defaults)
    db.add(row)
    db.commit()
    db.refresh(row)
    return row


# --------------------------------------------------------------------------- URL safety


class TestUrlSafety:
    def test_an_allowlisted_https_url_is_accepted_and_returns_its_host(self):
        assert resource_verification.validate_url("https://docs.python.org/3/tutorial/") == "docs.python.org"

    @pytest.mark.parametrize(
        "url,fragment",
        [
            ("http://docs.python.org/3/", "https"),
            ("ftp://docs.python.org/3/", "https"),
            ("https://user:pass@docs.python.org/3/", "credentials"),
            ("https://docs.python.org:8443/3/", "port"),
            ("https://93.184.216.34/docs", "IP address"),
            ("https://docs.python.org.evil.test/3/", "allowlist"),
            ("https://raw.githubusercontent.com/x/y", "allowlist"),
            ("https://docs.python.org/3/ tutorial", "whitespace"),
            ("", "required"),
        ],
    )
    def test_an_unsafe_or_unattributable_url_is_rejected_with_the_reason(self, url, fragment):
        with pytest.raises(ResourceUrlRejected) as caught:
            resource_verification.validate_url(url)
        assert fragment.lower() in str(caught.value).lower()

    def test_http_is_rejected_rather_than_upgraded(self):
        """Silently rewriting to https would store a URL nobody curated and present it as the
        one that was reviewed."""
        with pytest.raises(ResourceUrlRejected):
            resource_verification.validate_url("http://docs.python.org/3/")

    def test_an_over_length_url_is_rejected_before_the_database_sees_it(self):
        long_url = "https://docs.python.org/3/" + ("a" * resource_verification.MAX_URL_LENGTH)
        with pytest.raises(ResourceUrlRejected) as caught:
            resource_verification.validate_url(long_url)
        assert "exceeds" in str(caught.value)

    def test_a_subdomain_of_an_allowlisted_host_is_not_itself_allowlisted(self):
        """The reason the allowlist holds exact hosts: a wildcard on a documentation domain
        would admit every user-controlled page hosted beneath it."""
        with pytest.raises(ResourceUrlRejected):
            resource_verification.validate_url("https://evil.docs.python.org/3/")

    def test_tier_and_publisher_come_from_the_reviewed_list(self):
        assert resource_verification.tier_of("docs.python.org") == resource_verification.TIER_OFFICIAL_DOCS
        assert resource_verification.publisher_of("leetcode.com") == "LeetCode"
        assert resource_verification.is_official_documentation("docs.python.org") is True
        assert resource_verification.is_official_documentation("leetcode.com") is False

    def test_an_unknown_host_sorts_last_rather_than_raising_during_ordering(self):
        """Ordering must never crash on a row whose publisher was de-listed after curation."""
        assert resource_verification.tier_rank("not-reviewed.test") == len(resource_verification.TIER_ORDER)

    def test_every_allowlisted_host_has_a_tier_and_a_publisher(self):
        for host in resource_verification.allowlisted_hosts():
            assert resource_verification.tier_of(host) in resource_verification.TIER_ORDER
            assert resource_verification.publisher_of(host)


# ------------------------------------------------------------------ deterministic matching


class TestResourcesForSkill:
    def test_an_official_tutorial_outranks_a_practice_platform(self, db):
        practice = _resource(
            db, title="LeetCode", url="https://leetcode.com/studyplan/", url_host="leetcode.com",
            resource_type="practice", provider="LeetCode",
        )
        official = _resource(db)

        ranked = learning_resources.resources_for_skill(db, "Python")

        assert [match.resource.id for match in ranked] == [official.id, practice.id]

    def test_a_checked_link_outranks_an_unchecked_one_from_a_better_publisher(self, db):
        """Evidence that somebody opened the page beats publisher reputation. It is the only
        signal in the ordering that reflects reality rather than curation."""
        checked = _resource(
            db, title="LeetCode", url="https://leetcode.com/studyplan/", url_host="leetcode.com",
            resource_type="practice", provider="LeetCode",
            verification_status=VERIFICATION_LINK_CHECKED,
            verification_source=VERIFICATION_SOURCE_MAINTAINER_CHECK,
            last_verified_at=datetime.datetime(2026, 12, 20, tzinfo=datetime.timezone.utc),
        )
        _resource(db)

        ranked = learning_resources.resources_for_skill(db, "Python")

        assert ranked[0].resource.id == checked.id

    def test_the_order_is_identical_across_repeated_calls(self, db):
        """A list that reshuffles between requests looks broken and makes pagination lie."""
        _resource(db, title="A", url="https://docs.python.org/3/a.html")
        _resource(db, title="B", url="https://docs.python.org/3/b.html")
        _resource(db, title="C", url="https://docs.python.org/3/c.html")

        first = [m.resource.id for m in learning_resources.resources_for_skill(db, "Python")]
        second = [m.resource.id for m in learning_resources.resources_for_skill(db, "Python")]

        assert first == second

    def test_an_inactive_resource_is_never_recommended(self, db):
        _resource(db, is_active=False, title="Retired")

        assert learning_resources.resources_for_skill(db, "Python") == []

    def test_a_resource_the_checker_found_gone_is_never_recommended(self, db):
        _resource(
            db, verification_status=VERIFICATION_INACTIVE,
            last_verified_at=datetime.datetime(2026, 12, 20, tzinfo=datetime.timezone.utc),
        )

        assert learning_resources.resources_for_skill(db, "Python") == []

    def test_a_custom_ai_generated_skill_name_still_finds_its_resources(self, db):
        """The whole reason canonical_skill_id is nullable. A career path generated by a model
        names skills the vocabulary has never seen, and those students get resources too."""
        row = _resource(db, skill_name="LangChain / LlamaIndex", skill_name_folded="langchain / llamaindex")

        ranked = learning_resources.resources_for_skill(db, "LangChain / LlamaIndex")

        assert [m.resource.id for m in ranked] == [row.id]

    def test_a_skill_is_found_by_a_spelling_that_only_the_alias_table_knows(self, db):
        """M5.1's alias table earning its place: a resource curated as "Networking" must be
        found by a roadmap task that says "Networks"."""
        canonical = SkillVocabulary(
            key="networking", canonical_name="Networking", assessment_type="technical",
            provenance="seeded", status="active",
        )
        db.add(canonical)
        db.commit()
        db.refresh(canonical)
        db.add(SkillAlias(canonical_skill_id=canonical.id, alias="Networks", alias_folded="networks", source="db_weight"))
        db.commit()
        row = _resource(
            db, skill_name="Networking", skill_name_folded="networking", canonical_skill_id=canonical.id,
            title="Cloudflare Learning Center", url="https://www.cloudflare.com/learning/",
            url_host="www.cloudflare.com", provider="Cloudflare Learning Center", resource_type="documentation",
        )

        ranked = learning_resources.resources_for_skill(db, "Networks")

        assert [m.resource.id for m in ranked] == [row.id]

    def test_an_unknown_skill_returns_nothing_rather_than_something_adjacent(self, db):
        _resource(db)

        assert learning_resources.resources_for_skill(db, "Quantum Alchemy") == []

    def test_the_difficulty_filter_excludes_other_levels(self, db):
        _resource(db, difficulty="beginner", title="Intro")
        advanced = _resource(db, difficulty="advanced", title="Deep", url="https://docs.python.org/3/deep.html")

        ranked = learning_resources.resources_for_skill(db, "Python", difficulty="advanced")

        assert [m.resource.id for m in ranked] == [advanced.id]

    def test_the_resource_type_filter_excludes_other_types(self, db):
        _resource(db, resource_type="official_tutorial")
        docs = _resource(db, resource_type="documentation", url="https://docs.python.org/3/library/index.html")

        ranked = learning_resources.resources_for_skill(db, "Python", resource_type="documentation")

        assert [m.resource.id for m in ranked] == [docs.id]

    def test_the_limit_is_clamped_to_a_sane_maximum(self, db):
        for index in range(4):
            _resource(db, title=f"R{index}", url=f"https://docs.python.org/3/r{index}.html")

        assert len(learning_resources.resources_for_skill(db, "Python", limit=9999)) == 4
        assert len(learning_resources.resources_for_skill(db, "Python", limit=0)) == 1


class TestReasonsAreHonest:
    def test_an_unchecked_resource_says_so_in_plain_words(self, db):
        _resource(db)

        reasons = learning_resources.resources_for_skill(db, "Python")[0].reasons

        assert any("has not been opened by TALVIORA AI" in reason for reason in reasons)
        assert not any("last checked" in reason.lower() for reason in reasons)

    def test_a_checked_resource_states_the_date_it_was_checked(self, db):
        _resource(
            db, verification_status=VERIFICATION_LINK_CHECKED,
            verification_source=VERIFICATION_SOURCE_MAINTAINER_CHECK,
            last_verified_at=datetime.datetime(2026, 12, 20, 9, 30, tzinfo=datetime.timezone.utc),
        )

        reasons = learning_resources.resources_for_skill(db, "Python")[0].reasons

        assert any("Link last checked on 2026-12-20." == reason for reason in reasons)

    def test_official_documentation_is_named_as_such(self, db):
        _resource(db)

        reasons = learning_resources.resources_for_skill(db, "Python")[0].reasons

        assert any("its own official documentation" in reason for reason in reasons)

    def test_a_practice_platform_is_not_called_official_documentation(self, db):
        _resource(
            db, url="https://leetcode.com/studyplan/", url_host="leetcode.com",
            provider="LeetCode", resource_type="practice",
        )

        reasons = learning_resources.resources_for_skill(db, "Python")[0].reasons

        assert any(reason == "Published by LeetCode." for reason in reasons)
        assert not any("official documentation" in reason for reason in reasons)

    def test_a_skill_only_request_is_not_presented_as_personalised(self, db):
        _resource(db)

        match = learning_resources.resources_for_skill(db, "Python")[0]

        assert match.basis == learning_resources.BASIS_SKILL_ONLY
        assert match.role_weight is None

    def test_a_role_weight_is_quoted_when_the_caller_supplies_one(self, db):
        _resource(db)

        match = learning_resources.resources_for_skill(
            db, "Python", role_name="SDE", role_weight=0.9, assessment_type="coding",
            basis=learning_resources.BASIS_ROLE_REQUIREMENT,
        )[0]

        assert any("core requirement for SDE (weight 0.9)." in reason for reason in match.reasons)
        assert any("tests it as coding" in reason for reason in match.reasons)

    def test_a_supporting_weight_is_not_described_as_core(self, db):
        _resource(db)

        match = learning_resources.resources_for_skill(db, "Python", role_name="SDE", role_weight=0.5)[0]

        assert any("supporting requirement" in reason for reason in match.reasons)

    def test_a_gap_is_named_as_the_reason_rather_than_implied(self, db):
        _resource(db)

        match = learning_resources.resources_for_skill(db, "Python", is_gap=True)[0]

        assert any("flagged this skill as a gap" in reason for reason in match.reasons)


class TestResourcesForRole:
    def _role_with_requirements(self, db, requirements):
        role = Role(name="SDE", category="Engineering", status="active", active_weight_version=1)
        db.add(role)
        db.commit()
        db.refresh(role)
        # canonical_skill_id is NOT NULL on this table -- M5.1 requires every curated weight to
        # name a canonical skill, so the vocabulary entry has to exist first.
        for skill, weight, assessment in requirements:
            canonical = SkillVocabulary(
                key=skill.casefold().replace(" ", "_"), canonical_name=skill,
                assessment_type=assessment, provenance="curated", status="active",
            )
            db.add(canonical)
            db.commit()
            db.refresh(canonical)
            db.add(
                RoleSkillWeightSource(
                    role_id=role.id, canonical_skill_id=canonical.id, skill_name=skill,
                    weight=weight, assessment_type=assessment,
                    version=1, provenance="curated", confidence_band="medium",
                    observed_at=datetime.date(2026, 12, 1),
                )
            )
        db.commit()
        return role

    def test_requirements_are_served_heaviest_skill_first(self, db):
        role = self._role_with_requirements(db, [("DSA", 1.0, "coding"), ("OOP", 0.7, "technical")])
        _resource(db, skill_name="OOP", skill_name_folded="oop", title="OOP docs",
                  url="https://docs.python.org/3/tutorial/classes.html")
        _resource(db, skill_name="DSA", skill_name_folded="dsa", title="DSA practice",
                  url="https://leetcode.com/studyplan/", url_host="leetcode.com",
                  provider="LeetCode", resource_type="practice")

        matches, unresourced = learning_resources.resources_for_role(db, role.id)

        assert [m.resource.skill_name for m in matches] == ["DSA", "OOP"]
        assert unresourced == []

    def test_a_requirement_with_no_curated_resource_is_reported_not_hidden(self, db):
        """The honest half of the answer. A shorter list that looks complete is the failure
        mode M5.1's `insufficient_data` was introduced to avoid."""
        role = self._role_with_requirements(db, [("DSA", 1.0, "coding"), ("Aptitude", 0.5, "aptitude")])
        _resource(db, skill_name="DSA", skill_name_folded="dsa", title="DSA practice",
                  url="https://leetcode.com/studyplan/", url_host="leetcode.com",
                  provider="LeetCode", resource_type="practice")

        matches, unresourced = learning_resources.resources_for_role(db, role.id)

        assert [m.resource.skill_name for m in matches] == ["DSA"]
        assert unresourced == ["Aptitude"]

    def test_the_same_page_is_not_recommended_twice_in_one_role_list(self, db):
        """OWASP Top 10 is legitimately curated for two skills. Showing it twice in one list is
        the duplicate a student would actually notice."""
        role = self._role_with_requirements(
            db, [("Security Fundamentals", 0.9, "technical"), ("Common vulnerabilities", 0.8, "technical")]
        )
        shared = "https://owasp.org/www-project-top-ten/"
        _resource(db, skill_name="Security Fundamentals", skill_name_folded="security fundamentals",
                  title="OWASP Top 10", url=shared, url_host="owasp.org", provider="OWASP",
                  resource_type="documentation", difficulty="intermediate")
        _resource(db, skill_name="Common vulnerabilities", skill_name_folded="common vulnerabilities",
                  title="OWASP Top 10", url=shared, url_host="owasp.org", provider="OWASP",
                  resource_type="documentation", difficulty="intermediate")

        matches, unresourced = learning_resources.resources_for_role(db, role.id)

        assert len(matches) == 1
        assert unresourced == []

    def test_a_gap_skill_is_reported_with_the_stronger_basis(self, db):
        role = self._role_with_requirements(db, [("DSA", 1.0, "coding")])
        _resource(db, skill_name="DSA", skill_name_folded="dsa", title="DSA practice",
                  url="https://leetcode.com/studyplan/", url_host="leetcode.com",
                  provider="LeetCode", resource_type="practice")

        matches, _ = learning_resources.resources_for_role(db, role.id, gap_skills=["dsa"])

        assert matches[0].basis == learning_resources.BASIS_SKILL_GAP

    def test_an_unknown_role_returns_nothing_rather_than_a_default(self, db):
        assert learning_resources.resources_for_role(db, 999_999) == ([], [])

    def test_a_role_with_no_curated_requirements_returns_nothing(self, db):
        role = Role(name="Unweighted", category="Business", status="active", active_weight_version=1)
        db.add(role)
        db.commit()

        assert learning_resources.resources_for_role(db, role.id) == ([], [])


class TestTaskTypeBias:
    def test_a_practice_day_puts_practice_material_first(self, db):
        _resource(db, title="Docs", resource_type="documentation")
        practice = _resource(db, title="Practice", resource_type="practice",
                             url="https://leetcode.com/studyplan/", url_host="leetcode.com", provider="LeetCode")

        ranked = learning_resources.resources_for_task_skill(db, "Python", task_type="practice")

        assert ranked[0].resource.id == practice.id

    def test_a_learn_day_puts_the_tutorial_first(self, db):
        _resource(db, title="Practice", resource_type="practice",
                  url="https://leetcode.com/studyplan/", url_host="leetcode.com", provider="LeetCode")
        tutorial = _resource(db, title="Tutorial", resource_type="official_tutorial")

        ranked = learning_resources.resources_for_task_skill(db, "Python", task_type="learn")

        assert ranked[0].resource.id == tutorial.id

    def test_the_bias_reorders_but_never_filters(self, db):
        """A skill whose only curated resource is documentation still returns it on a practice
        day. Returning nothing would be worse than returning the wrong shape of material."""
        docs = _resource(db, title="Docs", resource_type="documentation")

        ranked = learning_resources.resources_for_task_skill(db, "Python", task_type="practice")

        assert [m.resource.id for m in ranked] == [docs.id]

    def test_matches_from_a_task_report_the_roadmap_basis(self, db):
        _resource(db)

        ranked = learning_resources.resources_for_task_skill(db, "Python", task_type="learn")

        assert ranked[0].basis == learning_resources.BASIS_ROADMAP_TASK


# ------------------------------------------------------- the gate on outbound requests


class TestReverificationScriptIsGated:
    def test_it_refuses_to_run_without_the_explicit_confirmation_flag(self, capsys):
        """Running it from a shell history, a scheduler or a copied command must do nothing."""
        from scripts import reverify_learning_resources

        assert reverify_learning_resources.main([]) == 2
        assert "Refusing to run" in capsys.readouterr().err

    def test_the_only_status_it_can_assert_on_success_is_link_checked(self):
        """Pinned so a later edit cannot make the script mint a status the schema forbids or
        that over-claims what a 200 response proves."""
        from scripts import reverify_learning_resources

        assert reverify_learning_resources.OUTCOME_ALIVE == "alive"
        assert reverify_learning_resources.VERIFICATION_LINK_CHECKED == "link_checked"

    def test_an_unreachable_host_is_not_treated_as_a_dead_link(self):
        """A timeout describes the network between here and there, not the resource."""
        from scripts import reverify_learning_resources

        class _Boom:
            def get(self, url, follow_redirects=False):
                raise TimeoutError("timed out")

        outcome, detail = reverify_learning_resources._check(_Boom(), _StubResource())

        assert outcome == reverify_learning_resources.OUTCOME_UNREACHABLE
        assert "TimeoutError" in detail

    def test_a_redirect_off_the_allowlist_is_reported_as_suspicious(self):
        """The case this check mainly exists for: a documentation path that quietly becomes a
        parked domain answers 200 and is indistinguishable from a healthy link without this."""
        from scripts import reverify_learning_resources

        class _Response:
            status_code = 200
            url = "https://parked-domain.test/for-sale"

        class _Client:
            def get(self, url, follow_redirects=False):
                return _Response()

        outcome, detail = reverify_learning_resources._check(_Client(), _StubResource())

        assert outcome == reverify_learning_resources.OUTCOME_OFF_ALLOWLIST
        assert "not a reviewed publisher" in detail

    def test_a_paywall_or_rate_limit_is_not_a_dead_link(self):
        from scripts import reverify_learning_resources

        class _Response:
            status_code = 429
            url = "https://docs.python.org/3/tutorial/index.html"

        class _Client:
            def get(self, url, follow_redirects=False):
                return _Response()

        outcome, detail = reverify_learning_resources._check(_Client(), _StubResource())

        # M7/D-18 reclassification: 401/403/429 used to share `unreachable` with transport
        # failures, which made a bot wall indistinguishable from a timeout and left the two
        # affected catalogue rows invisible as review items. They now have their own outcome.
        # The guarantee this test exists for is unchanged and pinned harder below: a refused
        # automated request must never be recorded as a dead link, or recorded at all.
        assert outcome == reverify_learning_resources.OUTCOME_ACCESS_RESTRICTED
        assert "not a dead link" in detail
        assert outcome in reverify_learning_resources.MANUAL_REVIEW_OUTCOMES
        assert outcome not in reverify_learning_resources._OUTCOMES_THAT_WRITE

    def test_a_two_hundred_from_the_curated_host_is_alive(self):
        from scripts import reverify_learning_resources

        class _Response:
            status_code = 200
            url = "https://docs.python.org/3/tutorial/index.html"

        class _Client:
            def get(self, url, follow_redirects=False):
                return _Response()

        outcome, _ = reverify_learning_resources._check(_Client(), _StubResource())

        assert outcome == reverify_learning_resources.OUTCOME_ALIVE


class _StubResource:
    """Only the fields `_check` reads, so the test needs no database."""

    id = 1
    title = "The Python Tutorial"
    url = "https://docs.python.org/3/tutorial/index.html"
    url_host = "docs.python.org"
