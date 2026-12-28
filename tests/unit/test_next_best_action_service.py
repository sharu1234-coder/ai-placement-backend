import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.database.base import Base
from app.models.assessment import Assessment
from app.models.assessment_blueprint import AssessmentBlueprint
from app.models.assessment_result import AssessmentResult
from app.models.career_path import CareerPath
from app.models.career_path_project import CareerPathProject
from app.models.career_path_skill_item import CareerPathSkillItem
from app.models.interview import Interview
from app.models.interview_evaluation import InterviewEvaluation
from app.models.job_description import JobDescription
from app.models.job_match import JobMatch
from app.models.learning_resource import VERIFICATION_CURATED, LearningResource
from app.models.placement_path import PlacementPath
from app.models.placement_path_topic import PlacementPathTopic
from app.models.profile import StudentProfile
from app.models.provider_connection import PROVIDER_GITHUB, ProviderConnection
from app.models.role import Role
from app.models.role_skill_weight import RoleSkillWeight
from app.models.skill_gap import SkillGap
from app.services.next_best_action_service import MAX_ACTIONS, get_actions, get_next_best_action


@pytest.fixture()
def db():
    engine = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(bind=engine)
    session = sessionmaker(bind=engine)()
    yield session
    session.close()


def _profile(db) -> StudentProfile:
    profile = StudentProfile(user_id=1)
    db.add(profile)
    db.commit()
    db.refresh(profile)
    return profile


def _career_path(db, profile_id, core_skills, tools=None) -> CareerPath:
    path = CareerPath(
        profile_id=profile_id,
        role_family_key="sde",
        display_role_name="Software Engineer",
        is_primary=True,
        generated_via="catalog",
        role_overview={"core_skills": core_skills, "tools": tools or []},
    )
    db.add(path)
    db.commit()
    db.refresh(path)
    return path


def _target_role(db, profile, skill, weight=1.0) -> Role:
    role = Role(name="Data Analyst", category="Data")
    db.add(role)
    db.commit()
    db.refresh(role)
    db.add(RoleSkillWeight(role_id=role.id, skill=skill, weight=weight, assessment_type="tool"))
    db.commit()
    profile.target_role_id = role.id
    db.commit()
    return role


def _assessment_result(db, profile_id, skill_scores, priority_weaknesses=None, jd_id=None):
    blueprint = AssessmentBlueprint(role_id=None, jd_id=jd_id, profile_id=profile_id, source="x", sections=[])
    db.add(blueprint)
    db.commit()
    db.refresh(blueprint)
    assessment = Assessment(profile_id=profile_id, blueprint_id=blueprint.id, status="completed")
    db.add(assessment)
    db.commit()
    db.refresh(assessment)
    db.add(
        AssessmentResult(
            assessment_id=assessment.id,
            skill_scores=skill_scores,
            overall_score=0.5,
            priority_weaknesses=priority_weaknesses or [],
        )
    )
    db.commit()


def _jd_skill_gap(db, profile_id, skill_name, severity="high") -> JobDescription:
    jd = JobDescription(profile_id=profile_id, raw_text="text", source="paste")
    db.add(jd)
    db.commit()
    db.refresh(jd)
    match = JobMatch(jd_id=jd.id, profile_id=profile_id, matching_skills=[], missing_skills=[skill_name], match_score=0.0)
    db.add(match)
    db.commit()
    db.refresh(match)
    db.add(SkillGap(job_match_id=match.id, skill_name=skill_name, gap_severity=severity, source="jd_match"))
    db.commit()
    return jd


def _interview_weak_dimension(db, profile_id, dimension="technical_correctness"):
    interview = Interview(profile_id=profile_id, type="technical", mode="text", status="completed")
    db.add(interview)
    db.commit()
    db.refresh(interview)
    scores = {d: 0.9 for d in [
        "technical_correctness", "relevance", "completeness", "reasoning", "structure", "clarity", "role_jd_coverage",
    ]}
    scores[dimension] = 0.3
    db.add(
        InterviewEvaluation(
            interview_id=interview.id,
            technical_correctness=scores["technical_correctness"],
            relevance=scores["relevance"],
            completeness=scores["completeness"],
            reasoning=scores["reasoning"],
            structure=scores["structure"],
            clarity=scores["clarity"],
            role_jd_coverage=scores["role_jd_coverage"],
            overall_score=0.7,
            feedback_text="ok",
        )
    )
    db.commit()


def test_no_role_returns_no_recommendation(db):
    profile = _profile(db)
    result = get_next_best_action(db, profile)
    assert result.has_recommendation is False
    assert result.tier is None


def test_empty_role_skills_returns_no_recommendation(db):
    profile = _profile(db)
    _career_path(db, profile.id, core_skills=[], tools=[])
    result = get_next_best_action(db, profile)
    assert result.has_recommendation is False


def test_tier1_critical_role_gap_for_unclaimed_core_skill(db):
    profile = _profile(db)
    _career_path(db, profile.id, core_skills=["Python"])
    result = get_next_best_action(db, profile)
    assert result.tier == "critical_role_gap"
    assert result.skill == "Python"
    assert result.action_type == "learn"
    assert "Python" in result.title


def test_tier1_picks_alphabetically_first_among_ties(db):
    profile = _profile(db)
    _career_path(db, profile.id, core_skills=["Zebra", "Aardvark"])
    result = get_next_best_action(db, profile)
    assert result.tier == "critical_role_gap"
    assert result.skill == "Aardvark"


def test_tier1_does_not_fire_for_tools_only(db):
    profile = _profile(db)
    _career_path(db, profile.id, core_skills=[], tools=["Docker"])
    result = get_next_best_action(db, profile)
    assert result.tier != "critical_role_gap"


def test_tier2_repeated_weakness_beats_single_source_tiers(db):
    profile = _profile(db)
    _target_role(db, profile, skill="SQL", weight=1.0)
    # Real evidence for SQL so tier1 doesn't fire (state won't be "claimed").
    _assessment_result(db, profile.id, {"SQL": 0.9})
    # A second assessment result whose priority_weaknesses flags SQL (role-scoped, jd_id=None).
    _assessment_result(db, profile.id, {"SQL": 0.2}, priority_weaknesses=["SQL"])
    # A JD gap on the same skill -- merged, SQL now has 2 independent sources.
    _jd_skill_gap(db, profile.id, "SQL")

    result = get_next_best_action(db, profile)
    assert result.tier == "repeated_weakness"
    assert result.skill == "SQL"


def test_tier3_assessment_only_weakness(db):
    profile = _profile(db)
    _target_role(db, profile, skill="SQL", weight=1.0)
    _assessment_result(db, profile.id, {"SQL": 0.9})  # real evidence, avoids tier1
    _assessment_result(db, profile.id, {"SQL": 0.2}, priority_weaknesses=["SQL"])

    result = get_next_best_action(db, profile)
    assert result.tier == "assessment_weakness"
    assert result.skill == "SQL"


def test_tier4_interview_only_weakness(db):
    profile = _profile(db)
    _target_role(db, profile, skill="SQL", weight=1.0)
    _assessment_result(db, profile.id, {"SQL": 0.9})  # real evidence, avoids tier1
    _interview_weak_dimension(db, profile.id, dimension="technical_correctness")

    result = get_next_best_action(db, profile)
    assert result.tier == "interview_weakness"
    assert result.skill == "interview:technical_correctness"
    assert "technical correctness" in result.title.lower()


def test_tier5_project_requirement(db):
    profile = _profile(db)
    path = _career_path(db, profile.id, core_skills=["SQL"])
    # Real evidence avoids tier1 -- an empty weights dict would short-circuit before tier5 ever runs.
    _assessment_result(db, profile.id, {"SQL": 0.9})
    db.add(
        CareerPathProject(
            career_path_id=path.id,
            project_key="p1",
            title="ETL Pipeline",
            skills_demonstrated=[],
            technologies=[],
            order_index=0,
            status="not_started",
        )
    )
    db.commit()

    result = get_next_best_action(db, profile)
    assert result.tier == "project_requirement"
    assert "ETL Pipeline" in result.title


def test_tier6_resume_jd_gap(db):
    profile = _profile(db)
    _target_role(db, profile, skill="SQL", weight=1.0)
    _assessment_result(db, profile.id, {"SQL": 0.9})  # real evidence, avoids tier1
    _jd_skill_gap(db, profile.id, "SQL")

    result = get_next_best_action(db, profile)
    assert result.tier == "resume_jd_gap"
    assert result.skill == "SQL"


def test_tier7_roadmap_dependency(db):
    profile = _profile(db)
    _target_role(db, profile, skill="SQL", weight=1.0)
    _assessment_result(db, profile.id, {"SQL": 0.9})  # real evidence, avoids tier1
    placement_path = PlacementPath(profile_id=profile.id, status="active")
    db.add(placement_path)
    db.commit()
    db.refresh(placement_path)
    db.add(
        PlacementPathTopic(
            path_id=placement_path.id,
            stage="foundations",
            track_key="sql",
            topic_key="sql_joins",
            order_in_track=0,
            title="SQL Joins",
            skill_tag="SQL",
            status="not_started",
        )
    )
    db.commit()

    result = get_next_best_action(db, profile)
    assert result.tier == "roadmap_dependency"
    assert "SQL Joins" in result.title


def test_tier8_stale_skill(db):
    import datetime

    profile = _profile(db)
    _target_role(db, profile, skill="SQL", weight=1.0)
    old = datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(days=200)
    _assessment_result(db, profile.id, {"SQL": 0.9})
    # Overwrite created_at on that result to be old, forcing "stale" instead of "supported".
    from app.models.assessment_result import AssessmentResult as AR

    result_row = db.query(AR).first()
    result_row.created_at = old
    db.commit()

    result = get_next_best_action(db, profile)
    assert result.tier == "stale_skill"
    assert result.skill == "SQL"


def test_tier9_maintenance_fallback_when_nothing_else_fires(db):
    profile = _profile(db)
    _target_role(db, profile, skill="SQL", weight=1.0)
    _assessment_result(db, profile.id, {"SQL": 0.9})  # supported, not claimed/stale, no weaknesses

    result = get_next_best_action(db, profile)
    assert result.tier == "maintenance"
    assert result.has_recommendation is True
    assert result.skill == "SQL"


def test_priority_order_tier1_beats_tier3_when_both_apply(db):
    profile = _profile(db)
    _career_path(db, profile.id, core_skills=["Python", "SQL"])
    # SQL gets a real evidence-backed weakness (tier3 material)...
    _assessment_result(db, profile.id, {"SQL": 0.2}, priority_weaknesses=["SQL"])
    # ...but Python has zero evidence at all -- tier1 must win regardless.
    result = get_next_best_action(db, profile)
    assert result.tier == "critical_role_gap"
    assert result.skill == "Python"


def test_reasons_are_always_populated(db):
    profile = _profile(db)
    _career_path(db, profile.id, core_skills=["Python"])
    result = get_next_best_action(db, profile)
    assert len(result.reasons) > 0
    assert all(isinstance(r, str) and r for r in result.reasons)


def test_estimated_minutes_is_present_for_every_action_type(db):
    profile = _profile(db)
    _career_path(db, profile.id, core_skills=["Python"])
    result = get_next_best_action(db, profile)
    assert result.estimated_minutes is not None
    assert result.estimated_minutes > 0


# --- The ranked shortlist -------------------------------------------------------------------
# The ladder was always a priority order; these cover it yielding more than its winner. The
# rules worth protecting are that one skill never produces two cards, that each tier speaks at
# most once so three actions are three kinds of work, and that "no urgent gaps detected" is
# never said next to a gap.


def _github_connection(db, profile_id) -> None:
    db.add(
        ProviderConnection(
            profile_id=profile_id,
            provider=PROVIDER_GITHUB,
            provider_user_id="4242",
            provider_username="priya",
        )
    )
    db.commit()


def test_the_shortlist_is_capped_and_ordered_by_tier(db):
    profile = _profile(db)
    _career_path(db, profile.id, core_skills=["Python"])  # tier 1
    _assessment_result(db, profile.id, {}, priority_weaknesses=["SQL"])
    _jd_skill_gap(db, profile.id, "SQL")  # SQL now has two sources -> tier 2
    _interview_weak_dimension(db, profile.id)  # tier 4

    actions = get_actions(db, profile)

    assert [a.tier for a in actions] == ["critical_role_gap", "repeated_weakness", "interview_weakness"]
    assert len(actions) == MAX_ACTIONS


def test_one_skill_never_produces_two_actions(db):
    """Python as a role gap and as a repeated weakness is one Python action, not two."""
    profile = _profile(db)
    _career_path(db, profile.id, core_skills=["Python"])
    _assessment_result(db, profile.id, {}, priority_weaknesses=["Python"])
    _jd_skill_gap(db, profile.id, "Python")

    actions = get_actions(db, profile)

    assert [a.skill for a in actions].count("Python") == 1


def test_the_top_action_still_matches_the_single_action_call(db):
    """Career Strategy's bottleneck and Today's Mission both compose with this one value."""
    profile = _profile(db)
    _career_path(db, profile.id, core_skills=["Python"])
    _interview_weak_dimension(db, profile.id)

    single = get_next_best_action(db, profile)
    top = get_actions(db, profile)[0]

    assert (single.tier, single.title, single.skill) == (top.tier, top.title, top.skill)


def test_maintenance_is_never_offered_beside_a_real_gap(db):
    profile = _profile(db)
    _career_path(db, profile.id, core_skills=["Python"])
    _interview_weak_dimension(db, profile.id)

    assert all(action.tier != "maintenance" for action in get_actions(db, profile))


def test_confidence_and_destination_come_from_the_tier(db):
    """A tier-1 gap is the most important action and the least certain conclusion: it is
    inferred from evidence we do not have rather than from anything measured."""
    profile = _profile(db)
    _career_path(db, profile.id, core_skills=["Python"])

    action = get_actions(db, profile)[0]

    assert action.confidence == "low"
    assert action.destination == "roadmap"


def test_a_measured_weakness_carries_more_confidence_than_an_absence(db):
    profile = _profile(db)
    _career_path(db, profile.id, core_skills=["Python"])
    _assessment_result(db, profile.id, {}, priority_weaknesses=["SQL"])
    _jd_skill_gap(db, profile.id, "SQL")

    by_tier = {a.tier: a for a in get_actions(db, profile)}

    assert by_tier["repeated_weakness"].confidence == "high"
    assert by_tier["critical_role_gap"].confidence == "low"


def test_the_no_role_action_points_nowhere_and_claims_nothing(db):
    profile = _profile(db)

    actions = get_actions(db, profile)

    assert len(actions) == 1
    assert actions[0].has_recommendation is False
    assert actions[0].destination is None
    assert actions[0].confidence is None


def test_a_role_gap_says_so_when_github_was_never_connected(db):
    """The student is told what we could not see, rather than that their code shows nothing."""
    profile = _profile(db)
    _career_path(db, profile.id, core_skills=["Python"])

    action = get_actions(db, profile)[0]

    assert any("GitHub isn't connected" in reason for reason in action.reasons)


def test_a_connected_student_is_not_told_their_code_is_uncounted(db):
    profile = _profile(db)
    _career_path(db, profile.id, core_skills=["Python"])
    _github_connection(db, profile.id)

    action = get_actions(db, profile)[0]

    assert action.tier == "critical_role_gap"
    assert not any("GitHub" in reason for reason in action.reasons)


# ---------------------------------------------------------------- M5.3-E: the concrete step
#
# Until M5.3-E this module contained no reference to learning resources at all. It could say
# "Learn Python fundamentals" while a curated, verified Python resource sat one table away, and
# the student was left to go and find it. These tests pin the two halves of closing that: the
# action carries the real thing when one exists, and carries nothing when one does not.


def _curated_resource(db, skill_name, **overrides) -> LearningResource:
    defaults = dict(
        canonical_skill_id=None,
        skill_name=skill_name,
        skill_name_folded=skill_name.casefold(),
        title=f"{skill_name} official tutorial",
        provider="Python Software Foundation",
        url=f"https://docs.python.org/3/{skill_name.casefold()}/",
        url_host="docs.python.org",
        resource_type="official_tutorial",
        difficulty="beginner",
        language="en",
        pricing="free",
        verification_status=VERIFICATION_CURATED,
        verification_source="official_domain_allowlist",
        provenance="seeded",
        is_active=True,
    )
    defaults.update(overrides)
    row = LearningResource(**defaults)
    db.add(row)
    db.commit()
    db.refresh(row)
    return row


def _skill_item_with_practice(db, path_id, skill_key, blueprint_id) -> CareerPathSkillItem:
    item = CareerPathSkillItem(
        career_path_id=path_id,
        phase_key="foundations",
        skill_key=skill_key,
        title=f"Learn {skill_key}",
        level="beginner",
        order_index=0,
        practice_blueprint_id=blueprint_id,
        status="not_started",
    )
    db.add(item)
    db.commit()
    return item


def _blueprint(db, profile_id) -> AssessmentBlueprint:
    blueprint = AssessmentBlueprint(profile_id=profile_id, source="career_path", sections=[])
    db.add(blueprint)
    db.commit()
    db.refresh(blueprint)
    return blueprint


def test_a_learn_action_carries_the_resource_the_catalogue_actually_has(db):
    profile = _profile(db)
    _career_path(db, profile.id, core_skills=["Python"])
    resource = _curated_resource(db, "Python")

    action = get_actions(db, profile)[0]

    assert action.tier == "critical_role_gap"
    assert action.resource_id == resource.id
    assert action.resource_title == "Python official tutorial"
    assert action.resource_url == resource.url


def test_the_resource_reason_names_it_so_the_student_can_check_why_this_one(db):
    """A link handed over without a reason asks to be trusted. Both halves of this sentence are
    stored columns -- the provider and the difficulty -- so it is checkable, not persuasive."""
    profile = _profile(db)
    _career_path(db, profile.id, core_skills=["Python"])
    _curated_resource(db, "Python")

    action = get_actions(db, profile)[0]

    assert any("Python Software Foundation" in reason for reason in action.reasons)
    assert any("beginner" in reason for reason in action.reasons)


def test_an_action_whose_skill_has_no_curated_material_carries_no_resource(db):
    """The honesty rule. A resource field that is never empty is a resource field that is
    sometimes invented -- and a client renders a button from `resource_id`, so a fabricated one
    would be a button that goes nowhere."""
    profile = _profile(db)
    _career_path(db, profile.id, core_skills=["Python"])
    _curated_resource(db, "Kotlin")  # a real resource, for a different skill

    action = get_actions(db, profile)[0]

    assert action.skill == "Python"
    assert action.resource_id is None
    assert action.resource_title is None
    assert action.resource_url is None
    assert not any("Kotlin" in reason for reason in action.reasons)


def test_an_inactive_resource_is_not_offered(db):
    profile = _profile(db)
    _career_path(db, profile.id, core_skills=["Python"])
    _curated_resource(db, "Python", is_active=False)

    assert get_actions(db, profile)[0].resource_id is None


def test_a_practice_action_offers_the_round_the_career_path_already_set_up(db):
    """`CareerPathSkillItem.practice_blueprint_id` was always the link between a skill and a way
    to prove it. M5.3-E surfaces it; it mints nothing, because creating an assessment is a
    mutation and a recommendation is a read."""
    profile = _profile(db)
    path = _career_path(db, profile.id, core_skills=["Python"])
    blueprint = _blueprint(db, profile.id)
    _skill_item_with_practice(db, path.id, "Python", blueprint.id)

    action = get_actions(db, profile)[0]

    assert action.blueprint_id == blueprint.id
    assert any("practice round" in reason for reason in action.reasons)


def test_the_practice_round_matches_on_a_folded_skill_name(db):
    """A Career Path written by a model spells skills however it likes. The fold is the same one
    the alias table is built with, so this cannot drift from how the rest of the app decides two
    skills are one skill."""
    profile = _profile(db)
    path = _career_path(db, profile.id, core_skills=["Python"])
    blueprint = _blueprint(db, profile.id)
    _skill_item_with_practice(db, path.id, "  python  ", blueprint.id)

    assert get_actions(db, profile)[0].blueprint_id == blueprint.id


def test_no_blueprint_is_invented_when_the_career_path_has_none(db):
    profile = _profile(db)
    _career_path(db, profile.id, core_skills=["Python"])

    assert get_actions(db, profile)[0].blueprint_id is None


def test_attaching_a_resource_does_not_change_which_action_is_recommended(db):
    """The ladder is untouched. Enrichment runs after ranking precisely so that curating a
    resource for a low-priority skill cannot promote it past a measured weakness."""
    profile = _profile(db)
    _career_path(db, profile.id, core_skills=["Python"])
    _target_role(db, profile, "Excel")
    _assessment_result(db, profile.id, {"Excel": 30.0})
    _curated_resource(db, "Excel")  # material exists for the *lower* tier's skill

    actions = get_actions(db, profile)

    # Tier 1 still wins, even though only the tier-3 skill has material curated for it.
    assert actions[0].tier == "critical_role_gap"
    assert actions[0].resource_id is None


def test_an_action_type_the_catalogue_does_not_stock_is_left_alone(db):
    """A resume rewrite is not something the learning catalogue holds, so no read is made for
    it -- a query that can only ever come back empty is a query not worth running."""
    profile = _profile(db)
    _target_role(db, profile, "Excel", weight=0.5)
    _jd_skill_gap(db, profile.id, "Excel")

    actions = get_actions(db, profile)
    resume_actions = [a for a in actions if a.action_type == "resume"]
    assert resume_actions
    assert all(a.resource_id is None for a in resume_actions)


def test_the_single_action_call_is_enriched_too(db):
    """Today's Mission and Career Strategy's bottleneck both read through this one."""
    profile = _profile(db)
    _career_path(db, profile.id, core_skills=["Python"])
    resource = _curated_resource(db, "Python")

    assert get_next_best_action(db, profile).resource_id == resource.id


def test_the_maintenance_fallback_is_not_turned_into_a_learning_recommendation(db):
    """Nothing urgent to point at. Reached through the same setup as the tier-9 test above, with
    material curated for the very skill it names -- the fallback must stay a fallback rather
    than quietly becoming a learning action, and must cost no extra catalogue query."""
    profile = _profile(db)
    _target_role(db, profile, skill="SQL", weight=1.0)
    _assessment_result(db, profile.id, {"SQL": 0.9})
    _curated_resource(db, "SQL")

    action = get_next_best_action(db, profile)

    assert action.tier == "maintenance"
    assert action.skill == "SQL"
    assert action.resource_id is None
